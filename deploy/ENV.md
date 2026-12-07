# Environment variables

Canonical reference for Repody v2.0 runtime configuration. Each Python service reads its own prefix
through Pydantic Settings; anything unset uses the code default below.

- **Core Spine (`REPODY_CORE_*`):** [`services/core/src/repody_core/settings.py`](../services/core/src/repody_core/settings.py)
- **IDP Worker (`AUDIT_*`):** [`services/idp/src/repody_idp/settings.py`](../services/idp/src/repody_idp/settings.py)
- **Fraud Shield Worker (`FRAUD_*`):** [`services/fraud/src/repody_fraud/settings.py`](../services/fraud/src/repody_fraud/settings.py)
- **Web Shell:** Next.js runtime env (`.env.platform.local` locally via `bun run platform setup`; `deploy/vps/compose.yaml` on VPS; Helm `values.yaml` + `existingSecret` on Kubernetes — note Helm's `config:` ConfigMap maps shared `AUDIT_*` keys into `REPODY_CORE_*` / `FRAUD_*` automatically via `_helpers.tpl`).

## Core Spine (`REPODY_CORE_*`)

Core Spine is the sole HTTP API and PostgreSQL 18 owner (`repody_core`).

| Variable                                                  | Default                                     | Purpose                                                                                                                                |
| --------------------------------------------------------- | ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `REPODY_CORE_DEPLOYMENT_ENVIRONMENT`                      | `development`                               | Any value outside `development`/`local`/`test` fails closed (requires OIDC; requires Turnstile if access requests are enabled)         |
| `REPODY_CORE_LOG_JSON`                                    | `true`                                      | Structured JSON logs on stdout (`false`: console)                                                                                      |
| `REPODY_CORE_DATABASE_URL`                                | local Postgres                              | `postgresql+asyncpg://…` (`repody_core_app` with `NOBYPASSRLS` at runtime; `repody_core_migrator` for `alembic upgrade head`) (secret) |
| `REPODY_CORE_DB_POOL_SIZE` / `_DB_MAX_OVERFLOW`           | `10` / `10`                                 | SQLAlchemy async connection pool per process                                                                                           |
| `REPODY_CORE_RUN_MIGRATIONS_ON_STARTUP`                   | `false`                                     | Run Alembic in container entrypoint (off in VPS/K8s where a dedicated migration job runs first)                                        |
| `REPODY_CORE_S3_ENDPOINT_URL` / `_REGION` / `_BUCKET`     | SeaweedFS / `us-east-1` / `audit-documents` | Object storage for uploaded case artifacts                                                                                             |
| `REPODY_CORE_S3_SOURCE_BUCKETS`                           | empty                                       | Comma-separated extra buckets Core may read/serve artifacts from (e.g. `fraud-artifacts`)                                              |
| `REPODY_CORE_S3_ACCESS_KEY` / `_SECRET_KEY`               | dev keys                                    | S3 credentials (secret)                                                                                                                |
| `REPODY_CORE_ENABLED_MODULES`                             | `idp,fraud`                                 | Comma-separated enabled product modules (`idp`, `fraud`), intersected with the offline Ed25519 license                                 |
| `REPODY_CORE_LICENSE_TOKEN` / `_LICENSE_PUBLIC_KEY_PEM`   | unset                                       | Offline Ed25519 license JWT and public key PEM (secret)                                                                                |
| `REPODY_CORE_OIDC_ENABLED`                                | `false`                                     | Require Keycloak Bearer JWTs (fail-closed outside `development`/`local`/`test`)                                                        |
| `REPODY_CORE_OIDC_ISSUER` / `_AUDIENCE` / `_JWKS_URL`     | —                                           | Realm URL, expected `aud` (`repody-api`), and optional internal JWKS URL                                                               |
| `REPODY_CORE_TENANCY`                                     | `shared`                                    | `shared` (fail-closed per `client-*` Keycloak group + Postgres 18 `FORCE RLS`) or `single`                                             |
| `REPODY_CORE_KEYCLOAK_INTERNAL_ISSUER`                    | `REPODY_CORE_OIDC_ISSUER`                   | Internal Keycloak realm URL for Admin API calls (e.g. `http://keycloak:8080/realms/repody`)                                            |
| `REPODY_CORE_KEYCLOAK_ADMIN_CLIENT_ID` / `_CLIENT_SECRET` | `repody-admin` / unset                      | Service account for Admin tenant/user management (`kc-admin-api` scope required on Keycloak 26.8.2+) (secret)                          |
| `REPODY_CORE_HATCHET_ENABLED` / `_WORKER_CONCURRENCY`     | `false` / `8`                               | Enable durable pipeline dispatch (`true` in Compose/Helm) and `pool=core` worker slots                                                 |
| `REPODY_CORE_APPROVAL_SLA_HOURS`                          | `72`                                        | Four-Eyes review SLA target                                                                                                            |
| `REPODY_CORE_CREDITS_ENFORCED`                            | `false`                                     | Refuse pipelines with `402` when account balance is insufficient (`true` on VPS)                                                       |
| `REPODY_CORE_CREDIT_PAGE_LIMIT`                           | `20`                                        | Default max pages per IDP pipeline run (`30` on VPS via `CORE_CREDIT_PAGE_LIMIT`)                                                      |
| `REPODY_CORE_FRAUD_SCANS_PER_HOUR`                        | `120`                                       | Hourly Fraud Shield scan quota per account (enforced on both `/v1/fraud/scans` and `/v1/cases/{id}/pipelines`)                         |
| `REPODY_CORE_MAX_CONCURRENT_PIPELINES_PER_ACCOUNT`        | `4`                                         | Concurrent active pipelines per account                                                                                                |
| `REPODY_CORE_ACCESS_REQUESTS_ENABLED`                     | `false`                                     | Enable public `POST /v1/access-requests` onboarding form (`true` on hosted production)                                                 |
| `REPODY_CORE_ACCESS_REQUEST_ORIGIN`                       | unset                                       | Allowed CORS origin for the public access-request form (e.g. `https://repody.com`)                                                     |
| `REPODY_CORE_ACCESS_REQUEST_TURNSTILE_SECRET` / `_ACTION` | unset / `access-request`                    | Cloudflare Turnstile secret key (required outside dev/test when access requests are enabled) (secret)                                  |
| `REPODY_CORE_ACCESS_REQUESTS_PER_HOUR`                    | `5`                                         | Per-network hourly rate limit (`429` beyond; stores only a SHA-256 hash of client IP)                                                  |
| `REPODY_CORE_ACCESS_REQUEST_RETENTION_DAYS`               | `90`                                        | Automatic purge age for declined access requests                                                                                       |
| `REPODY_CORE_ACCESS_REQUEST_TRUST_CF_IP`                  | `false`                                     | Trust `CF-Connecting-IP` behind Cloudflare Tunnel (`true` on VPS)                                                                      |

### Granting credits & Keycloak setup

A `platform_admin` grants or adjusts credits in the Admin UI or via Core's REST API (direct Core
API host, OIDC Bearer token — never the browser BFF):

