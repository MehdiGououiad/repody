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
  and a test fake — see `CaseArtifactStorage` in `services/core/src/repody_core/app/ports.py`.
- **No pass-through re-exports.** Import from the module that defines a symbol.
  A barrel is acceptable only for a types-only module that is erased at compile
  time, such as `lib/types.ts`.
- **Raise typed `CoreError` subclasses for application failures.** Use cases raise
  `CoreError` subclasses (`services/core/src/repody_core/domain/errors.py`, plain Python
  so the use cases stay framework-free); one handler in `services/core/src/repody_core/main.py`
  answers RFC 9457 `application/problem+json`. Inside `except`, raise `... from exc`.
- **Shared helpers have one home.** Display formatting (durations, bytes) lives in
  `lib/utils.ts`, numbers and percentages go through next-intl's formatter; dates render through
  `components/shared/date-time.tsx` and `components/shared/relative-time.tsx`; clipboard copy lives
  in `lib/hooks/use-copy-to-clipboard.ts`; Core client/server fetchers live in
  `lib/api/core-client.ts` and `lib/api/core-server.ts`; shared Python DB/S3/OIDC/contract helpers
  live in `packages/repody-common`.
- **One source per contract.** Status values are Python `Literal`s; the database CHECKs, the
  OpenAPI schema, the generated types and the web client (Orval, ADR 016) all come from Core (`bun run codegen:core`).
  The rule operators each field type takes come from the API's catalog, generated into
  `lib/api/catalog.json`, not a hand-written frontend copy.
- **Layer enforcement across all Python services and packages.** `bun run architecture:check` runs
  `import-linter` on `packages/repody-rules`, `services/core`, `services/fraud`, and `services/idp`
  (enforcing Clean Architecture in Core and stateless worker isolation per
  [ADR 002](./adr/002-core-owns-api-and-data.md) and [principles A1–A2](./ARCHITECTURE-PRINCIPLES.md)),
  while `.oxlintrc.json` enforces frontend module isolation across `modules/core`, `modules/fraud`,
  and `modules/pipelines`.

## Service Layers & Architecture Checklist

Dependencies point inward across all 4 Python packages/services (`services/core`, `services/idp`,
`services/fraud`, `packages/repody-rules`), enforced by `bun run architecture:check`
(`import-linter`). See the canonical layer map in
[CONTEXT.md](../CONTEXT.md#clean-architecture--layer-contracts-import-linter).

- **Suppressions must explain themselves.** Every `oxlint-disable-next-line`,
  `# noqa` and `# pyright:` comment states why the rule does not apply.

| Area       | Expected shape                                                                               | Review signal                                                                        |
| ---------- | -------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| Pipelines  | Durable Hatchet orchestration in `services/core/src/repody_core/worker.py` & `app/pipelines` | Zero direct DB/S3/rules I/O in durable workflow body; conditional status moves       |
| Rules      | Typed `Condition` models evaluated directly (`packages/repody-rules/src/repody_rules/`)      | Pure Python + Pydantic; zero DB, S3, HTTP, or Hatchet imports                        |
| HTTP layer | `services/core/src/repody_core/api/` validates auth, schemas, and delegates to `app/`        | Routers never import `infra/` or `sqlalchemy`                                        |
| Workers    | `services/idp/` and `services/fraud/` are stateless Hatchet pools (`pool=idp`, `pool=fraud`) | Zero database credentials, zero HTTP APIs, bounded memory/sandbox limits             |
| Deployment | `deploy/helm/` and `deploy/vps/compose.yaml` express runtime modules                         | Docs and env examples match `settings.py` defaults (`deploy/ENV.md`)                 |
| Frontend   | `app/` pages stay thin; feature workspaces live in `modules/`; UI wrappers in `components/`  | UI code calls Core through the generated client (`lib/api/generated/core/`, ADR 016) |

## Smells To Reject In Review

- Business rules directly inside FastAPI routers, React pages, Hatchet task bodies, SQLAlchemy models, or Helm templates.
- New modules whose interface is almost the same size as the implementation.
- One-adapter seams unless a second adapter is planned and documented.
- Environment variables documented in only one place but consumed elsewhere with a different default.
- Test-only exports or fake abstractions that make production code harder to read.
- Workspace log files for platform logs. Use `kubectl`, Grafana, or terminal output.

## Verification

Run the smallest command that covers the change, and the full gate (`bun run review:check`) before an external review: [COMMANDS.md](./COMMANDS.md#before-you-push). CI runs the same commands, so a green local `verify` predicts a green pipeline.

## Documentation

Which page owns what, and how to write it: [docs/README.md](./README.md#writing-docs).
