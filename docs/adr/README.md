# Architecture decision records

One decision per record, in [MADR 4.0](https://adr.github.io/madr/) ([001](./001-record-decisions.md)).
The rules every change keeps, with their checks, are in
[ARCHITECTURE-PRINCIPLES.md](../ARCHITECTURE-PRINCIPLES.md).

| ADR                                                | Decision                                                                  | Status   |
| -------------------------------------------------- | ------------------------------------------------------------------------- | -------- |
| [001](./001-record-decisions.md)                   | Decisions are short MADR records; principles live on one page with checks | accepted |
| [002](./002-core-owns-api-and-data.md)             | Core is the only API and data owner; agents are stateless Hatchet workers | accepted |
| [003](./003-hatchet-runs-background-work.md)       | Hatchet runs all background work                                          | accepted |
| [004](./004-versioned-agent-contracts.md)          | Agent tasks have versioned contracts; files travel as references          | accepted |
| [005](./005-workflows-and-typed-rules.md)          | A workflow is a versioned definition; rules are typed conditions          | accepted |
| [006](./006-explicit-lifecycles.md)                | Every status is an explicit state machine, enforced by the database       | accepted |
| [007](./007-row-level-security.md)                 | Tenants are isolated by Postgres row-level security                       | accepted |
| [008](./008-keycloak-and-stateless-web-session.md) | Keycloak is the identity provider; web sessions live in cookies only      | accepted |
| [009](./009-audit-chain-and-four-eyes.md)          | A tamper-evident audit chain; sensitive decisions need four eyes          | accepted |
| [010](./010-external-extraction-model.md)          | The extraction model runs outside the platform (OpenAI-compatible API)    | accepted |
| [011](./011-vps-demo-and-helm-for-clients.md)      | The hosted demo runs on one VPS with Compose; clients install with Helm   | accepted |
| [012](./012-logs-and-errors.md)                    | Logs go to Loki, errors to Bugsink; tracing waits for a collector         | accepted |
| [013](./013-licences-and-module-entitlements.md)   | Dependencies are permissive or LGPL; modules need an offline licence      | accepted |
| [014](./014-credits-per-page.md)                   | Extraction is paid in credits, one per page, held then settled            | accepted |
| [015](./015-personal-data-retention.md)            | How long uploaded documents and their results are kept                    | proposed |

Start with [CONTEXT.md](../../CONTEXT.md) and the [documentation map](../README.md).
