# Environment variables

The API and the worker read every `AUDIT_*` variable through one model,
[`backend/src/repody/settings.py`](../backend/src/repody/settings.py); anything unset uses the
default there. Locally, copy `deploy/env/compose.env.example` to `backend/.env` (and
`deploy/env.auth.example` to `.env.local` for Better Auth). On Kubernetes the Helm chart renders
`config` into a ConfigMap and reads credentials from the `existingSecret`
([docs/CLUSTER.md](../docs/CLUSTER.md#2-runtime-secret)). List values (`AUDIT_CORS_ORIGINS`,
`AUDIT_OIDC_ISSUER_ALIASES`, `AUDIT_UPLOAD_ALLOWED_MIME_TYPES`) are comma-separated.

## Services

| Variable                                                 | Default                     | Purpose                                                                                                                                                 |
| -------------------------------------------------------- | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AUDIT_DATABASE_URL`                                     | local Postgres              | `postgresql+asyncpg://…` (secret)                                                                                                                       |
| `AUDIT_DB_POOL_SIZE`                                     | `10`                        | Connections per process                                                                                                                                 |
| `HATCHET_CLIENT_TOKEN`                                   | —                           | Hatchet API token: the run queue and the maintenance cron (secret). Compose: written by `bun run platform` (local) or the `hatchet-token` service (VPS) |
| `HATCHET_CLIENT_HOST_PORT` / `HATCHET_CLIENT_SERVER_URL` | from the token              | Hatchet's gRPC address and API URL, when the token's are not reachable from the container                                                               |
| `HATCHET_CLIENT_TLS_STRATEGY`                            | `tls`                       | `none` for an engine on a private network without TLS (Compose)                                                                                         |
| `AUDIT_S3_ENDPOINT_URL`                                  | `http://localhost:8333`     | S3-compatible storage for uploaded documents                                                                                                            |
| `AUDIT_S3_ACCESS_KEY` / `AUDIT_S3_SECRET_KEY`            | Compose: SeaweedFS dev keys | Storage credentials (secret)                                                                                                                            |
| `AUDIT_S3_BUCKET`                                        | `audit-documents`           | Created at API start when missing                                                                                                                       |
| `AUDIT_S3_SOURCE_BUCKETS`                                | empty                       | Comma-separated additional source buckets IDP may read. Source files without a bucket use `AUDIT_S3_BUCKET`.                                            |
| `AUDIT_S3_REGION`                                        | `us-east-1`                 | The storage's region (SeaweedFS ignores it)                                                                                                             |

## Platform

| Variable                          | Default         | Purpose                                                                                            |
| --------------------------------- | --------------- | -------------------------------------------------------------------------------------------------- |
| `AUDIT_DEPLOYMENT_ENVIRONMENT`    | `development`   | `production` and `staging` require OIDC                                                            |
| `AUDIT_DEBUG`                     | `false`         | Debug log level                                                                                    |
| `AUDIT_LOG_JSON`                  | `true`          | JSON log lines (`false`: console)                                                                  |
| `AUDIT_CORS_ORIGINS`              | empty (no CORS) | Browser apps on other origins that call the API directly (the web app goes through its own server) |
| `AUDIT_SEED_ON_STARTUP`           | `false`         | Load the demo workflow at API start                                                                |
| `AUDIT_RUN_MIGRATIONS_ON_STARTUP` | `false`         | Container entrypoint runs `alembic upgrade head` first                                             |

## Auth (Keycloak)

| Variable                    | Default                                  | Purpose                                                      |
| --------------------------- | ---------------------------------------- | ------------------------------------------------------------ |
| `AUDIT_OIDC_ENABLED`        | `false`                                  | Require Keycloak tokens (off: every caller is a local admin) |
| `AUDIT_OIDC_ISSUER`         | —                                        | Realm URL, e.g. `https://auth.example.com/realms/repody`     |
| `AUDIT_OIDC_ISSUER_ALIASES` | —                                        | The same realm under other host names                        |
| `AUDIT_OIDC_AUDIENCE`       | —                                        | Expected `aud` (client id); unset: not checked               |
| `AUDIT_OIDC_JWKS_URL`       | `{issuer}/protocol/openid-connect/certs` | Signing keys                                                 |

## Uploads and inference

| Variable                          | Default                    | Purpose                                                                                                                                                                                                                                                                                                                                                     |
| --------------------------------- | -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AUDIT_MAX_UPLOAD_BYTES`          | 25 MiB                     | Per file                                                                                                                                                                                                                                                                                                                                                    |
| `AUDIT_MAX_UPLOAD_FILES`          | `20`                       | Per run                                                                                                                                                                                                                                                                                                                                                     |
| `AUDIT_MAX_REQUEST_BYTES`         | 100 MiB                    | A whole upload request (all files and fields), counted as it arrives; keep the web app's `proxyClientMaxBodySize` (`next.config.ts`) at the same size                                                                                                                                                                                                       |
| `AUDIT_UPLOAD_ALLOWED_MIME_TYPES` | PDF, PNG, JPEG, WebP       | Checked on the file's bytes                                                                                                                                                                                                                                                                                                                                 |
| `AUDIT_INFERENCE_BASE_URL`        | `http://127.0.0.1:8081/v1` | OpenAI-compatible llama-server serving NuExtract                                                                                                                                                                                                                                                                                                            |
| `AUDIT_INFERENCE_API_KEY`         | `local`                    | Bearer token for the endpoint (secret)                                                                                                                                                                                                                                                                                                                      |
| `AUDIT_INFERENCE_MODEL`           | `nuextract3-q8_0`          | Model id from `/v1/models`                                                                                                                                                                                                                                                                                                                                  |
| `AUDIT_INFERENCE_TIMEOUT_SECONDS` | `180`                      | Per model call; must fit in the run timeout                                                                                                                                                                                                                                                                                                                 |
| `AUDIT_INFERENCE_PROBE`           | `true`                     | `false` for an endpoint that scales to zero: Settings then shows the model as on demand instead of waking it                                                                                                                                                                                                                                                |
| `AUDIT_INFERENCE_CONCURRENCY`     | `1`                        | Model requests in flight per process: set to the server's parallel slots (llama-server `--parallel`, Modal `MAX_INPUTS`). Whatever it is, a process holds at most 40 rendered pages at once (`extraction.pipeline.PAGES_IN_FLIGHT`), so a long scan waits its turn instead of filling the worker's memory                                                   |
| `AUDIT_SECOND_READ`               | `all`                      | A second read of each document with fields, at half the pixels, compared field by field: a field the two reads disagree on is flagged and the run needs review instead of passing (`extraction.pipeline`). `images`: PNG, JPEG and WebP files only; `off`: one read. It doubles the model time of the documents it reads; credits count the first read only |
| `AUDIT_INFERENCE_CONTEXT_TOKENS`  | unset                      | The model's context (vLLM `--max-model-len`; 131072 on Modal). Set, a document whose request would not fit (its pages at 170 DPI and at least 3 MP, about 2.9k tokens an A4 page; its examples; its answer) is refused with 422 when the run starts, before it is queued or paid for. Unset: no check                                                       |
| `AUDIT_MAX_PAGES_PER_DOCUMENT`    | all                        | Cap pages sent to the model (match `--limit-mm-per-prompt`)                                                                                                                                                                                                                                                                                                 |
| `AUDIT_MAX_PAGES_PER_RUN`         | all                        | Pages one run may send the model, all its documents together; checked from the files before the run is queued (422)                                                                                                                                                                                                                                         |
| `AUDIT_MAX_OUTPUT_TOKENS`         | `16384`                    | The longest answer the model may write. A schema without tables or lists gets less, by its size, so an answer that loops stops early                                                                                                                                                                                                                        |
| `AUDIT_MAX_JSON_BYTES`            | 2 MiB                      | Every other request body (workflow definitions), counted as it arrives, with or without a Content-Length; larger ones get 413                                                                                                                                                                                                                               |

## Runs

| Variable                            | Default | Purpose                                                                                                                 |
| ----------------------------------- | ------- | ----------------------------------------------------------------------------------------------------------------------- |
| `AUDIT_WORKER_CONCURRENCY`          | `4`     | Runs one worker takes at once (its Hatchet slots)                                                                       |
| `AUDIT_RUN_TIMEOUT_MINUTES`         | `5`     | Hatchet's execution timeout: a longer run is cancelled and failed. A run that waits over an hour for a worker fails too |
| `AUDIT_MAX_QUEUED_RUNS`             | `200`   | Starting a run answers 503 beyond this (`0` = no cap)                                                                   |
| `AUDIT_RUNS_PER_MINUTE_PER_CLIENT`  | `600`   | Runs one API key or user starts a minute; more wait their turn in Hatchet (`0` = no limit)                              |
| `AUDIT_RUNS_IN_PROGRESS_PER_CLIENT` | `2`     | Runs one API key or user has in progress at once; clients take turns (Hatchet round robin)                              |
| `AUDIT_RUN_RETENTION_DAYS`          | `0`     | Delete finished runs (and their uploaded files) older than this (`0` = keep); the maintenance cron runs every minute    |
| `AUDIT_HEALTH_TIMEOUT_SECONDS`      | `2`     | `GET /v1/healthz` reports the database down when it does not answer within this                                         |

## Credits

Every run is metered: 1 credit = 1 page sent to the model, plus `AUDIT_CREDIT_RUN_FEE` per run.
A run holds its estimate (its files' pages) when it is queued. It then pays the pages it sent
when done (those of a request that timed out too, never those of a file that could not be read
or a request the model server refused), its estimate when it failed after it started, and nothing
when it never started. A done run always pays the run fee, even one whose documents never reached
the model: the model was woken for it. Usage per account: `GET /v1/credits/usage?since=&until=`.

| Variable                 | Default | Purpose                                                                                                                        |
| ------------------------ | ------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `AUDIT_CREDITS_ENFORCED` | `false` | Refuse a run (402) when its account cannot pay its estimate. Off: runs are metered, never refused (an on-premise installation) |
| `AUDIT_CREDIT_RUN_FEE`   | `0`     | Credits per run on top of its pages: the GPU's start and idle time a run causes on a model that scales to zero                 |

**Accounts.** A client company is a Keycloak group named `client-<name>`. Its users see and change
only its workflows, runs and audits, and its credits pay their runs and its workflows' API-key runs.
Users outside any client group (every user of a single-client installation) and `platform_admin`
see everything; their workflows are shared: every client reads and duplicates them, none edits or
runs them. Their runs are charged to the `deployment` account, which is metered and never refused.

**Granting.** A `platform_admin` grants credits in Admin (a negative amount takes them back), or
through its API, which records who did it in the audit log:

```bash
curl -X POST https://<app>/api/v1/admin/clients/client-acme/credits -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" -d '{"amount": 200, "note": "trial"}'
```

**Sizing for the Modal GPU** (measured in deploy/modal/README.md: about 10 s per page at worst,
Markdown; 1–4 s for a field extraction; about 75 s of start and idle time per isolated run). With
`AUDIT_CREDIT_RUN_FEE=8`, 200 credits cost at most about $1 on an L4 ($0.80/h) and $1.20 on an A10
($1.10/h), for Markdown-only runs. Field extraction costs a fraction of that.

**Keycloak setup.** The realm files map group membership into the access token (`groups`, the
`repody-web` client) and the production realm sets a password policy. A realm imported before
that has neither: add them once in the admin console:

1. Clients → `repody-web` → Client scopes → `repody-web-dedicated` → Add mapper → By configuration →
   Group Membership. Name and token claim name `groups`, Full group path off, Add to access token on.
2. Realm settings → Policies → Password policy: Minimum length 12, Not username, Password history 3.
3. Groups → Create group `client-<name>` per client, and add its users (with the `operator` or
   `admin` role).

**Asking for more credits.** A client out of credits sees a dialog pointing to the contact page.
The web app reads where it points at runtime:

| Variable (web)            | Default                          | Notes                                           |
| ------------------------- | -------------------------------- | ----------------------------------------------- |
| `REPODY_CONTACT_URL`      | `https://repody.com/fr/contact/` | The contact page, per installation              |
| `REPODY_CONTACT_WHATSAPP` | —                                | A phone number (digits): adds a WhatsApp button |

## Admin area

The legacy **Admin** page lets platform admins manage client companies: create a client
(its Keycloak group), invite its users with a one-time password, change their role, disable or
remove them, give credits, hand a workflow to a client, see this month's GPU spend, and read the
audit log of every change. Keycloak stays the source of truth for users and passwords.

Repody reaches Keycloak as the `repody-admin` service account (client credentials). It holds only
realm-management's `manage-users`, `view-users`, `query-users` and `query-groups`, and the
`kc-admin-api` client scope Keycloak 26.8.2+ requires for the Admin API. Repody only ever gives a
client role (viewer, operator, admin) and never edits a platform admin; Keycloak itself would let
this account grant any realm role, so keep its secret like the others.

| Variable                             | Default             | Purpose                                                                                                                                                                                                                                              |
| ------------------------------------ | ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AUDIT_KEYCLOAK_ADMIN_CLIENT_SECRET` | —                   | The `repody-admin` client's secret; without it, Admin shows credits and spend but cannot manage clients                                                                                                                                              |
| `AUDIT_TENANCY`                      | `shared`            | `shared` (fails closed): several client companies; a user who is not a platform admin and not in exactly one `client-*` group gets no permission. `single`: one client company per installation (Core reads the same value as `REPODY_CORE_TENANCY`) |
| `AUDIT_KEYCLOAK_ADMIN_CLIENT_ID`     | `repody-admin`      |                                                                                                                                                                                                                                                      |
| `AUDIT_KEYCLOAK_INTERNAL_ISSUER`     | `AUDIT_OIDC_ISSUER` | The realm as the API reaches it, e.g. `http://keycloak:8080/realms/repody`                                                                                                                                                                           |
| `AUDIT_CREDIT_LOW_BALANCE`           | `20`                | Admin flags a client below this; its users see a warning banner                                                                                                                                                                                      |
| `AUDIT_GPU_DOLLARS_PER_HOUR`         | `1.10`              | For Admin's spend estimate (model time × this)                                                                                                                                                                                                       |

**New installation:** the realm files create `repody-admin` with the secret
`KEYCLOAK_ADMIN_CLIENT_SECRET` (VPS `.env`, `openssl rand -hex 32`). **A realm imported before
1.5:** set `KEYCLOAK_ADMIN_CLIENT_SECRET` in `.env`, deploy, then run once on the server, from
`/opt/repody`: `sh setup-admin-client.sh` (copied from `deploy/keycloak/`). It is safe to run
again.

### Core tenant directory

On a modular installation, platform admins can list tenant groups with
`GET /v1/admin/tenants`, provision a tenant with `PUT /v1/admin/tenants/{account_id}`,
and list members with `GET /v1/admin/tenants/{account_id}/members` on Core.
Account IDs start with `client-`. Both list endpoints accept `limit` and `offset`
and return `next_offset`. Provisioning is safe to retry and each successful
request writes a Core audit event with the Keycloak group ID and whether it was
created. Core reads membership from Keycloak.

On `/v1/admin/tenants/{account_id}/members`, `POST` invites a member. Use
`PATCH /{user_id}` to set the member's direct Repody role or enabled state,
`POST /{user_id}/password` to rotate their temporary password, and
`DELETE /{user_id}` to disable and remove them from the group. These actions
require a platform administrator. Membership in multiple tenant groups,
platform administrators, and service accounts require direct Keycloak
administration.

An invitation starts with a disabled group member and enables the member after
their role and password are set. If the invitation fails or its response is
lost, find the member in the directory, reset their password, and enable them
when ready. Invitation and reset responses are non-cacheable and show the
temporary password once. Core records successful changes without logging credentials.
Disabling, removal, password resets, and role changes end Keycloak sessions.
Previously issued access tokens verified offline can remain valid until expiry.

Set `KEYCLOAK_ADMIN_CLIENT_SECRET` in modular Compose to configure the Core API.
On a fresh bundled realm it also supplies the imported `repody-admin` client.
For an existing realm, use the configured client's secret. Set
`OIDC_INTERNAL_ISSUER` to the realm URL reachable from Core when using an external
realm. Outside Compose, the corresponding Core settings are
`REPODY_CORE_KEYCLOAK_ADMIN_CLIENT_SECRET`, `REPODY_CORE_KEYCLOAK_ADMIN_CLIENT_ID`
(default `repody-admin`) and `REPODY_CORE_KEYCLOAK_INTERNAL_ISSUER` (defaults to the OIDC
issuer). The directory requires OIDC and this admin client. The service credential is
configured on the Core API only among Repody application services in the modular stack.

## Access requests

In modular Compose the public `/api/v1/access-requests` URL routes to Core,
including on a Fraud-only installation. Intake starts disabled. Use
`REPODY_CORE_ACCESS_REQUESTS_ENABLED=true` with the existing widget's
`TURNSTILE_SECRET` and set `REPODY_CORE_ACCESS_REQUEST_ORIGIN` to the exact
site origin (default `https://repody.com`). If the widget sends an action, set
`REPODY_CORE_ACCESS_REQUEST_TURNSTILE_ACTION` to require that value.
Hosted Core requires a widget secret when intake is enabled.

`REPODY_CORE_ACCESS_REQUESTS_PER_HOUR` defaults to 5 successful challenges per
network per clock hour. The API stores keyed digests and groups IPv6 visitors
by /64. Enable `REPODY_CORE_ACCESS_REQUEST_TRUST_CF_IP` only when the proxy is
reachable exclusively through trusted Cloudflare ingress. Otherwise the API
uses the immediate connection address. Core's worker deletes expired rate
windows daily and removes declined requests after
`REPODY_CORE_ACCESS_REQUEST_RETENTION_DAYS` (default 90).

Core platform admins list requests and decide them at `/v1/admin/requests`.
Approval provisions a member when needed and commits the starting credits
with the decision. When the user already belongs to the chosen tenant, Core
preserves their role and password and returns their ID. If an interrupted
approval leaves a member in Keycloak, retry with that tenant and use the
member password endpoint to issue a new credential if needed.

### Legacy access requests

The site's contact form (repody.com) sends access requests to `POST /api/v1/access-requests`, the
one API route open without a session. A platform admin approves them in Admin, Access requests:
that creates the client (or reuses it), invites the person with a one-time password and gives
starting credits. Each request needs a Cloudflare Turnstile token (when the secret is set) and the
consent box; one network sends at most `AUDIT_ACCESS_REQUESTS_PER_HOUR` (a SHA-256 of its address
is stored, never the address).

| Variable                              | Default | Purpose                                                                                                                                                                           |
| ------------------------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AUDIT_ACCESS_REQUESTS_ENABLED`       | `false` | Take requests at all (Repody's own installation, behind its site). Off: the route answers 404, so a client's installation opens no public form                                    |
| `AUDIT_TURNSTILE_SECRET`              | —       | Turnstile's secret key (widget `repody-access-requests`, site key in `site/lib/site.ts`); unset: no anti-robot check, which production and staging refuse to start with           |
| `AUDIT_ACCESS_REQUESTS_PER_HOUR`      | `5`     | Requests one network may send an hour (429 beyond). The network is Cloudflare's `CF-Connecting-IP`: meaningful only behind Cloudflare, since anyone can set that header elsewhere |
| `AUDIT_ACCESS_REQUEST_RETENTION_DAYS` | `90`    | Declined requests are deleted after this (the maintenance cron); the site's privacy page says so                                                                                  |
| `AUDIT_CORS_ORIGINS`                  | —       | Must list the site's origin (`https://repody.com`), or browsers refuse the form's request                                                                                         |

## Web app

The web container's own environment (Next.js). Locally it comes from `.env.local`
(`deploy/env.auth.example`); on the VPS, from `deploy/vps/compose.yaml`.

| Variable                                                                     | Purpose                                                                                                       |
| ---------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `BETTER_AUTH_URL`                                                            | The app's public URL (sign-in callbacks; requests from another origin are refused)                            |
| `BETTER_AUTH_SECRET`                                                         | Encrypts the session cookie (secret, at least 32 characters)                                                  |
| `AUTH_KEYCLOAK_ID` / `AUTH_KEYCLOAK_SECRET`                                  | The web app's Keycloak client (`repody-web`)                                                                  |
| `AUTH_KEYCLOAK_ISSUER`                                                       | The realm as the browser reaches it                                                                           |
| `AUTH_KEYCLOAK_INTERNAL_ISSUER`                                              | The realm as the web container reaches it (Compose: `http://keycloak:8080/realms/repody`)                     |
| `AUDIT_OIDC_ENABLED`                                                         | `false`: no sign-in, the API's dev user (local only)                                                          |
| `INTERNAL_API_URL` (or `BACKEND_URL`)                                        | Legacy IDP origin. An empty `INTERNAL_API_URL` disables it.                                                   |
| `INTERNAL_CORE_API_URL` (or `CORE_API_URL`)                                  | Where `/api/core/v1/*` goes (Core Spine, including Fraud scan/report routes; Compose: `http://core-api:8000`) |
| `REPODY_ENABLED_MODULES`                                                     | Comma-separated installed product modules (`idp`, `fraud`, or `idp,fraud`)                                    |
| `BUGSINK_DSN` / `BUGSINK_ENVIRONMENT`                                        | Server-side errors to Bugsink, and the environment they are tagged with                                       |
| `NEXT_PUBLIC_BUGSINK_DSN`                                                    | Browser errors to Bugsink; read when the image is built (a build argument)                                    |
| `REPODY_BRAND_NAME`, `_LOGO_URL`, `_ACCENT`, `_BASE`, `_CONTRAST`, `_RADIUS` | White-label name, logo and theme (`lib/theme/brand.ts`); unset keeps Repody's                                 |
| `REPODY_CONTACT_URL` / `REPODY_CONTACT_WHATSAPP`                             | Where a client asks for credits ([Credits](#credits))                                                         |

## Core Spine (`REPODY_CORE_*`)

Core Spine reads `REPODY_CORE_*` through [`services/core/src/repody_core/settings.py`](../services/core/src/repody_core/settings.py).

| Variable                                                           | Default                       | Purpose                                                                                   |
| ------------------------------------------------------------------ | ----------------------------- | ----------------------------------------------------------------------------------------- |
| `REPODY_CORE_DEPLOYMENT_ENVIRONMENT`                               | `development`                 | `production` and `staging` require OIDC                                                   |
| `REPODY_CORE_DATABASE_URL`                                         | local Postgres                | `postgresql+asyncpg://…` (`repody_core`, secret)                                          |
| `REPODY_CORE_S3_ENDPOINT_URL` / `_REGION` / `_BUCKET`              | SeaweedFS / `audit-documents` | Object storage for case uploads                                                           |
| `REPODY_CORE_S3_SOURCE_BUCKETS`                                    | empty                         | Additional buckets Core may serve artifacts from (e.g. `fraud-artifacts`)                 |
| `REPODY_CORE_S3_ACCESS_KEY` / `_SECRET_KEY`                        | dev keys                      | S3 credentials (secret)                                                                   |
| `REPODY_CORE_ENABLED_MODULES`                                      | `idp,fraud`                   | Deployed modules intersected with the offline Ed25519 license                             |
| `REPODY_CORE_LICENSE_TOKEN` / `_LICENSE_PUBLIC_KEY_PEM`            | unset                         | Offline Ed25519 license JWT and public key PEM (secret)                                   |
| `REPODY_CORE_OIDC_ENABLED` / `_ISSUER` / `_AUDIENCE` / `_JWKS_URL` | `false`                       | Keycloak JWT verification (`REPODY_CORE_TENANCY`, as `AUDIT_TENANCY`, scopes the tenants) |
| `REPODY_CORE_ALLOW_LEGACY_IDP_STAGE`                               | `true`                        | Allow the legacy `idp` stage. Modular Compose sets this to `false`.                       |
| `REPODY_CORE_CREDITS_ENFORCED`                                     | `false`                       | Require a reservation before scheduling native tenant IDP work.                           |
| `REPODY_CORE_CREDIT_PAGE_LIMIT`                                    | `20`                          | Maximum reserved credits per PDF when Core enforces balances.                             |
| `REPODY_CORE_HATCHET_ENABLED` / `_WORKER_CONCURRENCY`              | `false` / `8`                 | Durable pipeline scheduling and `pool=core` worker slots                                  |
| `REPODY_CORE_APPROVAL_SLA_HOURS`                                   | `72`                          | Four-Eyes review SLA target                                                               |

## Fraud Shield (`FRAUD_*`)

Fraud Shield runs as a stateless Hatchet worker (`pool=fraud`: no HTTP API, OIDC config or database,
[ADR 014](../docs/adr/014-core-orchestrates-agents.md), [ADR 015](../docs/adr/015-agents-keep-no-tables.md)) and reads `FRAUD_*` through
[`services/fraud/src/repody_fraud/settings.py`](../services/fraud/src/repody_fraud/settings.py).

| Variable                                        | Default           | Purpose                                                                                                                                 |
| ----------------------------------------------- | ----------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| `FRAUD_S3_ENDPOINT_URL` / `_REGION` / `_BUCKET` | `fraud-artifacts` | Bucket where Fraud writes the page previews reviewers see                                                                               |
| `FRAUD_S3_SOURCE_BUCKETS`                       | empty             | Additional buckets Fraud may read source documents from (`audit-documents`)                                                             |
| `FRAUD_S3_ACCESS_KEY` / `_SECRET_KEY`           | dev keys          | S3 credentials (secret)                                                                                                                 |
| `FRAUD_WORKER_CONCURRENCY`                      | `4`               | Concurrent Hatchet task slots per worker replica                                                                                        |
| `FRAUD_MAX_UPLOAD_BYTES` / `FRAUD_MAX_PAGES`    | 25 MiB / 10       | A case's source files in total; pages previewed and compared                                                                            |
| `FRAUD_TRUST_STORE_PEM_PATH`                    | unset             | Optional PEM/DER trust store for local pyHanko PDF signature CA validation                                                              |
| `FRAUD_SANDBOX_MEMORY_MB`                       | 1536              | Address-space limit of the child process that parses one file (Linux). Memory per replica stays under `FRAUD_WORKER_CONCURRENCY` × this |
| `FRAUD_SANDBOX_CPU_SECONDS`                     | 60                | CPU-time limit of that child; it is killed after twice this in wall-clock time (plus 5 s). Over either limit, the file goes to review   |

## Observability

| Variable                  | Purpose                                                                        |
| ------------------------- | ------------------------------------------------------------------------------ |
| `OTEL_SDK_DISABLED=false` | Start the OpenTelemetry agent (traces); `OTEL_*` configure it                  |
| `SENTRY_DSN`              | Send errors to Bugsink (Sentry SDK); the Helm chart maps it from `BUGSINK_DSN` |
