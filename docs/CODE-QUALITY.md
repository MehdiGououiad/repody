# Code Quality Review

This is the review-facing map for keeping Repody simple, testable, and free of
dead code and needless indirection. It complements [CONTEXT.md](../CONTEXT.md), which is the
domain and architecture glossary, and [DEVELOPMENT.md](./DEVELOPMENT.md), which is the
backend source inventory.

## Review Goals

- Keep business rules behind small, named modules with clear interfaces.
- Keep framework, database, queue, and HTTP details at the outer adapters.
- Keep docs in sync with commands and deployed shape.
- Prefer deletion of shallow modules over adding new pass-through layers.
- Verify changes with the narrowest useful automated checks before merging.

## House Style And Who Enforces It

One tool owns each concern, so a given problem is reported exactly once and no
rule is a matter of opinion in review.

| Concern    | TypeScript / JavaScript                                           | Python                             |
| ---------- | ----------------------------------------------------------------- | ---------------------------------- |
| Formatting | oxfmt (`.oxfmtrc.json`)                                           | ruff format (`[tool.ruff.format]`) |
| Linting    | oxlint (`.oxlintrc.json`), Next.js and React Hooks rules included | ruff (`[tool.ruff.lint]`)          |
| Types      | TypeScript 7, `tsc --noEmit` (`bun check`)                        | pyright                            |
| Unit tests | `bun test` (`lib/`, `i18n/`)                                      | pytest                             |
| Dead code  | knip                                                              | ruff `F401`/`ARG`, plus review     |

Shared conventions: 100-column lines, LF endings, two-space indentation in
TS/JS and four in Python, double quotes, sorted imports, absolute imports only
(`ban-relative-imports = "all"` on the backend, `@/` aliases on the frontend).
`.editorconfig` and `.gitattributes` keep editors and Git in agreement.

One linter covers every rule: `.oxlintrc.json` names each rule set on purpose and
why, and a rule that flags code the earlier gate accepted is a warning until it
is made an error on purpose.

### Style Rules Worth Knowing

- **Functions and records over classes.** Classes are for data
  (frozen dataclasses, Pydantic models, SQLAlchemy models) or for interfaces a
  third-party framework demands (Starlette middleware, SDK adapters). Behaviour
  lives in module-level functions that take their state explicitly. A
  swappable dependency is a `typing.Protocol` with one real implementation
  and a test fake. IDP's storage protocol in `backend/src/repody/infra/storage.py`
  uses the same `repody_common.storage.S3ObjectStore` implementation as Core and Fraud.
- **No pass-through re-exports.** Import from the module that defines a symbol.
  A barrel is acceptable only for a types-only module that is erased at compile
  time, such as `lib/types.ts`.
- **Raise `AppError` for application failures.** Use cases raise
  `AppError(status, message, retry_after=...)` (`backend/src/repody/app/errors.py`, plain Python
  so the use cases stay framework-free); one handler in `backend/src/repody/main.py` answers
  it with the status, `detail` and `Retry-After`. Inside `except`, raise `... from exc`.
- **Shared helpers have one home.** Display formatting (durations, bytes) lives in
  `lib/utils.ts`, numbers and percentages go through next-intl's formatter; dates render through
  `components/shared/date-time.tsx` and `components/shared/relative-time.tsx`; clipboard copy lives
  in `lib/hooks/use-copy-to-clipboard.ts`; Core client/server fetchers live in
  `lib/api/core-fetch.ts` and `lib/api/core-server.ts`; shared Python DB/S3/OIDC/contract helpers
  live in `packages/repody-common`.
- **One source per contract.** Status values are Python `Literal`s; the database CHECKs, the
  OpenAPI schemas and the generated TypeScript types all come from them (`bun run codegen:api` for
  IDP, `bun run codegen:core` for Core Spine). The rule operators each field type takes come from
  the API's catalog, generated into `lib/api/catalog.json`, not a hand-written frontend copy.
- **Layer enforcement across all three services.** `bun run architecture:check` runs import-linter
  on `backend`, `services/core`, and `services/fraud` (including enforcing that `repody_fraud` stays
  FastAPI-free per [ADR 014](./adr/014-core-orchestrates-agents.md)), while `.oxlintrc.json`
  enforces frontend module isolation across `modules/core`, `modules/fraud`, and `modules/pipelines`.

## Backend Layers

Dependencies point inward. `bun run architecture:check` fails the build when they do not.

