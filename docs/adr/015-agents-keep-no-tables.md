# ADR 015: Agents keep no tables; Core owns workflows, runs and credits

Completes [ADR 014](./014-core-orchestrates-agents.md), step 5 (IDP in the agent shape), and
narrows its one exception: Fraud no longer keeps template fingerprints. Decided 3 December 2026.

## Context

ADR 014 made Core the platform and the agents Hatchet workers. Fraud now follows it. IDP
(`backend/`) does not yet: it still has its own HTTP API, users, admin and Keycloak management,
credits, access requests, workflow definitions, run history and audit log, about 5,000 lines that
belong to Core. Two audits (December 2026) found the consequences:

- Core cannot tell IDP which uploaded file is which document: IDP fills a workflow's documents in
  upload order, so a statement uploaded before an invoice is read with the invoice schema.
- IDP's stage output says only `passed/warning/failed`; Core cannot show which rule failed.
- Credits, runs and workflows live in IDP, so Core cannot meter or audit a pipeline end to end.
- Fraud kept its own analyses tables beside Core's stored stage output: two copies of one result.

## Decision

**Agents keep no tables.** An agent receives everything it needs in its task input, writes files
to S3, and returns its result. Core stores every result, meters it and audits it.

| Concern                                                         | Owner                          |
| --------------------------------------------------------------- | ------------------------------ |
| Workflow definitions (documents, fields, rules), their versions | Core                           |
| Pipeline and stage results, run history, the review UI's data   | Core                           |
| Credits: balance, the one debit per IDP stage                   | Core                           |
| Users, roles, Keycloak administration, access requests          | Core                           |
| The audit chain (admin events included)                         | Core                           |
| Extraction (NuExtract on Modal, behind a model adapter)         | IDP, stateless                 |
| Rule evaluation and definition validation                       | `repody-rules`, a pure package |
| File forensics                                                  | Fraud, stateless, no database  |

**Amended 4 December 2026** after comparing with an independent design
(`ideal-architecture.md`), with the owner's approval:

- **Rules are a pure package** (`packages/repody-rules`), not an IDP task. Core imports and runs
  `repody-rules` directly for definition validation on save, case rule evaluation after extraction,
  and immediate re-checks on a maker's correction — with no queue round trip and no
  `idp.check_rules` Hatchet task.
- **One extraction child per document** (`idp.extract_document`): retries, timeouts, fairness and
  metering per document. It replaces `idp.extract_and_validate`.
- **One Fraud task per file** (`fraud.inspect_file`); it replaces the pre-check, post-verify and
  scan tasks, which already ran the same checks.
- **Planned extraction cache in S3**, keyed by the file, template and model revision.
  The worker stores a verified extraction report, and Hatchet replays completed child results.
- **Row-level security** in Core's database: every tenant table has a policy on
  `current_setting('app.tenant_id')`, set per transaction, under an application role without
  `BYPASSRLS`. A forgotten filter then returns nothing instead of another bank's rows.
- A breaking contract change gets a **new task name** (`idp.extract_document.v2`); both run until
  the old queue drains. A CI snapshot of the contracts' JSON Schema fails on any non-additive change,
  and task payloads stay under 256 KiB (files and large results travel as `ArtifactRef`).

### The contracts

All changes to `repody_common.contracts` are **additive for one release**: a new field is
optional, the old one stays until every installation runs the new workers. Queued tasks carry old
payloads, and Core and the agents restart at different moments.

- Core calls the extraction task once per source with the artifact reference and its assigned
  template. Reserved work uses `idp.extract_document.v2` with a required page budget.
  Other work uses `idp.extract_document.v1`. The worker stores the fields and extraction metadata
  as JSON and returns the report reference, page count and review flag. Core verifies the report
  before rule evaluation and stores the versioned rule report separately.
