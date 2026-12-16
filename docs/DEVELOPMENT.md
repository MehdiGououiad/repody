# Development

How the code is laid out, how to test it, and where scripts live. Start the stack first:
[LOCAL.md](./LOCAL.md) (`bun run platform dev` for reloading). Commands:
[COMMANDS.md](./COMMANDS.md). Review rules: [CODE-QUALITY.md](./CODE-QUALITY.md).

## Layout

| Path                      | What it is                                                                                                  |
| ------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `app/`                    | Next.js routes (thin pages)                                                                                 |
| `components/`             | The web app's UI, by area (`admin/`, `auth/`, `credits/`, `workflow/`, …); `ui/` wraps ui-sdk parts         |
| `modules/`                | Feature workspaces (`core/`, `fraud/`, `pipelines/`)                                                        |
| `lib/`                    | Typed API clients (`lib/api/`, generated from the OpenAPI document), hooks, helpers                         |
| `messages/`, `i18n/`      | English and French text (next-intl)                                                                         |
| `services/core/`          | Core Spine FastAPI API, Hatchet worker, domain, use cases, composed repos, Alembic migrations               |
| `services/idp/`           | Stateless IDP extraction Hatchet worker (`pool=idp`, zero DB/HTTP API)                                      |
| `services/fraud/`         | Stateless Fraud Shield forensics Hatchet worker (`pool=fraud`, zero DB/HTTP API)                            |
| `packages/repody-common/` | Shared contracts, OIDC/Keycloak admin, Ed25519 licensing, DB/S3, unified observability                      |
| `packages/repody-rules/`  | Pure typed rule engine and operator catalog                                                                 |
| `deploy/`                 | The VPS stack, the Modal model app, Keycloak, Helm, observability ([deploy/README.md](../deploy/README.md)) |
| `e2e/`                    | Playwright tests and their sample documents                                                                 |
| `site/`                   | The marketing site, a separate Next.js project                                                              |
| `benchmarks/ocr/`         | The extraction accuracy benchmark (run by hand)                                                             |

The services' layers and what each module owns:
[CONTEXT.md](../CONTEXT.md#clean-architecture--layer-contracts-import-linter).
Import rules between them are checked by import-linter (`bun run architecture:check`).

The hot path: Core Spine (`services/core/src/repody_core/worker.py` `pipeline-execute`) →
Fraud Shield (`services/fraud/`, `fraud.inspect_file.v1`) →
IDP Worker (`services/idp/`, `idp.extract_document`) →
Rules evaluation (`packages/repody-rules/`, `evaluate_rules`) and credit settlement
([ADR 005](./adr/005-workflows-and-typed-rules.md), [ADR 014](./adr/014-credits-per-page.md)).

## The API contract

The backend's Pydantic models are the source of the API. After changing a route or a schema:

```bash
bun run codegen:core
```

It writes `lib/api/core-openapi.json`, `lib/api/catalog.json` and the generated client in `lib/api/generated/core/` (ADR 016).
CI fails when any of the three differs from the code (OpenAPI drift).

A schema change needs a new Alembic revision (`services/core/alembic/versions/`); never edit one
that has shipped.

## Tests

| Where                           | What                                                                                 |
| ------------------------------- | ------------------------------------------------------------------------------------ |
| `packages/repody-common/tests/` | Contracts, OIDC/Keycloak admin, licensing, observability, Turnstile                  |
| `packages/repody-rules/tests/`  | Pure typed rule evaluation, tables, normalization, catalog                           |
| `services/core/tests/`          | Core API, RLS, lock hierarchy, durable pipelines on real Postgres 19 & Hatchet embed |
| `services/fraud/tests/`         | Fraud Shield forensics, RSS sandbox, single-open parsing                             |
| `services/idp/tests/`           | IDP worker extraction pipeline, budgets, NonRetryableError mapping                   |
| `benchmarks/fraud/`             | 11-specimen file-forensic recall benchmark                                           |
| `lib/**/*.test.ts`              | Frontend helpers (`bun test`)                                                        |
| `e2e/tests/`                    | Playwright, in the browser, against the Core-only stack                              |

The Core Spine integration tests create, migrate, and remove a unique database per session
(`repody_core_test_*`). Set `REPODY_TEST_POSTGRES_URL` to use a dedicated test Postgres with a role
that can create databases. (IDP and Fraud workers are stateless and require no database.)

Playwright against a Compose stack: set `E2E_API_URL`, `E2E_WEB_URL=http://localhost:3000` and
`E2E_AUTH_URL`, then `bun run test:platform`. The tests sign in as `E2E_KEYCLOAK_USER` /
`E2E_KEYCLOAK_PASSWORD` in the browser, and call the API as the `repody-e2e` service account
(`E2E_KEYCLOAK_CLIENT_ID` / `E2E_KEYCLOAK_CLIENT_SECRET`, with the admin role). Specs that publish sign in as
`E2E_KEYCLOAK_MANAGER`, an administrator of the company.

## Scripts

| Where                    | What                                                                                             |
| ------------------------ | ------------------------------------------------------------------------------------------------ |
| `scripts/`               | Node helpers that `package.json` calls                                                           |
| `deploy/scripts/`        | The local platform CLI, llama-server, deploy checks                                              |
| `deploy/vps/`            | The VPS's own tools (deploy, backups, smoke test)                                                |
| `services/core/scripts/` | OpenAPI + catalog exporter (`uv run --directory services/core python scripts/export_openapi.py`) |

## Versions

Runtimes: Python 3.14, Node 26, Bun 1.4.4. Image pins: [`deploy/compose.modules.yaml`](../deploy/compose.modules.yaml)
(local), [`deploy/vps/compose.yaml`](../deploy/vps/compose.yaml) (the hosted demo) and the Helm
`values.yaml`. Third-party images are pinned by version and digest, Repody's own by an
immutable tag (a commit or a release); nothing uses `latest`.
