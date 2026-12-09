# Repody — Architecture Context

Single-page map for tech leads, auditors, and contributors. How-tos: [docs/README.md](./docs/README.md).
Decisions: [docs/adr/](./docs/adr/README.md). Engineering principles, with their checks:
[ARCHITECTURE-PRINCIPLES.md](./docs/ARCHITECTURE-PRINCIPLES.md) (A1–A17).

## Workspace Map (One Control Plane, Two Stateless Workers, Two Shared Packages)

| Component           | Path / Image                       | Runtime Shape                                         | Owns                                                                                                                                                                                                 |
| ------------------- | ---------------------------------- | ----------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Core Spine**      | `services/core/` (`repody-core`)   | FastAPI HTTP API + Hatchet worker (`pool=core`)       | Single HTTP API, Postgres 19 owner (`repody_core`), cases, artifacts, workflows, pipelines, rules, Four-Eyes approvals, credits, tenants, access requests, tamper-evident audit chains & checkpoints |
| **IDP Worker**      | `services/idp/` (`repody-idp`)     | Stateless Hatchet worker (`pool=idp`, zero HTTP/DB)   | `idp.extract_document`: renders PDFs/images under bounded page/token budgets, calls NuExtract3 VLM, writes JSON extraction reports to S3                                                             |
| **Fraud Shield**    | `services/fraud/` (`repody-fraud`) | Stateless Hatchet worker (`pool=fraud`, zero HTTP/DB) | `fraud.inspect_file.v1`: sandboxed subprocess PDF/image tampering forensics (`pikepdf` + `pyhanko` + `pypdfium2` + `Pillow`), WebP previews & reports to S3                                          |
| **`repody-common`** | `packages/repody-common/`          | Shared Python library                                 | Cross-service Hatchet contracts, OIDC/Keycloak admin client, Ed25519 offline entitlements, asyncpg DB & S3 adapters, Turnstile, unified `observability` (JSON structlog + Sentry/Bugsink + OTel)     |
| **`repody-rules`**  | `packages/repody-rules/`           | Pure Python library (zero DB/HTTP/S3/Hatchet)         | Typed rule models, deterministic evaluation engine (`evaluate_rules`), and field/operator `catalog()`                                                                                                |
| **Web Shell**       | Repo root (`repody-web`)           | Stateless Next.js 16 App Router + Better Auth         | Thin auth-first `proxy.ts`, streaming BFF `/api/core/[...path]`, typed `$core` OpenAPI client, isolated `modules/{core,fraud,pipelines}` workspaces                                                  |

## Domain Glossary

| Term                   | Meaning                                                                                                                                                                                         |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Case**               | Tenant-scoped container holding uploaded source documents (`artifacts`), pipeline executions, field overrides, and approvals                                                                    |
| **Workflow**           | Versioned document extraction + validation rule template authored in Core; runs execute immutable published snapshots (`workflow_versions`)                                                     |
| **Pipeline**           | Durable Hatchet workflow (`pipeline-execute`) chaining stages: `fraud_pre_check`, `idp_workflow` / `idp_documents`, `fraud_post_verify`, `fraud_scan`, and `four_eyes_gate`                     |
| **Four-Eyes Approval** | Maker-Checker governance checkpoint (`approval_tasks`) enforcing `checker_sub != maker_sub`, optional field overrides with live `repody-rules` re-evaluation, and durable Hatchet event wake-up |
| **Audit Chain**        | Append-only per-account SHA-256 hash chain (`audit_events`, protected by DB trigger `trg_audit_events_append_only`) anchored daily into `audit_checkpoints`                                     |
| **Account / Tenant**   | Client company mapped from Keycloak group `client-<name>` and enforced at both application and PostgreSQL 19 `FORCE ROW LEVEL SECURITY` layers                                                  |

## Request & Pipeline Lifecycle

```mermaid
sequenceDiagram
  participant UI as Next.js 16 Web Shell
  participant API as Core API (FastAPI /v1)
  participant S3 as S3 / SeaweedFS
  participant PG as Postgres 19 (RLS)
  participant HT as Hatchet v1
  participant CW as Core Worker (pool=core)
  participant FW as Fraud Worker (pool=fraud)
  participant IW as IDP Worker (pool=idp)
  participant VLM as NuExtract3 (Modal / llama.cpp)

  UI->>API: POST /api/core/v1/cases/with-files (Bearer JWT + X-Request-ID)
  API->>S3: Stream source files (outside DB transaction)
  API->>PG: Commit case + artifacts + audit event (app.tenant_id RLS)
  UI->>API: POST /api/core/v1/cases/{id}/pipelines
  API->>PG: Reserve credits + persist PipelineRun + outbox
  API->>HT: Trigger durable pipeline-execute
  HT->>CW: Run durable orchestrator (zero direct DB/S3/rules I/O in durable body)
  CW->>FW: Spawn fraud.inspect_file.v1 (isolated child RSS sandbox)
  FW->>S3: Read source + write WebP previews & forensic report
  CW->>IW: Spawn idp.extract_document (bounded page/token budget)
  IW->>S3: Read source
  IW->>VLM: OpenAI-compatible vision chat completion
  VLM-->>IW: Structured JSON fields
  IW->>S3: Write extraction report
  CW->>CW: Spawn core.finalize_idp_stage (read reports, run repody-rules, settle credits)
  CW->>PG: Persist StageResult + audit hash chain
  UI->>API: Poll GET /api/core/v1/pipelines/{id}
```

