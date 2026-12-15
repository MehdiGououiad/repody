# Environment variables

Canonical reference for Repody v2.0 runtime configuration. Each Python service reads its own prefix
through Pydantic Settings; anything unset uses the code default below.

- **Core Spine (`REPODY_CORE_*`):** [`services/core/src/repody_core/settings.py`](../services/core/src/repody_core/settings.py)
- **IDP Worker (`IDP_*`):** [`services/idp/src/repody_idp/settings.py`](../services/idp/src/repody_idp/settings.py)
- **Fraud Shield Worker (`FRAUD_*`):** [`services/fraud/src/repody_fraud/settings.py`](../services/fraud/src/repody_fraud/settings.py)
- **Web Shell:** Next.js runtime env (`.env.platform.local` locally via `bun run platform setup`; `deploy/vps/compose.yaml` on VPS; Helm `values.yaml` + `existingSecret` on Kubernetes — note Helm's `config:` ConfigMap maps shared `IDP_*` keys into `REPODY_CORE_*` / `FRAUD_*` automatically via `_helpers.tpl`).

## Core Spine (`REPODY_CORE_*`)

Core Spine is the sole HTTP API and PostgreSQL 19 owner (`repody_core`).

| Variable                                                  | Default                                     | Purpose                                                                                                                                |
| --------------------------------------------------------- | ------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `REPODY_CORE_DEPLOYMENT_ENVIRONMENT`                      | `development`                               | Any value outside `development`/`local`/`test` fails closed (requires OIDC; requires Turnstile if access requests are enabled)         |
| `REPODY_CORE_LOG_JSON`                                    | `false`                                     | Structured JSON logs on stdout (`false`: console)                                                                                      |
| `REPODY_CORE_DATABASE_URL`                                | local Postgres                              | `postgresql+asyncpg://…` (`repody_core_app` with `NOBYPASSRLS` at runtime; `repody_core_migrator` for `alembic upgrade head`) (secret) |
| `REPODY_CORE_DB_POOL_SIZE` / `_DB_MAX_OVERFLOW`           | `10` / `4`                                  | SQLAlchemy async connection pool per process                                                                                           |
| `REPODY_CORE_RUN_MIGRATIONS_ON_STARTUP`                   | `false`                                     | Run Alembic in container entrypoint (off in VPS/K8s where a dedicated migration job runs first)                                        |
| `REPODY_CORE_S3_ENDPOINT_URL` / `_REGION` / `_BUCKET`     | SeaweedFS / `us-east-1` / `audit-documents` | Object storage for uploaded case artifacts                                                                                             |
| `REPODY_CORE_S3_SOURCE_BUCKETS`                           | empty                                       | Comma-separated extra buckets Core may read/serve artifacts from (e.g. `fraud-artifacts`)                                              |
| `REPODY_CORE_S3_ACCESS_KEY` / `_SECRET_KEY`               | dev keys                                    | S3 credentials (secret)                                                                                                                |
| `REPODY_CORE_ENABLED_MODULES`                             | unset (what the license grants)             | Comma-separated enabled product modules (`idp`, `fraud`), intersected with the offline Ed25519 license                                 |
| `REPODY_CORE_LICENSE_TOKEN` / `_LICENSE_PUBLIC_KEY_PEM`   | unset                                       | Offline Ed25519 license JWT and public key PEM (secret)                                                                                |
| `REPODY_CORE_OIDC_ENABLED`                                | `false`                                     | Require Keycloak Bearer JWTs (fail-closed outside `development`/`local`/`test`)                                                        |
| `REPODY_CORE_OIDC_ISSUER` / `_AUDIENCE` / `_JWKS_URL`     | —                                           | Realm URL, expected `aud` (`repody-api`), and optional internal JWKS URL                                                               |
| `REPODY_CORE_TENANCY`                                     | `shared`                                    | `shared` (fail-closed per `client-*` Keycloak group + Postgres 19 `FORCE RLS`) or `single`                                             |
| `REPODY_CORE_KEYCLOAK_INTERNAL_ISSUER`                    | `REPODY_CORE_OIDC_ISSUER`                   | Internal Keycloak realm URL for Admin API calls (e.g. `http://keycloak:8080/realms/repody`)                                            |
| `REPODY_CORE_KEYCLOAK_ADMIN_CLIENT_ID` / `_CLIENT_SECRET` | `repody-admin` / unset                      | Service account for Admin tenant/user management (`kc-admin-api` scope required on Keycloak 26.8.2+) (secret)                          |
| `REPODY_CORE_HATCHET_ENABLED` / `_WORKER_CONCURRENCY`     | `false` / `8`                               | Enable durable pipeline dispatch (`true` in Compose/Helm) and `pool=core` worker slots                                                 |
| `REPODY_CORE_APPROVAL_SLA_HOURS`                          | `72`                                        | Four-Eyes review SLA target                                                                                                            |
| `REPODY_CORE_CREDITS_ENFORCED`                            | `false`                                     | Refuse pipelines with `402` when account balance is insufficient (`true` on VPS)                                                       |
| `REPODY_CORE_CREDIT_PAGE_LIMIT`                           | `20`                                        | Default max pages per IDP pipeline run (`30` on VPS via `CORE_CREDIT_PAGE_LIMIT`)                                                      |
| `REPODY_CORE_FRAUD_SCANS_PER_HOUR`                        | `120`                                       | Hourly Fraud Shield scan quota per account (enforced on both `/v1/fraud/scans` and `/v1/cases/{id}/pipelines`)                         |
| `REPODY_CORE_ACCESS_REQUESTS_ENABLED`                     | `false`                                     | Enable public `POST /v1/access-requests` onboarding form (`true` on hosted production)                                                 |
| `REPODY_CORE_ACCESS_REQUEST_ORIGIN`                       | `https://repody.com`                        | Allowed CORS origin for the public access-request form (e.g. `https://repody.com`)                                                     |
| `REPODY_CORE_ACCESS_REQUEST_TURNSTILE_SECRET` / `_ACTION` | unset / unset (action not checked)          | Cloudflare Turnstile secret key (required outside dev/test when access requests are enabled) (secret)                                  |
| `REPODY_CORE_ACCESS_REQUESTS_PER_HOUR`                    | `5`                                         | Per-network hourly rate limit (`429` beyond; stores only a SHA-256 hash of client IP)                                                  |
| `REPODY_CORE_ACCESS_REQUEST_RETENTION_DAYS`               | `90`                                        | Automatic purge age for declined access requests                                                                                       |
| `REPODY_CORE_ACCESS_REQUEST_TRUST_CF_IP`                  | `false`                                     | Trust `CF-Connecting-IP` behind Cloudflare Tunnel (`true` on VPS)                                                                      |

### Granting credits & Keycloak setup

A `platform_admin` grants credits in the Admin UI. The API behind it is Core's
`POST /v1/credits/grants`, with a `platform_admin` Bearer token, an `Idempotency-Key` header and
`{"account_id": "client-acme", "amount": 200, "note": "trial"}`. Core's API is not published
outside the stack, so a script calls it from inside the stack's network.

Production Keycloak realm roles (`viewer`, `operator`, `checker`, `admin`, `platform_admin`),
`repody-web` audience/group mappers, and `repody-admin` service-account configuration are baked
into [`deploy/keycloak/realm-repody.production.json`](keycloak/realm-repody.production.json)
(see [docs/CLUSTER.md](../docs/CLUSTER.md#keycloak-in-production)).

## IDP Worker (`IDP_*`)

Stateless Hatchet worker (`pool=idp`: zero database credentials, zero HTTP API).

| Variable                            | Default                               | Purpose                                                                                                                                                                             |
| ----------------------------------- | ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `IDP_DEPLOYMENT_ENVIRONMENT`        | `development`                         | Environment tag for logs and error tracking                                                                                                                                         |
| `IDP_LOG_JSON`                      | `false`                               | JSON log lines (`false`: console)                                                                                                                                                   |
| `IDP_S3_ENDPOINT_URL` / `_REGION`   | `http://localhost:8333` / `us-east-1` | S3-compatible storage for reading source artifacts and writing extraction reports                                                                                                   |
| `IDP_S3_ACCESS_KEY` / `_SECRET_KEY` | dev keys                              | S3 credentials (secret)                                                                                                                                                             |
| `IDP_S3_BUCKET`                     | `audit-documents`                     | Primary artifact/report bucket                                                                                                                                                      |
| `IDP_S3_SOURCE_BUCKETS`             | empty                                 | Comma-separated extra buckets IDP may read (e.g. `fraud-artifacts`)                                                                                                                 |
| `IDP_INFERENCE_BASE_URL`            | `http://localhost:8081/v1`            | OpenAI-compatible vLLM / llama-server endpoint serving NuExtract3                                                                                                                   |
| `IDP_INFERENCE_API_KEY`             | empty                                 | Bearer token / Modal Proxy Token for the inference endpoint (secret)                                                                                                                |
| `IDP_INFERENCE_MODEL`               | `nuextract3-q8_0`                     | Served model id (`numind/NuExtract3` on Modal)                                                                                                                                      |
| `IDP_INFERENCE_TIMEOUT_SECONDS`     | `600`                                 | Per model call timeout. With `IDP_CHECK_WAIT_SECONDS` it must fit in `IDP_RUN_TIMEOUT_MINUTES`, or the worker does not start. Four dense pages of a table took up to 255 s on an L4 |
| `IDP_INFERENCE_CONCURRENCY`         | `2`                                   | Model calls in flight per worker process (`4` on VPS, matching Modal `MAX_INPUTS`)                                                                                                  |
| `IDP_OCR_THREADS`                   | `2` (`3` on VPS)                      | CPU threads for PP-OCRv6, which reads one page at a time per worker process                                                                                                         |
| `IDP_OCR_MAX_PAGES`                 | `20`                                  | Pages of one document OCR may read for the check. Above it, scanned values are `not_checked`, and a PDF's own text is believed alone                                                |
| `IDP_CHECK_WAIT_SECONDS`            | `100`                                 | Time the check may still take after the model answered; with the call timeout, must fit the run timeout                                                                             |
| `IDP_INFERENCE_CONTEXT_TOKENS`      | `32768` local / `131072` VPS          | Model context length (`LLAMACPP_CONTEXT` locally, `131072` on Modal) for upfront token budget checks                                                                                |
| `IDP_MAX_PAGES_PER_DOCUMENT`        | `99`                                  | Max pages sent per document (match vLLM `--limit-mm-per-prompt`)                                                                                                                    |
| `IDP_MAX_OUTPUT_TOKENS`             | `16384`                               | Max model completion tokens                                                                                                                                                         |
| `IDP_PAGES_PER_CALL`                | `4`                                   | Pages of a document with tables sent in one model call; a longer one is read in parts                                                                                               |
| `IDP_WORKER_CONCURRENCY`            | `4`                                   | Hatchet worker slots per IDP process                                                                                                                                                |
| `IDP_RUN_TIMEOUT_MINUTES`           | `12`                                  | Hatchet execution timeout                                                                                                                                                           |
| `IDP_RUNS_PER_MINUTE_PER_CLIENT`    | `0`                                   | Optional per-client Hatchet rate limit (`0` = disabled)                                                                                                                             |
| `IDP_RUNS_IN_PROGRESS_PER_CLIENT`   | `2`                                   | Per-client concurrent extraction slots (Hatchet round-robin)                                                                                                                        |

### IDP render memory

Each model read accepts at most 24 MiB of image data URLs, including Base64 padding and
prefixes. The worker refuses an oversized document before contacting the model.
The page limit and model context check still apply.

The worker stores an RGB page as single-channel PNG only when all three channels
match at every pixel. This saves space on grayscale scans without changing the
decoded RGB values. A colored stamp or annotation keeps the page in RGB.

Budget up to 24 MiB of retained image URLs per active document, or 96 MiB across the
four default VPS slots. Also allow for the source documents,
the current decoded image, native buffers, HTTP serialization copies and the runtime.
The 1,536 MiB VPS container limit covers the entire process. Recheck peak memory
and latency under load before increasing the slot count.

One native thread renders documents per worker process. Cancellation stops a PDF
between pages. An in-progress native operation can finish before the next render
starts. Inference requests can still overlap.

## Fraud Shield Worker (`FRAUD_*`)

Stateless Hatchet worker (`pool=fraud`: zero database credentials, zero HTTP API).

| Variable                                        | Default                 | Purpose                                                                                  |
| ----------------------------------------------- | ----------------------- | ---------------------------------------------------------------------------------------- |
| `FRAUD_DEPLOYMENT_ENVIRONMENT` / `_LOG_JSON`    | `development` / `false` | Environment tag and JSON logging                                                         |
| `FRAUD_S3_ENDPOINT_URL` / `_REGION` / `_BUCKET` | `fraud-artifacts`       | Bucket where Fraud writes WebP page previews and forensic reports                        |
| `FRAUD_S3_SOURCE_BUCKETS`                       | empty                   | Additional buckets Fraud may read source documents from (`audit-documents`)              |
| `FRAUD_S3_ACCESS_KEY` / `_SECRET_KEY`           | dev keys                | S3 credentials (secret)                                                                  |
| `FRAUD_WORKER_CONCURRENCY`                      | `4`                     | Concurrent Hatchet slots (`2` on VPS/K8s to stay inside 2 GiB memory limits)             |
| `FRAUD_MAX_UPLOAD_BYTES` / `FRAUD_MAX_PAGES`    | 25 MiB / `10`           | Max source file bytes and max PDF pages previewed/compared                               |
| `FRAUD_MAX_RUNS_PER_ACCOUNT`                    | `4`                     | Per-account concurrent Fraud worker slots                                                |
| `FRAUD_TRUST_STORE_PEM_PATH`                    | unset                   | Optional PEM/DER trust store for local pyHanko PDF signature CA validation               |
| `FRAUD_SANDBOX_MEMORY_MB`                       | `4096`                  | Virtual address-space (`RLIMIT_AS`) ceiling per Linux forkserver child                   |
| `FRAUD_SANDBOX_RSS_MB`                          | `768`                   | Active `/proc/{pid}/statm` resident RSS kill ceiling per child (`640` on 2 GiB K8s pods) |
| `FRAUD_SANDBOX_IPC_MAX_MB`                      | `16`                    | Maximum serialized IPC payload returned from a sandbox child                             |
| `FRAUD_SANDBOX_CPU_SECONDS`                     | `60`                    | CPU-time limit per child (wall-clock kill at `2 * CPU + 5s`)                             |

## Web app (Next.js 16)

| Variable                                                                     | Purpose                                                                                                                  |
| ---------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `BETTER_AUTH_URL`                                                            | Public app URL for OIDC callbacks (derived from `ingress.host` in Helm when unset)                                       |
| `BETTER_AUTH_SECRET`                                                         | Encrypts stateless JWE session cookies (secret, ≥ 32 chars)                                                              |
| `AUTH_KEYCLOAK_ID` / `AUTH_KEYCLOAK_SECRET`                                  | Keycloak confidential client (`repody-web`) (secret)                                                                     |
| `AUTH_KEYCLOAK_ISSUER`                                                       | Public Keycloak realm URL as reached by browsers                                                                         |
| `AUTH_KEYCLOAK_INTERNAL_ISSUER`                                              | Internal Keycloak realm URL as reached by the web container (`http://keycloak:8080/realms/repody`)                       |
| `REPODY_OIDC_ENABLED`                                                        | `false` disables sign-in for local dev only                                                                              |
| `INTERNAL_CORE_API_URL` (or `CORE_API_URL`)                                  | Core Spine base URL for `/api/core/v1/*` BFF (`http://core-api:8000` in Compose)                                         |
| `REPODY_ENABLED_MODULES`                                                     | Comma-separated installed product modules (`idp`, `fraud`, or `idp,fraud`)                                               |
| `BUGSINK_DSN` / `BUGSINK_ENVIRONMENT`                                        | Bugsink DSN and environment tag, read at run time; the browser gets them in a `<meta>` and reports through `/api/errors` |
| `REPODY_BRAND_NAME`, `_LOGO_URL`, `_ACCENT`, `_BASE`, `_CONTRAST`, `_RADIUS` | White-label brand name, logo and OKLCH theme (`lib/theme/brand.ts`)                                                      |
| `REPODY_CONTACT_URL` / `REPODY_CONTACT_WHATSAPP`                             | Where a client requests additional credits (`https://repody.com/fr/contact/` by default)                                 |

## Hatchet & Observability

| Variable                                                 | Default        | Purpose                                                                         |
| -------------------------------------------------------- | -------------- | ------------------------------------------------------------------------------- |
| `HATCHET_CLIENT_TOKEN` / `HATCHET_CLIENT_TOKEN_FILE`     | —              | Hatchet API token (or file path written by `hatchet-token` in Compose) (secret) |
| `HATCHET_CLIENT_HOST_PORT` / `HATCHET_CLIENT_SERVER_URL` | from the token | Hatchet gRPC address and API URL on private networks                            |
| `HATCHET_CLIENT_TLS_STRATEGY`                            | `tls`          | `none` for private-network Hatchet Lite without TLS                             |
| `OTEL_SDK_DISABLED`                                      | `true`         | Set `false` + `OTEL_EXPORTER_OTLP_ENDPOINT` to export OTLP traces               |
| `SENTRY_DSN` / `SENTRY_RELEASE`                          | unset          | Error reporting to Bugsink/Sentry (mapped from `BUGSINK_DSN` in Compose/Helm)   |