```bash
curl -X POST https://<api-host>/v1/admin/credits \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"account": "client-acme", "amount": 200, "note": "trial"}'
```

Production Keycloak realm roles (`viewer`, `operator`, `checker`, `admin`, `platform_admin`),
`repody-web` audience/group mappers, and `repody-admin` service-account configuration are baked
into [`deploy/keycloak/realm-repody.production.json`](keycloak/realm-repody.production.json)
(see [docs/CLUSTER.md](../docs/CLUSTER.md#keycloak-in-production)).

## IDP Worker (`AUDIT_*`)

Stateless Hatchet worker (`pool=idp`: zero database credentials, zero HTTP API).

| Variable                              | Default                               | Purpose                                                                                                          |
| ------------------------------------- | ------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `AUDIT_DEPLOYMENT_ENVIRONMENT`        | `development`                         | Environment tag for logs and error tracking                                                                      |
| `AUDIT_LOG_JSON`                      | `true`                                | JSON log lines (`false`: console)                                                                                |
| `AUDIT_S3_ENDPOINT_URL` / `_REGION`   | `http://localhost:8333` / `us-east-1` | S3-compatible storage for reading source artifacts and writing extraction reports                                |
| `AUDIT_S3_ACCESS_KEY` / `_SECRET_KEY` | dev keys                              | S3 credentials (secret)                                                                                          |
| `AUDIT_S3_BUCKET`                     | `audit-documents`                     | Primary artifact/report bucket                                                                                   |
| `AUDIT_S3_SOURCE_BUCKETS`             | empty                                 | Comma-separated extra buckets IDP may read (e.g. `fraud-artifacts`)                                              |
| `AUDIT_INFERENCE_BASE_URL`            | `http://127.0.0.1:8081/v1`            | OpenAI-compatible vLLM / llama-server endpoint serving NuExtract3                                                |
| `AUDIT_INFERENCE_API_KEY`             | `local`                               | Bearer token / Modal Proxy Token for the inference endpoint (secret)                                             |
| `AUDIT_INFERENCE_MODEL`               | `nuextract3-q8_0`                     | Served model id (`numind/NuExtract3` on Modal)                                                                   |
| `AUDIT_INFERENCE_TIMEOUT_SECONDS`     | `180`                                 | Per model call timeout (`600` on VPS); must fit within `AUDIT_RUN_TIMEOUT_MINUTES`                               |
| `AUDIT_INFERENCE_CONCURRENCY`         | `2`                                   | Model calls in flight per worker process (`4` on VPS, matching Modal `MAX_INPUTS`)                               |
| `AUDIT_SECOND_READ`                   | `images`                              | Re-read at half resolution to catch misreads: `images` (photos/scans, default), `all` (every document), or `off` |
| `AUDIT_INFERENCE_CONTEXT_TOKENS`      | unset                                 | Model context length (`131072` on Modal) for upfront token budget checks                                         |
| `AUDIT_MAX_PAGES_PER_DOCUMENT`        | `99`                                  | Max pages sent per document (match vLLM `--limit-mm-per-prompt`)                                                 |
| `AUDIT_MAX_OUTPUT_TOKENS`             | `16384`                               | Max model completion tokens                                                                                      |
| `AUDIT_WORKER_CONCURRENCY`            | `4`                                   | Hatchet worker slots per IDP process                                                                             |
| `AUDIT_RUN_TIMEOUT_MINUTES`           | `5`                                   | Hatchet execution timeout (`12` on VPS)                                                                          |
| `AUDIT_RUNS_PER_MINUTE_PER_CLIENT`    | `0`                                   | Optional per-client Hatchet rate limit (`0` = disabled)                                                          |
| `AUDIT_RUNS_IN_PROGRESS_PER_CLIENT`   | `2`                                   | Per-client concurrent extraction slots (Hatchet round-robin)                                                     |

## Fraud Shield Worker (`FRAUD_*`)

Stateless Hatchet worker (`pool=fraud`: zero database credentials, zero HTTP API).

| Variable                                        | Default                | Purpose                                                                                  |
| ----------------------------------------------- | ---------------------- | ---------------------------------------------------------------------------------------- |
| `FRAUD_DEPLOYMENT_ENVIRONMENT` / `_LOG_JSON`    | `development` / `true` | Environment tag and JSON logging                                                         |
| `FRAUD_S3_ENDPOINT_URL` / `_REGION` / `_BUCKET` | `fraud-artifacts`      | Bucket where Fraud writes WebP page previews and forensic reports                        |
| `FRAUD_S3_SOURCE_BUCKETS`                       | empty                  | Additional buckets Fraud may read source documents from (`audit-documents`)              |
| `FRAUD_S3_ACCESS_KEY` / `_SECRET_KEY`           | dev keys               | S3 credentials (secret)                                                                  |
| `FRAUD_WORKER_CONCURRENCY`                      | `4`                    | Concurrent Hatchet slots (`2` on VPS/K8s to stay inside 2 GiB memory limits)             |
| `FRAUD_MAX_UPLOAD_BYTES` / `FRAUD_MAX_PAGES`    | 25 MiB / `10`          | Max source file bytes and max PDF pages previewed/compared                               |
| `FRAUD_MAX_RUNS_PER_ACCOUNT`                    | `2`                    | Per-account concurrent Fraud worker slots                                                |
| `FRAUD_TRUST_STORE_PEM_PATH`                    | unset                  | Optional PEM/DER trust store for local pyHanko PDF signature CA validation               |
| `FRAUD_SANDBOX_MEMORY_MB`                       | `4096`                 | Virtual address-space (`RLIMIT_AS`) ceiling per Linux forkserver child                   |
| `FRAUD_SANDBOX_RSS_MB`                          | `768`                  | Active `/proc/{pid}/statm` resident RSS kill ceiling per child (`640` on 2 GiB K8s pods) |
| `FRAUD_SANDBOX_IPC_MAX_MB`                      | `32`                   | Maximum serialized IPC payload returned from a sandbox child                             |
| `FRAUD_SANDBOX_CPU_SECONDS`                     | `60`                   | CPU-time limit per child (wall-clock kill at `2 * CPU + 5s`)                             |

## Web app (Next.js 16)

| Variable                                                                     | Purpose                                                                                            |
| ---------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `BETTER_AUTH_URL`                                                            | Public app URL for OIDC callbacks (derived from `ingress.host` in Helm when unset)                 |
| `BETTER_AUTH_SECRET`                                                         | Encrypts stateless JWE session cookies (secret, ≥ 32 chars)                                        |
| `AUTH_KEYCLOAK_ID` / `AUTH_KEYCLOAK_SECRET`                                  | Keycloak confidential client (`repody-web`) (secret)                                               |
| `AUTH_KEYCLOAK_ISSUER`                                                       | Public Keycloak realm URL as reached by browsers                                                   |
| `AUTH_KEYCLOAK_INTERNAL_ISSUER`                                              | Internal Keycloak realm URL as reached by the web container (`http://keycloak:8080/realms/repody`) |
| `AUDIT_OIDC_ENABLED`                                                         | `false` disables sign-in for local dev only                                                        |
| `INTERNAL_CORE_API_URL` (or `CORE_API_URL`)                                  | Core Spine base URL for `/api/core/v1/*` BFF (`http://core-api:8000` in Compose)                   |
| `REPODY_ENABLED_MODULES`                                                     | Comma-separated installed product modules (`idp`, `fraud`, or `idp,fraud`)                         |
| `BUGSINK_DSN` / `BUGSINK_ENVIRONMENT`                                        | Server-side Bugsink DSN (secret) and runtime environment tag (forwarded to browser client)         |
| `NEXT_PUBLIC_BUGSINK_DSN`                                                    | Optional browser Bugsink DSN (build argument in `Dockerfile.web`)                                  |
| `REPODY_BRAND_NAME`, `_LOGO_URL`, `_ACCENT`, `_BASE`, `_CONTRAST`, `_RADIUS` | White-label brand name, logo and OKLCH theme (`lib/theme/brand.ts`)                                |
| `REPODY_CONTACT_URL` / `REPODY_CONTACT_WHATSAPP`                             | Where a client requests additional credits (`https://repody.com/fr/contact/` by default)           |

## Hatchet & Observability

| Variable                                                 | Default        | Purpose                                                                         |
| -------------------------------------------------------- | -------------- | ------------------------------------------------------------------------------- |
| `HATCHET_CLIENT_TOKEN` / `HATCHET_CLIENT_TOKEN_FILE`     | —              | Hatchet API token (or file path written by `hatchet-token` in Compose) (secret) |
| `HATCHET_CLIENT_HOST_PORT` / `HATCHET_CLIENT_SERVER_URL` | from the token | Hatchet gRPC address and API URL on private networks                            |
| `HATCHET_CLIENT_TLS_STRATEGY`                            | `tls`          | `none` for private-network Hatchet Lite without TLS                             |
| `OTEL_SDK_DISABLED`                                      | `true`         | Set `false` + `OTEL_EXPORTER_OTLP_ENDPOINT` to export OTLP traces               |
| `SENTRY_DSN` / `SENTRY_RELEASE`                          | unset          | Error reporting to Bugsink/Sentry (mapped from `BUGSINK_DSN` in Compose/Helm)   |
