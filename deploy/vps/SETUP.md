# Set up Repody on a VPS

Once per server, then once per stack. What the stack is and how a
deploy works: [README.md](README.md). Running it day to day: [OPERATIONS.md](OPERATIONS.md).

## What you need

- A VPS: Ubuntu 24.04 LTS, 4–6 vCPU, 16 GB RAM recommended when running `logs` and `errors` profiles
  (container limits total 10.88 GiB for the base stack, 13.25 GiB with `logs` and `errors` profiles,
  13.75 GiB peak during `core-migrate`; live idle RSS across all 14 containers is ~4 GiB), 80 GB disk.
- A domain on Cloudflare (free plan), and free Cloudflare Zero Trust and Tailscale accounts.
- Published images. Every master commit whose CI passes publishes `repody-core`, `repody-idp`,
  `repody-fraud`, `repody-web`, and `repody-keycloak`, signed, tagged with the commit (`ci.yml` and
  `images-ghcr.yml`).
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
   - **Deployment branches and tags:** selected ones, only the branch `master`. No other
     branch can then deploy, or get its Tailscale identity.

## 5. Deploy

Merge to `master` ([Releasing](OPERATIONS.md#releasing)), or run **Actions → Deploy → Run workflow** from
`master` with a commit's first 12 characters. The first deploy is by hand: it runs without the
smoke test's account (step 7). The first
deploy creates the databases. Postgres turns healthy and the migrations run first, beside the
release that is running: a failing migration stops the deploy before any service is recreated,
so the stack keeps running its previous release. Then SeaweedFS and Hatchet Lite turn healthy,
`hatchet-token` writes a new Hatchet API token, and Keycloak, the API, the workers, web and
cloudflared start. If a service does not turn healthy, the deploy restores the `.prev` files,
starts the previous release again (migrations are expand/contract, so it runs on the new schema),
and fails. The run also fails if `https://app.example.com` doesn't answer.

**Rolling back** is the same thing: run Deploy with an earlier commit. Migrations are
forward-only and expand/contract: a release only removes what the release before it had stopped
using, so the previous release runs on the newer schema. Its `core-migrate` sees a revision it
doesn't know, logs "The database is at …, newer than this release: a rollback", and leaves the
schema as it is. Going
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

## 7. The smoke test's account (once)

After the first deploy, from the stack's directory, run `sh tools/setup-tester-client.sh`. It creates
the service account the smoke test signs in with, in its own client company
([OPERATIONS.md, Tools](OPERATIONS.md#tools)). Until it exists, a merge to `master` refuses to deploy.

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
   `backups/offsite.log` and to the journal as `repody-backup` where Alloy collects it: Grafana alerts when no backup has succeeded for 26 hours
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
