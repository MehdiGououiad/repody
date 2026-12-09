# Set up Repody on a VPS

Once per server, then once per stack (production, staging). What the stack is and how a
deploy works: [README.md](README.md). Running it day to day: [OPERATIONS.md](OPERATIONS.md).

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
usermod -aG systemd-journal deploy   # reads the stack's logs (OPERATIONS.md, "Logs")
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

Push a release tag ([Releasing](OPERATIONS.md#releasing)), or run **Actions → Deploy → Run workflow** from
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

## 7. Staging (once)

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

## 8. Backups (once per stack)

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
   ([OPERATIONS.md, Logs](OPERATIONS.md#logs)).

Check the repository now and then (`bash tools/backup.sh check`), and run the restore test after
changing anything here. With `HEALTHCHECK_URL` set, a night without a good backup sends an email.

## 9. Error tracking (once per stack)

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

## 10. Logs (once per stack)

1. In `.env`: add `logs` to `COMPOSE_PROFILES` (`COMPOSE_PROFILES=errors,logs`), `LOGS_HOST`,
   and `GRAFANA_ADMIN_PASSWORD="$(openssl rand -hex 16)"`.
2. In Access, an application for `LOGS_HOST` that allows only your email; then the tunnel route
   `LOGS_HOST` → `http://grafana:3000`.
3. Deploy. Sign in as `REPODY_ADMIN_EMAIL` with `GRAFANA_ADMIN_PASSWORD`.