| Package                                          | May import                                               | Must not import                                           |
| ------------------------------------------------ | -------------------------------------------------------- | --------------------------------------------------------- |
| `main.py`, `worker.py`                           | everything below                                         | -                                                         |
| `api/` (routes, caller deps)                     | `app` and everything below                               | `main`, `worker`                                          |
| `app/` (use cases)                               | `extraction`, `rules`, `infra`, `schemas`, `settings`    | `fastapi`, `starlette`, `api`                             |
| `extraction/`, `rules/` (domain)                 | `infra`, `schemas`, `settings` (`rules`: `schemas` only) | `app`, `api`; `rules` also no database, Hatchet, settings |
| `infra/` (Postgres, S3, Hatchet, Keycloak, logs) | `schemas`, `settings`                                    | everything above                                          |
| `schemas/` (Pydantic models)                     | `settings`                                               | everything above                                          |
| `settings.py`                                    | nothing of Repody                                        | everything above                                          |

- **Suppressions must explain themselves.** Every `oxlint-disable-next-line`,
  `# noqa` and `# pyright:` comment states why the rule does not apply.

## Architecture Checklist

| Area         | Expected shape                                                                           | Review signal                                                                   |
| ------------ | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| Run state    | Conditional UPDATEs, all in `app/lifecycle.py` (`move_runs`, `fail_run`)                 | A transition that does not match the current status changes nothing             |
| Rules        | Typed `Condition` models evaluated directly (`rules/evaluate.py`)                        | No generated expression text, no `dict` rules                                   |
| HTTP layer   | `api/` validates auth, request/response shape, and delegates                             | Routers should not contain business rules                                       |
| Worker layer | `infra/queue.py` / `worker.py` deliver; `app/execute.py` processes                       | Worker claims the run, processes it, records terminal failure                   |
| Deployment   | `deploy/helm/` and `compose.yaml` express runtime modules                                | Docs and env examples name the same variables as settings                       |
| Frontend     | `app/` pages stay thin; reusable UI lives in `components/`; API calls live in `lib/api/` | UI code does not duplicate backend contracts by hand when generated types exist |

## Current Strong Modules

- `app/execute.py`: the whole run, from claim to report, in one module.
- `rules/`: models, values, tables and evaluation in four small modules.
- `schemas/workflow.py`: one Pydantic definition for the API, the database and each run.
- `docs/COMMANDS.md`: single command reference for development, release, and client checks.

## Smells To Reject In Review

- Business rules directly inside FastAPI routers, React pages, Hatchet task bodies, SQLAlchemy models, or Helm templates.
- New modules whose interface is almost the same size as the implementation.
- One-adapter seams unless a second adapter is planned and documented.
- Environment variables documented in only one place but consumed elsewhere with a different default.
- Test-only exports or fake abstractions that make production code harder to read.
- Workspace log files for platform logs. Use `kubectl`, Grafana, or terminal output.

## Verification Commands

Before an external review, run the full gate:

```powershell
bun run review:check
```

That runs `bun run verify` for lint, formatting, types, and dead code, then runs the
backend and service test suites and the deployment checks. The CI platform job also runs
`bun run test:compose:modular` against built images. See the [local guide](./LOCAL.md#modular-compose-profiles-core--idp--fraud-shield).

Reformat everything in place with `bun run format`; apply the safe lint fixes with
`bun run lint:fix` and `bun run lint:py:fix`.

During day-to-day work, run the smallest command that covers the change:

| Change type                           | Command                                                                            |
| ------------------------------------- | ---------------------------------------------------------------------------------- |
| Anything, before pushing              | `bun run verify`                                                                   |
| Backend logic                         | `bun run test:api`                                                                 |
| Run lifecycle or queue behavior       | `bun run test:unit` then `bun run test:integration`                                |
| Architecture dependency rules         | `bun run architecture:check` (import-linter contracts in `backend/pyproject.toml`) |
| Frontend code                         | `bun lint`, `bun check` and `bun test`                                             |
| Unused files, exports or dependencies | `bun run deadcode`                                                                 |
| API contract changes                  | `bun run codegen:api` then `bun check`                                             |
| Helm, Compose or images               | `bun run deploy:check`                                                             |

## Documentation Rules

- `README.md`: product overview and the laptop path.
- `docs/README.md`: “I want to…” hub.
- `docs/LOCAL.md` / `docs/CLUSTER.md`: laptop vs cluster how-tos.
- `docs/COMMANDS.md`: canonical command list (must match `package.json`).
- `CONTEXT.md`: architecture vocabulary and domain glossary.
- `docs/adr/`: accepted decisions that future reviews should not relitigate.

When code changes behavior, update the smallest doc that owns that behavior and add
cross-links rather than duplicating full instructions in multiple files.
