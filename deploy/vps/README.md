# Repody on a VPS (Docker Compose, Tailscale, Cloudflare Tunnel)

One VPS runs the Repody stack ([`compose.yaml`](compose.yaml)) with Docker Compose. NuExtract3 runs
on Modal ([deploy/modal/README.md](../modal/README.md)). **No inbound port is open:**

```
visitors ──HTTPS──▶ Cloudflare ──tunnel──▶ cloudflared ──▶ web :3000
                    (TLS, DDoS, Access)    (outbound only)  └─▶ keycloak :8080
GitHub Actions ──Tailscale SSH──▶ deploy@vps    (ephemeral tag:ci node, no stored key)
you ───────────Tailscale SSH──▶ deploy@vps
workers ──HTTPS──▶ Modal (NuExtract3 on vLLM)
```

| Hostname               | Tunnel route                                                                        | Public                     |
| ---------------------- | ----------------------------------------------------------------------------------- | -------------------------- |
| `app.example.com`      | `http://web:3000`: the UI, session BFF `/api/core/v1`, and public `/api/v1/healthz` | Yes                        |
| `auth.example.com`     | `http://keycloak:8080`, paths `realms/repody` and `resources` only                  | Yes                        |
| `kc-admin.example.com` | `http://keycloak:8080`, the admin console                                           | No, Cloudflare Access only |

The Core API, workers, Postgres, Hatchet and SeaweedFS have no route at all. Hatchet's dashboard
listens on the server's loopback only ([Hatchet](#hatchet)).

**Deploys** come from [`.github/workflows/deploy.yml`](../../.github/workflows/deploy.yml):