- The legacy `idp.extract_and_validate` task remains for callers still using IDP workflows.
  The browser creates new workflows in Core when Core serves IDP. It saves revisions,
  validates rules with Core, and tests drafts as cases before publishing. The case
  drawer launches a Core published version with explicit source assignments and uses
  the legacy catalog when the account has no published Core workflow. Core accepts
  new integration runs with a tenant-scoped Keycloak access token and the same
  published templates. Existing IDP workflow keys keep their legacy path until
  cutover. Core's `idp_workflow` stage works with the standalone extraction worker.
- Fresh installs using `deploy/compose.modules.yaml` start the extraction worker directly.
  Core owns workflow and run state, while the IDP worker uses Hatchet and object storage.
  The modular profile does not start the legacy API or provision its database. The legacy
  stage and API remain available in installations that still run the legacy backend.
- Core can provision and list tenant groups and read their membership through the same
  Keycloak Admin REST client used by the legacy IDP API. Keycloak is the identity store.
  Core records provisioning requests in its audit ledger.
- Core can invite, update, and remove tenant members and rotate temporary credentials.
  Member changes check exact tenant group membership and effective Keycloak roles. Core
  serializes concurrent changes to the same member and audits successful changes.
- Core owns public access intake in modular Compose. It validates the existing Turnstile
  challenge and stores request decisions and starting credit grants in its database.
- The browser Admin page calls Core for tenants, members, credits, access requests,
  and recent administrative events. Its navigation permission comes from Core.
- Fraud's outputs are unchanged. Core keeps them; Fraud's `fraud_analyses`, `fraud_findings`,
  `document_fingerprints` and `fraud_policies` tables go. Fraud's database is left in place for
  the owner to drop.

### Duplicate work

- Core gives each stage a deterministic `stage_id` (`pipeline_run_id:index`) and records one result
  per stage (a unique key); a second result for the same stage is ignored.
- A worker can repeat an interrupted task. Core commits the debit and native IDP stage result
  together, so replay of the same stage cannot charge a second time. Core records grants, serves
  account balances, and can require an atomic reservation before admitting native tenant IDP work.
  Legacy runs keep their own credits and admission checks until cutover.
  See [Core extraction credits](../EXTRACTION.md#core-extraction-credits).

### Review

Core opens a Four-Eyes gate whenever any Fraud stage returns `requires_four_eyes`, the pre-check
included. A pre-check finding is then never lost when a pipeline has no post-verify stage, and the
post-verify stage can later be dropped.

## Consequences

- **IDP becomes about 2,000 lines**, a stateless worker with one task (`idp.extract_document`);
  its API, tables and migrations go. Core runs `repody-rules` directly and the web talks to Core
  only.
- **Core grows by about 5,000 lines** of moved code (admin, Keycloak, access, credits,
  workflows, runs, the review data), with tests on a migrated Postgres.
- **Production cutover is a release of its own.** The hosted Compose manifest still starts
  the original IDP API and worker. The Core-only browser needs the replacement services and
  Keycloak configuration in the same release. Rehearse the clean deployment and verify
  bootstrap administrator access, workflows and reviews on staging before the approved data
  reset. Publish the release from the staging-verified commit.

## Order

1. Test foundations: Core tests on Postgres, CI starts the Core and Fraud images, the web uses the
   generated Core types.
2. Core fixes found by the audit (overrides, constraints, payload cap, cancel, deadline, approvals),
   and the pre-check gate.
3. Fraud without a database.
4. Add the per-document extraction contract, validate source assignments and cap task payloads.
   Keep a contract schema snapshot to check changes across releases.
5. Hatchet hardening (re-push a decision until its run consumes it, eviction policy, cancel,
   dispatch attempts, shutdown grace) and orchestration tests on embedded Hatchet.
6. `repody-rules`; per-document extraction with the model adapter and the cache; Fraud's intake
   checks, sandboxed parsing and `fraud.inspect_file`.
7. Core: RFC 9457 errors, an append-only audit chain with checkpoints, row-level security,
   observability.
8. Move to Core, in three phases: admin, Keycloak and access requests; credits; workflows, runs and
   the review data. Each phase: Core gains it, the web switches, staging proves it, IDP deletes it.
9. Production cutover (owner approval), then IDP's tables and API are removed.
