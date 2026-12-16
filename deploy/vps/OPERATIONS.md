# Operate Repody on a VPS

Releasing, staging, backups, resources, logs and errors, day to day. What the stack is:
[README.md](README.md). Setting it up: [SETUP.md](SETUP.md).

## Tools

Each deploy copies these to `tools/` in the stack's directory (the release's own versions). Run
them from that directory (`/opt/repody`, or `/home/deploy/repody-staging` for staging):

| Tool                                | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ----------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `sh tools/setup-tester-client.sh`   | Creates the smoke test's account: the service account `repody-tester`, operator in the client company `client-repody-test` (and admin on staging, where the test harnesses publish workflows); its secret (`TESTER_CLIENT_SECRET`) is created in `.env` and never printed. On staging only, also `tester@staging.repody.com`, a person in the same company who signs in in the browser for UI tests (password `UI_TESTER_PASSWORD` in `.env`) |
| `tools/smoke_test.py`               | One real pipeline run, end to end, as `repody-tester`: a generated one-page invoice through extraction on the GPU, the report, the credits charged, and nothing visible outside its company. A few credits and a little GPU time per run                                                                                                                                                                                                      |
| `tools/backup.sh`                   | Encrypted nightly off-site backup (`restic`), repository check, and isolated `restore-test`                                                                                                                                                                                                                                                                                                                                                   |
| `tools/recreate_changed_configs.py` | Recreates services whose inline Compose `configs:` SHA-256 changed on deploy                                                                                                                                                                                                                                                                                                                                                                  |

Automatic deployments check for the tester before changing the stack. A manual deployment
can bootstrap a stack without a tester but produces no promotion evidence. A failed SSH
connection or unreadable configuration stops the deployment. Provision the account with
`sh tools/setup-tester-client.sh` and rerun master CI to qualify a build for release.

The staging browser tester receives `UI_TESTER_PASSWORD` only at creation. Rerunning
setup preserves the existing password and required actions. Rotate the credential
separately in Keycloak and staging configuration.

To run the smoke test by hand:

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

   A successful smoke command must also print its completion line. Only a master push
   that passes staging publishes `staged-images-<attempt>`, a GitHub Actions artifact
   containing the five signed image references by digest. It contains no credentials.
   Retention is 90 days. For missing or expired evidence, rerun all jobs of the original
   master CI run and verify the new staging result before retrying the release.

   `release.yml` checks master ancestry and downloads the receipt from the successful
   master CI attempt for the tagged commit. It verifies every reference and master
   signature before creating any version tags. Automatic production deployment compares
   the resolved image list with the receipt checksum before connecting to the VPS.
   A mismatch stops deployment. Investigate changed registry tags before retrying.

3. **To try a branch on staging before merging**, tag it as a pre-release:
   `git tag v1.7.0-rc.1 && git push origin v1.7.0-rc.1`. CI tests and builds it, and deploys it
   to staging only. The next merge to `master` replaces it.

**Rolling back:** run **Actions → Deploy** from the older release's tag (_Use workflow from →
Tags → v1.6.2_) with that version and the target `production`.
This manual path verifies signed version tags independently of staging artifact retention.
It does not repeat the automatic promotion checksum comparison.

## Staging