- **Staging:** CI builds each `master` commit whose tests pass and deploys it to
  [staging](#staging).
- **Production:** a release tag promotes that same build ([Releasing](#releasing)).
- **By hand:** you can run it yourself with a version and a target.

It does the following:

1. Checks that all five images (`repody-core`, `repody-idp`, `repody-fraud`, `repody-web`,
   `repody-keycloak`) carry this repository's build signature from `master`, and pins
   the server to the digests it verified.
2. Joins your tailnet as an ephemeral `tag:ci` node, signing in with GitHub's OIDC token; no
   Tailscale secret is stored.
3. Sends `compose.yaml` over Tailscale SSH, stages `.next`, runs `core-migrate`, keeps the running
   release as `.prev`, and promotes `release.env` atomically.
4. Pulls with that run's short-lived token, then logs the server out of the registry.
5. Runs `docker compose up -d --wait`, then checks that the public app answers.
6. Runs the [smoke test](#tools) when the stack has a tester account.

Secrets never leave the server.

## What you need

- A VPS: Ubuntu 24.04 LTS, 4 vCPU, 12–16 GB RAM recommended for production + staging side by side
  (container limits total ~10.4 GiB for one base stack, ~13.1 GiB with `logs` and `errors` profiles;
  typical idle usage is much lower), 80 GB disk.
- A domain on Cloudflare (free plan), and free Cloudflare Zero Trust and Tailscale accounts.
- Published images. Every master commit whose CI passes publishes `repody-core`, `repody-idp`,
  `repody-fraud`, `repody-web`, and `repody-keycloak`, signed, tagged with the commit (`ci.yml` and
  `images-ghcr.yml`). A release tag `v<version>` (for example `v2.0.0`) on such a commit promotes
  those same verified digests as `<version>` (`release.yml`).
- NuExtract3 on Modal, with its URL and a Proxy Token ([deploy/modal/README.md](../modal/README.md)).

## 1. Prepare the server (once)

Run these as root, or with `sudo`.

**Updates and Docker.** Install Docker Engine from Docker's own apt repository, following
[docs.docker.com/engine/install/ubuntu](https://docs.docker.com/engine/install/ubuntu/), with the
Compose plugin. Then turn on automatic security updates (Ubuntu's
[unattended-upgrades](https://documentation.ubuntu.com/server/how-to/software/automatic-updates/)):

```bash
apt update && apt install -y unattended-upgrades
dpkg-reconfigure -plow unattended-upgrades
```

**Docker daemon.** Create `/etc/docker/daemon.json`, then `systemctl restart docker`. It keeps
containers running through daemon restarts and rotates logs, so a noisy container can't fill the
disk:

```json
{
  "live-restore": true,
  "userland-proxy": false,
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" }
}
```

**Deploy user and directory.** Membership of the `docker` group is root-equivalent, so this
account is only for the stack:

```bash
adduser --disabled-password --gecos "" deploy && usermod -aG docker deploy
usermod -aG systemd-journal deploy   # reads the stack's logs ("Logs")
install -d -o deploy -g deploy -m 750 /opt/repody
```

**Tailscale and SSH.** Install Tailscale ([tailscale.com/download/linux](https://tailscale.com/download/linux)).
Then join with a tag and turn on [Tailscale SSH](https://tailscale.com/kb/1193/tailscale-ssh):

```bash
tailscale up --ssh --advertise-tags=tag:repody-server
```

In the Tailscale admin console's **Access controls**, use this policy, then tag the server
`tag:repody-server` (Machines → ⋯ → **Edit tags**) and turn off its key expiry (⋯ → **Disable key
expiry**):

```json
{
  "tagOwners": {
    "tag:repody-server": ["autogroup:admin"],
    "tag:ci": ["autogroup:admin"]
  },
  "grants": [
    { "src": ["autogroup:member"], "dst": ["*"], "ip": ["*"] },
    { "src": ["tag:ci"], "dst": ["tag:repody-server"], "ip": ["22"] }
  ],
  "ssh": [
    {
      "action": "accept",
      "src": ["autogroup:member"],
      "dst": ["autogroup:self"],
      "users": ["autogroup:nonroot", "root"]
    },
    {
      "action": "accept",
      "src": ["autogroup:admin"],
      "dst": ["tag:repody-server"],
      "users": ["deploy", "root"]
    },
    { "action": "accept", "src": ["tag:ci"], "dst": ["tag:repody-server"], "users": ["deploy"] }
  ],
  "sshTests": [
    { "src": "tag:ci", "dst": ["tag:repody-server"], "accept": ["deploy"], "deny": ["root"] }
  ]
}
```

CI's ephemeral nodes reach only the server's SSH, and only as `deploy`. The `sshTests` make Tailscale
refuse any policy that would let CI become root. A rule from a tagged device must be `accept`:
Tailscale's `check` (a fresh sign-in) is for people.

Once `tailscale ssh deploy@<server>` works from your machine, you no
longer need OpenSSH from the internet.

**Firewall.** Only the tailnet may reach the server:

```bash
ufw default deny incoming && ufw default allow outgoing
ufw allow in on tailscale0
ufw enable
```

Also add a cloud firewall at your provider that drops all inbound traffic. Docker writes its own
iptables rules and bypasses UFW for published ports. The stack publishes none, but the provider
firewall makes sure. Keep the provider's web console as your way back in.

## 2. Cloudflare Tunnel and Access

Cloudflare's guide: [create a tunnel (dashboard)](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/get-started/create-remote-tunnel/).

1. In **Zero Trust → Networks → Connectors**, create a **Cloudflared** tunnel and copy its token.
   It goes in `CLOUDFLARE_TUNNEL_TOKEN`, below. The `cloudflared` container in the stack is the
   connector.
2. In the tunnel's **Published application routes**, add the routes from the table at the top:
   - `app` with service `http://web:3000`
   - `auth`, path `realms/repody`, with service `http://keycloak:8080`
   - `auth`, path `resources`, with the same service
   - `kc-admin` with service `http://keycloak:8080`

   Keycloak's [reverse proxy guide](https://www.keycloak.org/server/reverseproxy) exposes only
   the realm and resource paths publicly.

3. In **Access → Applications**, add a self-hosted application for `kc-admin.example.com` that
   allows only your email. The admin console then needs a Cloudflare sign-in before Keycloak's
   own.
4. In the zone's **Security → WAF → Rate limiting rules**, add one rule (the free plan's only
   one): requests matching `(http.request.method eq "POST" and http.request.uri.path wildcard
   "/api/core/v1/*")`, 20 per 10 seconds per IP, then block for 10 seconds. Uploads carry the
   largest bodies; Core refuses unauthenticated callers before reading them, and this keeps a
   flood from reaching the server at all.

## 3. Secrets on the server

As `deploy`, in `/opt/repody`, create `.env` from [`env.example`](env.example). Generate secrets
with `openssl rand -hex 32` (hex only), then `chmod 600 .env`. A missing required value stops
the deploy with its name.

## 4. GitHub

1. Create a [Tailscale federated identity](https://tailscale.com/kb/1581/workload-identity-federation)
   (Settings → Trust credentials → Credential → OpenID Connect): issuer **GitHub**, subject
   `repo:<owner>/<repo>:environment:production`, scope **Auth Keys → Write** with the tag `tag:ci`.
   Only this repository's production deploys can then join the tailnet.
2. In the repository, create the environment **`production`** (Settings → Environments):
   - secrets `TS_OAUTH_CLIENT_ID` and `TS_AUDIENCE`, from the federated identity;
   - variables `DEPLOY_HOST` (the server's Tailscale name, for example `repody-vps`) and `APP_HOST`
     (`app.example.com`);
   - **Deployment branches and tags:** selected ones, only the tag pattern `v*`. Nothing but a
     release tag can then deploy to production, or get its Tailscale identity.

## 5. Deploy

Push a release tag ([Releasing](#releasing)), or run **Actions → Deploy → Run workflow** from
that tag (_Use workflow from → Tags_), with its version, for example `1.0.0`. The first
deploy creates the databases. Postgres turns healthy and the migrations run first, beside the
release that is running: a failing migration stops the deploy before any service is recreated,
so the stack keeps running its previous release. Then SeaweedFS and Hatchet Lite turn healthy,
`hatchet-token` writes a new Hatchet API token, and Keycloak, the API, the workers, web and
cloudflared start. If a service does not turn healthy, the deploy restores the `.prev` files,
starts the previous release again (migrations are expand/contract, so it runs on the new schema),
and fails. The run also fails if `https://app.example.com` doesn't answer.

**Rolling back** is the same thing: run Deploy from the previous version's tag. Migrations are
forward-only and expand/contract: a release only removes what the release before it had stopped
using, so the previous release runs on the newer schema. Its `core-migrate` sees a revision it
doesn't know, logs "The database is at …, newer than this release: a rollback", and leaves the
schema as it is. Releases before this behaviour (2.1.0 and older) stop the deploy instead
("Can't locate revision"): nothing is recreated, and the stack keeps running its release. Going
back more than one release can cross a contract migration: check the release notes first.

## 6. First sign-in

1. Go to `https://kc-admin.example.com/admin/`. Pass Cloudflare Access, then sign in to Keycloak
   with `KEYCLOAK_BOOTSTRAP_ADMIN` / `KEYCLOAK_BOOTSTRAP_PASSWORD`. Create a permanent admin in the
   **master** realm and delete the bootstrap one: it's temporary
   ([containers guide](https://www.keycloak.org/server/containers)).
2. Go to `https://app.example.com` and sign in as `REPODY_ADMIN_EMAIL`. Keycloak makes you set a
   new password and an authenticator app. Add people in the `repody` realm, with the roles
   `admin`, `operator` or `viewer`.

The realm's URLs, client secret and first admin come from `.env` when Keycloak imports it, the
first time it starts. Later deploys don't import it again: Keycloak skips a realm that already
exists ([import and export](https://www.keycloak.org/server/importExport)). After that, change them
in the admin console.

## Tools

Each deploy copies these to `tools/` in the stack's directory (the release's own versions). Run
them from that directory (`/opt/repody`, or `/home/deploy/repody-staging` for staging):

| Tool                                | What it does                                                                                                                                                                                                                                                                                                                                                               |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `sh tools/setup-tester-client.sh`   | Creates the smoke test's account: the service account `repody-tester`, operator in the client company `client-repody-test`; its secret (`TESTER_CLIENT_SECRET`) is created in `.env` and never printed. On staging only, also `tester@staging.repody.com`, a person in the same company who signs in in the browser for UI tests (password `UI_TESTER_PASSWORD` in `.env`) |
| `tools/smoke_test.py`               | One real pipeline run, end to end, as `repody-tester`: a generated one-page invoice through extraction on the GPU, the report, the credits charged, and nothing visible outside its company. A few credits and a little GPU time per run                                                                                                                                   |
| `tools/backup.sh`                   | Encrypted nightly off-site backup (`restic`), repository check, and isolated `restore-test`                                                                                                                                                                                                                                                                                |
| `tools/recreate_changed_configs.py` | Recreates services whose inline Compose `configs:` SHA-256 changed on deploy                                                                                                                                                                                                                                                                                               |

Each deploy runs the smoke test by itself once the stack has the tester account. To run it by hand:

```bash
export TESTER_CLIENT_SECRET=$(grep '^TESTER_CLIENT_SECRET=' .env | cut -d= -f2-)
docker compose --env-file .env --env-file release.env exec -T -e TESTER_CLIENT_SECRET core-api python - < tools/smoke_test.py
```

The test company (`client-repody-test`) shows in Admin like any client: its credits are topped up
automatically when low (100 at a time), and its runs count in the GPU spend.

## Releasing

Build once, deploy twice: production runs exactly the images staging tested.

1. **Merge to `master`.** CI tests the commit, builds and signs its images (tagged with the
   commit's first 12 characters), and deploys them to staging with the smoke test.
2. **Check staging**, then tag that commit:

   ```bash
   git tag v1.7.0 <commit> && git push origin v1.7.0
   ```

   `release.yml` checks that the commit is on `master` and that its images carry `master`'s
   build signature. It tags those images `1.7.0` by digest, without rebuilding, and deploys them
   to production. Tagging a commit CI has not built yet fails with a message: re-run it once
   staging has that commit.

3. **To try a branch on staging before merging**, tag it as a pre-release:
   `git tag v1.7.0-rc.1 && git push origin v1.7.0-rc.1`. CI tests and builds it, and deploys it
   to staging only. The next merge to `master` replaces it.

**Rolling back:** run **Actions → Deploy** from the older release's tag (_Use workflow from →
Tags → v1.6.2_) with that version and the target `production`.

## Staging

Staging runs the same single-Postgres Core-only stack ([`compose.yaml`](compose.yaml)) beside
production in `/home/deploy/repody-staging` with `COMPOSE_PROJECT_NAME=repody-staging` and
`DEPLOYMENT_ENVIRONMENT=staging`. Every merge to `master` deploys verified digests to staging and
runs the end-to-end smoke test (`tools/smoke_test.py`).

Staging is a second, separate copy of the stack on the same server. It runs every commit merged
to `master` a few minutes after the merge, so production only ever gets what has already run
there. It shares nothing with production except the server and the Docker engine:

|                            | Production                                                             | Staging                                                                                                                 |
| -------------------------- | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| Directory, Compose project | `/opt/repody`, `repody`                                                | `/home/deploy/repody-staging`, `repody-staging` (`COMPOSE_PROJECT_NAME` in its `.env`)                                  |
| Data                       | its volumes and network                                                | its own (`repody-staging_*`): its own Postgres, Keycloak, Hatchet and SeaweedFS                                         |
| Secrets                    | `/opt/repody/.env`                                                     | its own `.env`, generated on the server; never copied from production                                                   |
| Hostnames                  | `app`, `auth`, `kc-admin` `.repody.com`                                | `staging`, `staging-auth`, `staging-kc-admin` `.repody.com`                                                             |
| Tunnel                     | `repody`                                                               | `repody-staging`: its own token                                                                                         |
| Who can reach it           | the public (sign-in pages); the admin console behind Cloudflare Access | **everything** behind Cloudflare Access (application _Repody staging_): your email, and the deploy's service token      |
| GPU                        | Modal environment `main`                                               | Modal environment `staging`: its own app, weights volume and proxy token, so staging never queues behind a client's run |
| Deploys                    | a `v*` tag, promoting the build staging ran                            | each `master` commit (images tagged with the commit), or a pre-release tag such as `v1.7.0-rc.1`                        |
| GitHub environment         | `production`                                                           | `staging`                                                                                                               |
| Admin and testers          | your account                                                           | `admin@staging.repody.com`, and the testers (`sh tools/setup-tester-client.sh`)                                         |
| Access requests            | on (the site's form)                                                   | off                                                                                                                     |
| Hatchet dashboard          | `127.0.0.1:8888`                                                       | `127.0.0.1:8889`                                                                                                        |

Each deploy checks that the stack's `.env` names the Compose project it expects before it touches
anything, so a wrong directory or variable stops the deploy instead of recreating the other
stack. Both stacks share the server's memory, disk and Docker engine; the memory limits keep
staging from starving production. Moving staging to its own server later means changing only the
`DEPLOY_HOST` variable of the `staging` environment.

### Setting it up (once)

1. **Cloudflare.** Create a second tunnel, `repody-staging`, with the same routes as production
   on the staging hostnames, and the self-hosted Access application _Repody staging_ covering
   the three hostnames. Give it two policies: **Allow** your email, and **Service Auth** for a
   service token (`repody-staging-deploy`, Access → Service credentials). The token's client ID
   and secret go in the `staging` environment's secrets `CF_ACCESS_CLIENT_ID` and
   `CF_ACCESS_CLIENT_SECRET`, so the deploy's checks pass Access.
2. **Modal.** `modal environment create staging`, then
   `modal run --env staging deploy/modal/nuextract.py::download` and
   `modal deploy --env staging deploy/modal/nuextract.py`. Create a proxy token for it
   (`modal workspace proxy-tokens create --name repody-staging`).
3. **Server.** As `deploy`, create `/home/deploy/repody-staging/.env` (mode 600) from
   [`env.example`](env.example), with new secrets and these values:

   ```bash
   COMPOSE_PROJECT_NAME=repody-staging
   DEPLOYMENT_ENVIRONMENT=staging
   HATCHET_DASHBOARD_PORT=8889
   ACCESS_REQUESTS_ENABLED=false
   ACCESS_REQUEST_ORIGIN=
   APP_HOST=staging.repody.com
   AUTH_HOST=staging-auth.repody.com
   KEYCLOAK_ADMIN_HOST=staging-kc-admin.repody.com
   REPODY_ADMIN_EMAIL=admin@staging.repody.com
   MODAL_URL=https://<workspace>-staging--repody-nuextract-vllm-serve.us-east.modal.run
   ```

4. **Tailscale.** Add a second federated identity like production's (step 4 of the setup), with
   the subject `repo:<owner>/<repo>:environment:staging`, and the tag `tag:ci`. Each environment
   has its own identity, so you can revoke one without the other.
5. **GitHub.** Create the environment **`staging`** with:
   - the secrets `TS_OAUTH_CLIENT_ID` and `TS_AUDIENCE` from that identity, and
     `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`;
   - the variables `DEPLOY_HOST` (the same server), `APP_HOST=staging.repody.com`,
     `STACK_DIR=/home/deploy/repody-staging` and `COMPOSE_PROJECT=repody-staging`;
   - **Deployment branches and tags:** selected ones, the branch `master` and the tag pattern
     `v*-*`. In the `production` environment, only the tag pattern `v*`. A branch then cannot
     reach either stack, even by running the workflow by hand.
6. **First deploy.** Run **Actions → Deploy** with the target `staging` and the latest version.
   Then, in the staging directory, run `sh tools/setup-tester-client.sh`. From then on, each deploy
   runs the smoke test there too.

To open staging, go to `https://staging.repody.com` and pass Cloudflare Access with your email.
Then sign in as `tester@staging.repody.com` (a client operator) or `admin@staging.repody.com` (the
platform admin: its first password is `REPODY_ADMIN_INITIAL_PASSWORD`, and like production it must
change it and set up an authenticator app). Staging's data is test data only: never put a
client's documents there.

## Backups

Two kinds, for two failures:

| Copy                                                                          | Where                                  | When                | Protects against           |
| ----------------------------------------------------------------------------- | -------------------------------------- | ------------------- | -------------------------- |
| Database dump (`pg_dumpall`)                                                  | `backups/` on the server, last 10 kept | before every deploy | a bad release or migration |
| **Off-site** (`tools/backup.sh`): every database, Hatchet keys, and documents | Cloudflare R2, encrypted with restic   | every night         | losing the server          |

Each run writes one atomic `recovery-set` snapshot: the single Postgres 19 cluster dump
(`repody_core`, `keycloak`, `hatchet`, optional `bugsink`), Hatchet's encryption keys
(`hatchet-config`), the SeaweedFS documents, and `manifest.json`. The off-site copy keeps 7 daily,
4 weekly and 12 monthly recovery sets. restic encrypts everything before it leaves the server, and
runs from its pinned image: nothing is installed.

### Setting it up (once per stack)

1. **R2.** In Cloudflare, create the bucket `repody-backups`, and an R2 API token with **Object
   Read & Write** on that bucket only. Note its access key ID, its secret, and the S3 endpoint
   (`https://<account id>.r2.cloudflarestorage.com`).
2. **The settings**, as `deploy`, in `~/.config/repody-backup.env` (`chmod 600`), never in git:

   ```bash
   RESTIC_REPOSITORY=s3:https://<account id>.r2.cloudflarestorage.com/repody-backups
   RESTIC_PASSWORD=<openssl rand -hex 32>
   AWS_ACCESS_KEY_ID=<token access key id>
   AWS_SECRET_ACCESS_KEY=<token secret>
   HEALTHCHECK_URL=<optional: a healthchecks.io check, pinged after each backup>
   ```

   **Keep a copy of `RESTIC_PASSWORD` off the server** (a password manager). It is the
   encryption key: without it, nobody, you included, can read the backups once the server is
   gone.

3. **First backup and a restore test**, from the stack's directory:

   ```bash
   bash tools/backup.sh
   bash tools/backup.sh restore-test
   ```

   The restore test restores the latest `recovery-set` snapshot into a throwaway Postgres 19
   container, verifies `repody_core` (`workflows`, `cases`, `pipeline_runs`, `audit_events`),
   Keycloak's users, Hatchet's tenants, and non-empty `hatchet-config`, and starts an isolated
   SeaweedFS container to read back recent Core artifacts and verify SHA-256 and byte size byte for
   byte.

4. **Every night**, with `crontab -e` as `deploy`:

   ```text
   15 3 * * * cd /opt/repody && bash tools/backup.sh 2>&1 | tee -a backups/offsite.log | systemd-cat -t repody-backup
   45 4 * * 0 cd /opt/repody && bash tools/backup.sh check 2>&1 | tee -a backups/offsite.log | systemd-cat -t repody-backup
   ```

   The second line checks the repository every Sunday. Each run's output goes to
   `backups/offsite.log` and to the journal as `repody-backup` (`repody-staging-backup` for
   staging), where Alloy collects it: Grafana alerts when no backup has succeeded for 26 hours
   ("Logs").

Check the repository now and then (`bash tools/backup.sh check`), and run the restore test after
changing anything here. With `HEALTHCHECK_URL` set, a night without a good backup sends an email.

### Restoring after losing the server

Set up a new server ([1. Prepare the server](#1-prepare-the-server-once)), put back `.env` (kept
encrypted off-site, since backups never upload secrets in clear) and `~/.config/repody-backup.env`,
then from `/opt/repody`, before the first deploy starts the app:

```bash
docker run --rm --env-file ~/.config/repody-backup.env -v "$PWD/restore:/restore" \
  restic/restic:0.19.1 restore latest --host repody --tag recovery-set --target /restore
```

Load `restore/data/dump/postgres.sql` (produced with `pg_dumpall --clean --if-exists`) into a
fresh Postgres container (`docker compose ... up -d postgres`, then restore via a temporary
superuser or `psql -U repody -d postgres < restore/data/dump/postgres.sql` — note `DROP ROLE
repody` prints a harmless warning when connected as `repody`, while all application databases and
roles recreate cleanly), copy `restore/data/dump/hatchet-config` into the `repody_hatchet-config`
volume and `restore/data/documents` into the `repody_seaweedfs-data` volume, and deploy.

## Resources

Memory limits in [`compose.yaml`](compose.yaml) (ceilings, not reservations):

| Service                | Limit                                   | Notes                                                                                               |
| ---------------------- | --------------------------------------- | --------------------------------------------------------------------------------------------------- |
| `fraud-worker`         | 2 GiB                                   | Linux forkserver RSS sandbox (`250 + 2 × 768 + 256 ≤ 2048 MiB`)                                     |
| `idp-worker`           | 1.5 GiB                                 | Renders PDF pages; up to `IDP_WORKER_CONCURRENCY` tasks at once                                     |
| `keycloak`             | 1.5 GiB                                 | Optimized build (`kc.sh build`); JVM takes ~70% of limit                                            |
| `postgres`             | 2 GiB                                   | Postgres 19 (`shared_buffers=256MB`, `effective_cache_size=1280MB`); ~12 MiB a connection, measured |
| `core-api`             | 768 MiB                                 | Single FastAPI control plane; uploads buffer in 256 MiB `/tmp` tmpfs                                |
| `core-worker`          | 768 MiB                                 | Durable Hatchet orchestrator (`pool=core`)                                                          |
| `hatchet-lite`         | 768 MiB                                 | Hatchet engine, API and loopback dashboard                                                          |
| `web`                  | 512 MiB                                 | Next.js 16 standalone server on Alpine                                                              |
| `seaweedfs`            | 512 MiB                                 | S3-compatible object storage                                                                        |
| `cloudflared`          | 128 MiB                                 | Outbound Cloudflare Tunnel connector                                                                |
| `bugsink`              | 768 MiB                                 | Optional `errors` profile                                                                           |
| `loki, alloy, grafana` | 1 GiB, 256 MiB, 768 MiB                 | Optional `logs` profile                                                                             |
| **Total limits**       | **~10.4 GiB** (~13.1 GiB with profiles) | Ceilings, not reservations; idle usage is typically 2–3 GiB per stack                               |

Model calls go to Modal, 4 at a time (`IDP_INFERENCE_CONCURRENCY`, matching Modal `MAX_INPUTS`).
Every container runs with `no-new-privileges:true` (enforced by `check_compose.py`), and all
Repody app containers plus `seaweedfs`, `cloudflared`, `loki`, `alloy`, and `bugsink-init` run
with `cap_drop: [ALL]` and read-only root filesystems.

## Postgres

One Postgres 19 cluster per stack holds `repody_core`, `keycloak`, `hatchet`, and optional
`bugsink`. Its connection budget (`max_connections=120`) and NVMe settings live in `compose.yaml`:

- **Statements slower than 500 ms** are logged without their parameters, which can be client data.
  They go to the journal and to Grafana, like every log line (service `postgres`).
- **Query statistics** (`pg_stat_statements`) are enabled on `postgres` and `repody_core`:

  ```bash
  docker compose --env-file .env --env-file release.env exec postgres psql -U repody -d repody_core -c "SELECT calls, round(mean_exec_time) AS mean_ms, left(query, 120) FROM pg_stat_statements ORDER BY mean_exec_time DESC LIMIT 15"
  ```

- **A new major version** (for example 18 to 19) does not start on the previous major's data:
  the image keeps each major in its own folder (`/var/lib/postgresql/<major>/docker`) and refuses
  to start while an older one is on the volume. The deploy then puts the running release's
  Postgres back and fails. Either move the data with `pg_upgrade` or a dump and restore (the
  deploy's `backups/pre-*.sql.gz`, [Backups](#backups)), or start empty by removing the old
  folder, then deploy again:

  ```bash
  docker compose --env-file .env --env-file release.env stop
  docker run --rm -v <project>_postgres-data:/data alpine rm -rf /data/18
  # Hatchet's token lives in its database: an empty one needs a new token.
  docker run --rm -v <project>_hatchet-token:/token alpine rm -f /token/token
  ```

  On an empty cluster the init script creates the roles and databases, `core-migrate` the schema,
  Keycloak imports the realm, and `hatchet-token` writes a new token.

## Hatchet

Hatchet Lite queues pipelines, enforces timeouts and per-client limits, and runs scheduled crons.
Its dashboard listens on the server's loopback:

```bash
ssh -N -L 8888:127.0.0.1:8888 deploy@<server>
```

Then open `http://localhost:8888` and sign in as `REPODY_ADMIN_EMAIL` with `HATCHET_ADMIN_PASSWORD`.
Its config and keys live in the `hatchet-config` volume; run history is kept 7 days. The API and
workers never need a token in `.env`: `hatchet-token` writes one once into the `hatchet-token`
volume when absent.

## Logs

Every container logs to the server's journal (`logging` in compose.yaml), tagged with its name:
`repody-core-api-1`, `repody-core-worker-1`, `repody-idp-worker-1`, `repody-fraud-worker-1`,
`repody-web-1`, … and `repody-staging-core-api-1` for staging. The journal is on disk
(`/var/log/journal`), so logs outlive container recreations and reboots. journald keeps at most
10% of the disk, capped at 4 GB, dropping the oldest first. All 4 Python services write one JSON
object per line; answered health checks are not logged.

This is how one server with journald keeps its logs. Another installation sends the same JSON
lines to the logging it already has: on Kubernetes, the cluster's node agent reads them from
stdout ([docs/CLUSTER.md](../../docs/CLUSTER.md#observability), "Observability"); on a client's own
Compose server, the `logs` and `errors` profiles are optional.

```bash
journalctl -t repody-core-api-1 -t repody-core-worker-1 --since "1 hour ago" -o cat     # read
journalctl -t repody-core-api-1 -t repody-idp-worker-1 -t repody-fraud-worker-1 -f -o cat # follow
journalctl -t repody-core-worker-1 --since today -o cat | grep '"level": "error"'       # errors
journalctl --disk-usage
```

`docker compose … logs` still works for the running containers. The deploy user reads the
journal as a member of `systemd-journal` ("Prepare the server").

### Searching them in Grafana

With the `logs` profile, Alloy reads this stack's lines from the journal (read only; staging's
and the system's stay out), Loki keeps them 30 days, and Grafana shows them at `LOGS_HOST` behind
Cloudflare Access. In Grafana, **Drilldown → Logs** or **Explore** with the Loki source:

```logql
{service="core-api"} | json                                           # Core Spine API
{service=~"core-api|core-worker|idp-worker|fraud-worker", level="error"} # Python service errors
{service="idp-worker"} |= "Traceback"                                 # a word
{service=~"core-api|core-worker"} | trace_id="4bf92f3577b34da6a3ce929d0e0e4736"
```

Each line has the labels `service` (compose service), `container`, `environment` and, for the
API and worker's JSON, `level`. Traces, metrics and their tools (Tempo, Prometheus) are for local
development only (docs/LOCAL.md): tracing is off in production.

Grafana also provisions three alert rules from `compose.yaml`: **No good backup in 26 hours** (set
`BACKUP_ALERT_PAUSED=true` in `.env` on stacks without off-site backups, such as staging) and
**Error-level log lines** (any `error` or `critical` line in the last 5 minutes), and **A Postgres
process was killed** (Postgres's own "was terminated by signal" line, for example the kernel's OOM
killer: Postgres then restarts every session). All three notify
Grafana's default contact point (**Alerting → Contact points**).

Setting it up (once per stack):

1. In `.env`: add `logs` to `COMPOSE_PROFILES` (`COMPOSE_PROFILES=errors,logs`), `LOGS_HOST`,
   and `GRAFANA_ADMIN_PASSWORD="$(openssl rand -hex 16)"`.
2. In Access, an application for `LOGS_HOST` that allows only your email; then the tunnel route
   `LOGS_HOST` → `http://grafana:3000`.
3. Deploy. Sign in as `REPODY_ADMIN_EMAIL` with `GRAFANA_ADMIN_PASSWORD`.

## Errors

The API, the workers and the web server report each error, with its traceback and request, to
Bugsink on the same server (no outside service). Bugsink is at `ERRORS_HOST`, behind Cloudflare
Access; its data is a `bugsink` database in the stack's Postgres, so the nightly backup has it.
Each project keeps its latest 10,000 events (Bugsink evicts older ones as new ones arrive). The browser's errors reach it too: the page reports to `/api/errors` on its own origin, and the web server forwards them (Sentry's [tunnel](https://docs.sentry.io/platforms/javascript/configuration/tunneling/)), so Bugsink stays on the private network. There are no
email alerts unless Bugsink gets an SMTP server (`EMAIL_HOST`, …): open its page to check.

### Setting it up (once per stack)

1. In `.env`: `COMPOSE_PROFILES=errors`, `ERRORS_HOST`, and three new secrets:
   ```bash
   printf 'BUGSINK_SECRET_KEY=%s\nBUGSINK_DB_PASSWORD=%s\nBUGSINK_ADMIN_PASSWORD=%s\n' \
     "$(openssl rand -hex 32)" "$(openssl rand -hex 24)" "$(openssl rand -hex 16)" >> .env
   ```
2. In the tunnel, route `ERRORS_HOST` to `http://bugsink:8000`, and add it to an Access application
   that allows only your email (as `kc-admin`).
3. Deploy (or `docker compose … up -d --wait`). `bugsink-init` creates the database the first time.
4. Make the project and point the app at it. The DSN uses the stack network, never the public
   host:
   ```bash
   docker compose --env-file .env --env-file release.env exec -T bugsink bugsink-manage shell -c \
     "from projects.models import Project; p, _ = Project.objects.get_or_create(name='repody'); print(p.dsn)"
   ```
   Put the printed DSN in `.env` as `BUGSINK_DSN`, with `https://<ERRORS_HOST>` replaced by
   `http://bugsink:8000` (`http://<key>@bugsink:8000/1`), and run `up -d --wait` again.
   From then on, each deploy's `bugsink-project` recreates that project from `BUGSINK_DSN` if
   Bugsink's database lost it, and the smoke test fails if Bugsink refuses a report.
5. Sign in at `https://<ERRORS_HOST>` as `REPODY_ADMIN_EMAIL` with `BUGSINK_ADMIN_PASSWORD`.

## Operating it

From your machine, run `tailscale ssh deploy@<server>`, then `cd /opt/repody` (or
`cd ~/repody-staging`: its `.env` names its own project, so the same commands act on staging only):

| Task                | Command                                                                      |
| ------------------- | ---------------------------------------------------------------------------- |
| Status              | `docker compose --env-file .env --env-file release.env ps`                   |
| Logs                | `journalctl -t repody-core-api-1 -t repody-core-worker-1 -f -o cat` ("Logs") |
| Restart one service | `docker compose --env-file .env --env-file release.env restart core-worker`  |
| Disk                | `docker system df`                                                           |

## Troubleshooting

| Symptom                                                     | Check                                                                                                    |
| ----------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| Deploy stops with `required variable … is missing`          | That variable in `/opt/repody/.env`                                                                      |
| `Join the tailnet` fails                                    | The federated identity's tag is `tag:ci`, and the policy has the `tag:ci` owner, grant and SSH rule      |
| 502 from the app host                                       | `docker compose … logs cloudflared`; the tunnel routes use the service names `web` and `keycloak`        |
| Sign-in fails with `invalid redirect_uri`                   | `APP_HOST` matches the domain; it was baked into the realm on first import (fix it in the admin console) |
| A run fails with a model timeout right after a Modal deploy | Wake the model first (deploy/modal/README.md, "Check it")                                                |
| `core-migrate` exited with an error                         | `docker logs <project>-core-migrate-predeploy`; nothing was recreated, the previous release still runs   |