## Clean Architecture & Layer Contracts (`import-linter`)

Every Python service and package enforces unidirectional dependencies via `bun run architecture:check`:

- **Core Spine (`services/core/`):**
  `main | worker` -> `bootstrap` -> `api | infra` -> `app` -> `schemas` -> `domain`
  - `api/` never imports `infra/` or `sqlalchemy`; `app/`, `schemas/`, `domain/` stay framework- and infra-free; `domain/` is pure Python.
  - `SqlUnitOfWork` binds transaction-local RLS context (`app.tenant_id`, `app.is_platform_admin`) and uses composed repositories (`CaseRepo`, `WorkflowRepo`, `PipelineRepo`, `ApprovalRepo`, `CreditRepo`, `AuditRepo`, `AccessRepo`).
  - Canonical lock ordering (`Row locks -> credit_admission(account) -> audit_chain(account)`) prevents AB-BA deadlocks, and zero DB locks are ever held across S3 or Keycloak HTTP calls.
- **IDP Worker (`services/idp/`):**
  `worker` -> `app` -> `extraction` -> `infra` -> `settings` (forbidden: FastAPI, Starlette, SQLAlchemy, Alembic, PyJWT).
- **Fraud Worker (`services/fraud/`):**
  `worker` -> `app` -> `detectors` -> `infra` -> `schemas` -> `settings` (forbidden: FastAPI, Starlette, SQLAlchemy, Alembic).
- **Rules Engine (`packages/repody-rules/`):**
  Pure Python + Pydantic only (zero database, S3, HTTP, or Hatchet imports).

## Database, Auth & Security Boundaries

- **Single Postgres 19 cluster:** Hosts `repody_core`, `keycloak`, `hatchet`, and (optional) `bugsink`.
- **Least-privilege DB roles:** `repody_core_migrator` owns `repody_core` and runs Alembic migrations; `repody_core_app` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`) runs API and workers under `FORCE ROW LEVEL SECURITY` with `ALTER DEFAULT PRIVILEGES`.
- **100% Stateless Next.js 16 Web Auth:** Better Auth stores encrypted HTTP-only session cookies with zero Postgres DB in Next.js; `proxy.ts` performs synchronous auth-first checks with zero network I/O; `/api/core/[...path]/route.ts` and `/api/auth/refresh` refresh OIDC tokens safely across replicas using Keycloak 26's refresh-token reuse grace window (`revokeRefreshToken: true`, `refreshTokenMaxReuse`: 2 in production, 10 in the development realm).
- **Authorization:** Keycloak realm roles (`viewer`, `operator`, `checker`, `admin`, `platform_admin`) map to 11 fine-grained permissions in `repody_core.domain.identity`. When `REPODY_CORE_TENANCY=shared` (default), non-admin users must belong to exactly one `client-*` group or receive zero permissions (fail-closed).
- **Observability ([ADR 012](./docs/adr/012-logs-and-errors.md)):** All 4 Python services (`core-api`, `core-worker`, `idp-worker`, `fraud-worker`) share `repody_common.observability.setup_observability()`: JSON `structlog` to journald, shipped by Alloy to Loki (Grafana); errors to Bugsink with the Sentry SDK (`include_local_variables=False`); `X-Request-ID`; quiet `/v1/healthz`. The browser reports errors through the web app's `/api/errors` tunnel. OpenTelemetry (with `HatchetInstrumentor`) is wired but disabled (`OTEL_SDK_DISABLED`) until a collector is deployed.

## Deployment Lanes

| Lane                           | Path / Tool                                                                 | Guide                                          |
| ------------------------------ | --------------------------------------------------------------------------- | ---------------------------------------------- |
| Local laptop & contributor dev | `bun run platform` / `bun run platform dev` (`deploy/compose.modules.yaml`) | [docs/LOCAL.md](./docs/LOCAL.md)               |
| Hosted VPS (staging & prod)    | `deploy/vps/compose.yaml`, `deploy.yml` (rollback-safe), `release.yml`      | [deploy/vps/README.md](./deploy/vps/README.md) |
| Client Kubernetes / OpenShift  | Helm chart `deploy/helm/repody/`, CNPG, External Secrets                    | [docs/CLUSTER.md](./docs/CLUSTER.md)           |
| External NuExtract3 GPU        | Modal vLLM (`deploy/modal/`) or host `llama-server` (`deploy/llamacpp/`)    | [docs/EXTRACTION.md](./docs/EXTRACTION.md)     |

## Tests & Verification

| Layer                                                           | Command                  |
| --------------------------------------------------------------- | ------------------------ |
| Full static verification (both languages)                       | `bun run verify`         |
| Python packages, services & benchmarks                          | `bun run test:services`  |
| Deploy manifests (Helm, kubeconform, CNPG, Compose, bake, docs) | `bun run deploy:check`   |
| Frontend unit tests                                             | `bun test`               |
| Full platform Playwright E2E                                    | `bun run test:platform`  |
| Playwright smoke (sign-in, navigation)                          | `bun run test:e2e:smoke` |

Full command list: [docs/COMMANDS.md](./docs/COMMANDS.md). Engineering notes: [docs/DEVELOPMENT.md](./docs/DEVELOPMENT.md).
