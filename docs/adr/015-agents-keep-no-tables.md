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

| Concern                                                         | Owner                         |
| --------------------------------------------------------------- | ----------------------------- |
| Workflow definitions (documents, fields, rules), their versions | Core                          |
| Pipeline and stage results, run history, the review UI's data   | Core                          |
| Credits: balance, the one debit per IDP stage                   | Core                          |
| Users, roles, Keycloak administration, access requests          | Core                          |
| The audit chain (admin events included)                         | Core                          |
| Extraction (NuExtract on Modal) and rule evaluation             | IDP, stateless                |
| Validating a workflow definition (schema and rule syntax)       | IDP, as a task Core calls     |
| File forensics                                                  | Fraud, stateless, no database |

### The contracts

All changes to `repody_common.contracts` are **additive for one release**: a new field is
optional, the old one stays until every installation runs the new workers. Queued tasks carry old
payloads, and Core and the agents restart at different moments.

- `IdpStageInput` gains `workflow` (the full definition, inline) and `documents`, one entry per
  file: `{artifact_id, document_type}`. IDP uses the inline definition when present and stops
  reading its own tables once every caller sends it.
- `IdpStageOutput` gains `rule_results` (rule id, status, detail, affected fields) and keeps
  `pages_processed`, from which Core meters credits.
- Fraud's outputs are unchanged. Core keeps them; Fraud's `fraud_analyses`, `fraud_findings`,
  `document_fingerprints` and `fraud_policies` tables go. Fraud's database is left in place for
  the owner to drop.

### Duplicate work

- Core gives each stage a deterministic `stage_id` (`pipeline_run_id:index`) and records one result
  per stage (a unique key); a second result for the same stage is ignored.
- A redelivered task (a worker lost mid-run) can run twice. Fraud is cheap and deterministic. For
  IDP it costs a second GPU extraction; that is accepted, and the debit stays single because Core
  charges once per recorded stage result.

### Review

Core opens a Four-Eyes gate whenever any Fraud stage returns `requires_four_eyes`, the pre-check
included. A pre-check finding is then never lost when a pipeline has no post-verify stage, and the
post-verify stage can later be dropped.

## Consequences

- **IDP becomes about 2,000 lines**, a worker with two tasks (`idp.extract_and_validate`,
  `idp.validate_workflow`); its API, tables and migrations go. The web talks to Core only.
- **Core grows by about 5,000 lines** of moved code (admin, Keycloak, access, credits,
  workflows, runs, the review data), with tests on a migrated Postgres.
- **Production cutover is a release of its own.** Production runs IDP without Core today. It needs
  Core deployed there, new `.env` values and a data migration of workflows, runs, credits and users.
  The owner approves it separately. Until then every change is expand/contract: Core gains the
  piece, the web switches, staging proves it, and IDP's copy is deleted last. Master stays
  releasable to today's production at every merge.

## Order

1. Test foundations: Core tests on Postgres, CI starts the Core and Fraud images, the web uses the
   generated Core types.
2. Core fixes found by the audit (overrides, constraints, payload cap, cancel, deadline, approvals),
   and the pre-check gate.
3. Fraud without a database.
4. Contracts: `workflow`, `documents`, `rule_results` (additive).
5. Move to Core, in three phases: admin, Keycloak and access requests; credits; workflows, runs and
   the review data. Each phase: Core gains it, the web switches, staging proves it, IDP deletes it.
6. Production cutover (owner approval), then IDP's tables and API are removed.