Setting it up: [SETUP.md, step 7](SETUP.md#7-staging-once).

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

## Backups

Setting it up: [SETUP.md, step 8](SETUP.md#8-backups-once-per-stack).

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

### Restoring after losing the server

Set up a new server ([1. Prepare the server](SETUP.md#1-prepare-the-server-once)), put back `.env` (kept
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
| `idp-worker`           | 2 GiB                                   | Renders PDF pages and reads three at once with OCR; 1.3 GiB peak, measured                          |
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
Every container runs with `no-new-privileges:true` (enforced by `check_compose.py`); all
Repody app containers plus `cloudflared` and `bugsink-init` run with `cap_drop: [ALL]` and
read-only root filesystems, while `loki` and `alloy` run with `cap_drop: [ALL]`.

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
{service="core-api"} | json                                              # Core Spine API
{service=~"core-api|core-worker|idp-worker|fraud-worker", level="error"} # Python service errors
{service="idp-worker"} |= "Traceback"                                    # a word
{service=~"core-api|core-worker|idp-worker|fraud-worker|web"} | pipeline_id="<id>" # follow a run
{service=~"core-api|web"} | request_id="<id>"                            # follow a request
```

Each line has the labels `service` (compose service), `container`, `environment`, and a canonical
`level` (`debug`, `info`, `warning`, `error`, `critical`) normalized across both JSON services and
infrastructure containers (`postgres`, `keycloak`, `hatchet-lite`, `seaweedfs`, `cloudflared`,
`bugsink`, `loki`, `grafana`). High-cardinality correlation fields (`request_id`, `pipeline_id`,
`case_id`, `account_id`, `artifact_id`, `approval_id`, `workflow_run_id`, `logger`, `trace_id`)
are attached as Loki 3.x structured metadata. OpenTelemetry SDK tracing is disabled on the VPS
(`OTEL_SDK_DISABLED=true`).

Grafana also provisions three alert rules from `compose.yaml`: **No good backup in 26 hours** (set
`BACKUP_ALERT_PAUSED=true` in `.env` on stacks without off-site backups, such as staging),
**Error-level log lines** (any `error` or `critical` line from any service except Postgres in the
last 5 minutes), and **A Postgres process crashed or was killed** (Postgres `was terminated by
signal` or `PANIC:` lines, so routine handled constraint errors don't false-alert). All three notify
Grafana's default contact point (**Alerting → Contact points**).

Setting it up: [SETUP.md, step 10](SETUP.md#10-logs-once-per-stack).

## Errors

Setting it up: [SETUP.md, step 9](SETUP.md#9-error-tracking-once-per-stack).

The API, the workers and the web server report each error, with its traceback and request, to
Bugsink on the same server (no outside service). Bugsink is at `ERRORS_HOST`, behind Cloudflare
Access; its data is a `bugsink` database in the stack's Postgres, so the nightly backup has it.
Each project keeps its latest 10,000 events (Bugsink evicts older ones as new ones arrive). The browser's errors reach it too: the page reports to `/api/errors` on its own origin, and the web server forwards them (Sentry's [tunnel](https://docs.sentry.io/platforms/javascript/configuration/tunneling/)), so Bugsink stays on the private network. There are no
email alerts unless Bugsink gets an SMTP server (`EMAIL_HOST`, …): open its page to check.

## Operating it

From your machine, run `tailscale ssh deploy@<server>`, then `cd /opt/repody` (or
`cd ~/repody-staging`: its `.env` names its own project, so the same commands act on staging only):

| Task                | Command                                                                      |
| ------------------- | ---------------------------------------------------------------------------- |
| Status              | `docker compose --env-file .env --env-file release.env ps`                   |
| Logs                | `journalctl -t repody-core-api-1 -t repody-core-worker-1 -f -o cat` ("Logs") |
| Restart one service | `docker compose --env-file .env --env-file release.env restart core-worker`  |
| Disk                | `docker system df`                                                           |

The realm file is read only when the realm does not exist yet. A change to its settings reaches a
running Keycloak from the stack's directory, like this one (sign-in pages in French and English,
needed once on a realm created before v2.2.0):

```bash
docker compose --env-file .env --env-file release.env exec -T keycloak sh -eu -c '
  kc=/opt/keycloak/bin/kcadm.sh
  KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" $kc config credentials \
    --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
  $kc update realms/repody -s internationalizationEnabled=true \
    -s "supportedLocales=[\"en\",\"fr\"]" -s defaultLocale=fr'
```

## Troubleshooting

| Symptom                                                     | Check                                                                                                    |
| ----------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| Deploy stops with `required variable … is missing`          | That variable in `/opt/repody/.env`                                                                      |
| `Join the tailnet` fails                                    | The federated identity's tag is `tag:ci`, and the policy has the `tag:ci` owner, grant and SSH rule      |
| 502 from the app host                                       | `docker compose … logs cloudflared`; the tunnel routes use the service names `web` and `keycloak`        |
| Sign-in fails with `invalid redirect_uri`                   | `APP_HOST` matches the domain; it was baked into the realm on first import (fix it in the admin console) |
| A run fails with a model timeout right after a Modal deploy | Wake the model first (deploy/modal/README.md, "Check it")                                                |
| `core-migrate` exited with an error                         | `docker logs <project>-core-migrate-predeploy`; nothing was recreated, the previous release still runs   |
