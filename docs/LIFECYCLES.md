# Lifecycles

Every status in Repody is a small state machine with one owner. This page lists them, their
transitions, and the code allowed to change each one. Decision: [ADR 006](./adr/006-explicit-lifecycles.md).

**Rule of thumb:** a status changes only through the code named under "Owner". Core Spine owns
every persisted state, enforces transitions with Postgres CHECK constraints and conditional
updates, and publishes them as enums in the Core OpenAPI schema (the generated client's model, `lib/api/generated/core/model/`).
The frontend holds each async flow as one discriminated union, so a contradictory state cannot be built.

| State machine                             | States                                                                     | Owner                                                                         | Enforced by                                                               |
| ----------------------------------------- | -------------------------------------------------------------------------- | ----------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| [Core pipeline](#core-pipeline)           | queued · running · waiting_approval · done · rejected · failed · cancelled | `services/core/src/repody_core/app/pipelines.py` & `infra/repos/pipelines.py` | `ck_pipeline_runs_status`, `PipelineStatus`                               |
| [Four-Eyes approval](#four-eyes-approval) | waiting_maker · waiting_checker · approved · rejected · returned_to_maker  | `services/core/src/repody_core/app/approvals.py` & `infra/repos/approvals.py` | `ck_approval_tasks_status`, `ck_approval_tasks_four_eyes_distinct_actors` |
| [Workflow](#workflow)                     | draft · published (`workflow_versions`) · archived                         | `services/core/src/repody_core/app/workflows.py` & `infra/repos/workflows.py` | `workflow_versions`, `archived_at`                                        |
| [Rule result](#rule-result)               | passed · failed · skipped · error                                          | `packages/repody-rules/src/repody_rules/evaluate.py`                          | `RuleResult.status`                                                       |
| [Access request](#access-request)         | new · provisioning · approved · declined                                   | `services/core/src/repody_core/app/access.py` & `infra/repos/access.py`       | `ck_access_requests_valid_status`, `lease_token`                          |
| [Builder sync](#builder-sync)             | idle · saving · publishing                                                 | `components/workflow/builder/use-builder-workflow.ts` (`BuilderSync`)         | TypeScript union                                                          |

## Core pipeline

```mermaid
stateDiagram-v2
  [*] --> queued: POST /v1/cases/{id}/pipelines or /v1/workflows/{id}/runs or /v1/fraud/scans
  queued --> running: Hatchet durable worker starts pipeline-execute
  running --> waiting_approval: stage requires Four-Eyes review
  waiting_approval --> running: Checker approves (durable event wake-up)
  waiting_approval --> rejected: Checker rejects
  running --> done: all stages complete
  queued --> cancelled: POST /v1/pipelines/{id}/cancel
  running --> cancelled: POST /v1/pipelines/{id}/cancel
  waiting_approval --> cancelled: POST /v1/pipelines/{id}/cancel
  queued --> failed: dispatch or timeout failure
  running --> failed: stage or timeout failure
  done --> [*]
  rejected --> [*]
  failed --> [*]
  cancelled --> [*]
```

- Core Spine runs every cross-module workflow, IDP workflow run, and standalone Fraud scan as a
  durable Hatchet `Workflow` (`pipeline-execute`, `pool=core`) with `@pipeline.durable_task` and
  `@pipeline.on_failure_task`.
- Fraud stores each page preview under its rendered SHA-256 digest within the source
  and tenant scope. Re-rendering different bytes creates a new artifact and preserves
  the earlier preview. Both case and Fraud downloads check size and SHA-256 against
  the recorded artifact and return HTTP 409 if the stored bytes differ.
- Core checks complete task messages against its 256 KiB budget. A Fraud worker can move
  large findings and preview metadata to a tenant-scoped, content-addressed object when
  Core opts in. The regular `core.finalize_fraud_stage` task reads up to 2 MiB per object
  and 8 MiB of stored evidence per stage,
  checks its SHA-256 and source IDs, and restores evidence in case order before persistence.
  Keep these objects available through retries and replay. Older callers use inline results.
- Each stage's outcome is persisted in `pipeline_stage_results`
  (`services/core/src/repody_core/infra/models.py`).
- Core commits the IDP decision and any fields needed by later stages with the stage receipt,
  artifact references and page debit. A redelivered finalizer returns that private handoff
  without reading storage or evaluating rules again. Concurrent attempts use the first committed
  result. Public stage responses omit the handoff, which expires with the stage. If a receipt
  predates migration 0024, replay stops because the original handoff cannot be verified.
- After IDP inference, the storage SDK retries report writes. If the write still raises,
  IDP reads the content-addressed object once with a byte limit and accepts an exact match.
  Otherwise it raises a non-retryable `ReportWriteError` so Hatchet cannot repeat paid
  inference for an upload error. An interrupted worker may still be redelivered if it dies
  before recording its outcome. A missing report is never a pre-read document refusal.
- `done`, `rejected`, `failed`, and `cancelled` are terminal; confirmed page receipts debit
  usage as each extraction stage commits, and reaching any terminal state releases the remaining
  unspent credit hold.
- `POST /v1/pipelines/{id}/cancel` cancels queued, running, or waiting pipelines and forwards
  cancellation to Hatchet. Core commits the target run ID under the pipeline lock before
  signaling. Late and duplicate dispatches add their own targets without replacing the owner.
  Cancelling a Hatchet run leaves the runs it started running, so each dispatch carries a label
  that Hatchet copies to all of them, and Core cancels by it too.
- Every minute, `core.pipeline_reconciliation` checks up to ten pipelines with pending
  cancellations and ten other active pipelines. It rotates targets and releases row locks
  before contacting Hatchet. Only a terminal engine status retires a cancellation target.
  A failed status lookup leaves the outcome unknown and still permits a cancellation retry.
- The first owner check is due after two minutes. Subsequent checks are due after four
  minutes, or 45 seconds if cancellation is pending. An engine failure or cancellation
  closes a stranded owner through Core's ordinary terminal transition. Engine completion
  without a committed Core outcome fails the pipeline because it cannot prove approval or
  usage. A concurrent terminal write always wins. This repairs new cancellation requests
  and already acknowledged active runs. Earlier lost cancellation targets are not backfilled.

- `DELETE /v1/cases/{id}` removes a case and its pipelines in any state. `deleted_cases` keeps the
  runs to stop and the files to delete until `core.clean_deleted_cases` has done both
  ([ADR 015](./adr/015-personal-data-retention.md)).

## Four-Eyes approval

```mermaid
stateDiagram-v2
  [*] --> waiting_maker: Core opens Four-Eyes gate
  waiting_maker --> waiting_checker: Maker submits review & optional overrides
  waiting_checker --> approved: Checker approves (checker_sub != maker_sub)
  waiting_checker --> rejected: Checker rejects (checker_sub != maker_sub)
  waiting_checker --> returned_to_maker: Checker returns with notes
  returned_to_maker --> waiting_checker: Maker revises & resubmits
  approved --> [*]
  rejected --> [*]
```

- Distinct actors (`maker_sub != checker_sub`) are enforced in both the application layer
  (`app/approvals.py`) and the database CHECK constraint
  (`ck_approval_tasks_four_eyes_distinct_actors`), with optimistic concurrency via
  `expected_updated_at`.
- Only the first stage may supply an existing `approval_id` for the original case.
  Later gates omit it so Core opens a checkpoint for that run and stage. Core rejects
  requests that reuse an earlier decision after processing (HTTP 422). A previously
  queued task that reaches such a gate fails without applying the old decision.
- Makers can correct document fields. The top-level `idp_report_ids` and
  `fraud_analysis_id` references are reserved for Core and cannot be edited.
- A corrected extracted value must be a field of the document's template and of its type; Core
  stores it as the extraction would. The workflow's rules run again on the corrected values, the
  results are kept on the review and their digest goes to the audit trail.
- Rejecting, returning, and approving while a rule fails or could not be computed need a note.
- For a run-owned gate, Core locks the pipeline row and commits the review, its audit
  event, the link to the run and the waiting status together. Cancellation takes the
  same lock. It either prevents creation or closes the linked review. Hatchet waits
  for a decision after the transaction ends. Repeated delivery reads the same review.
- Core acknowledges a decision event only after Hatchet accepts it. Disabled or
  interrupted delivery leaves it pending. Once a minute the recovery job retries
  approvals and queued pipelines in parallel, one item at a time per queue.
  Each engine call has five seconds. The batch stops after 40 seconds, leaving
  ten seconds for cancellation and cleanup before the Hatchet task deadline.

## Workflow

```mermaid
stateDiagram-v2
  [*] --> draft: POST /v1/workflows
  draft --> published: POST /v1/workflows/{id}/publish (creates immutable workflow_versions row)
  published --> published: edit draft + POST /publish (new version number)
  draft --> archived: DELETE /v1/workflows/{id}
  published --> archived: DELETE /v1/workflows/{id}
  archived --> [*]
```

- Publishing creates an immutable snapshot in `workflow_versions` (Core authenticates API runs with
  OIDC Bearer tokens, not per-workflow API keys). Every pipeline pins the `workflow_version_id` it
  started with.
- Archived workflows (`archived_at IS NOT NULL`) are hidden from active listings while historical
  cases and pipelines remain intact.

## Rule result

Set once per rule by `packages/repody-rules/src/repody_rules/evaluate.py`:

- `passed`: all conditions hold.
- `failed`: at least one condition failed (`action` is `flag` or `reject`).
- `skipped`: a required extracted value or document was absent.
- `error`: a value failed locale/type parsing, a cross-document reference was ambiguous, or the
  evaluation budget was exceeded.

## Access request

Public onboarding requests (`POST /v1/access-requests`) move `new -> provisioning -> approved` (or
`new -> declined`). A fenced 2-minute `provisioning_started_at` + `lease_token` claim protects
Keycloak user/group creation without holding a PostgreSQL lock across outbound HTTP calls; expired
`provisioning` leases recover cleanly back to `new`. Declined requests are purged automatically
after `REPODY_CORE_ACCESS_REQUEST_RETENTION_DAYS` (default 90 days).

## Builder sync

```mermaid
stateDiagram-v2
  [*] --> idle
  idle --> saving: Save draft, or autosave 2.5 s after an edit
  idle --> publishing: Publish version
  saving --> idle
  publishing --> idle
```

One mutation runs at a time: Save and Publish are disabled outside `idle`, and autosave waits for
`idle`, so a publish never races an in-flight draft save.

Autosave omits new unfinished rules and pauses while a previously saved rule is incomplete.
The builder keeps those edits marked unsaved. Publishing an unchanged draft reuses its revision.

The Test step reuses the samples selected in Fields. A draft test needs a sample and an extraction
definition for every document type. The builder names unfinished rules that block publishing and
recommends reviewing a test before publishing. A test result is optional.

## Adding or changing a state

1. Backend: update the `Literal` enum in `services/core/src/repody_core/schemas/` and enforce
   transitions only through the owner module above.
2. Write an Alembic migration in `services/core/alembic/versions/` updating existing rows and the
   matching `CheckConstraint` in `services/core/src/repody_core/infra/models.py`.
3. Run `bun run codegen:core`, then `bun check` to update every frontend `Record<Status, …>` and
   discriminated union.
4. Update this page and tests in `services/core/tests/`.

## Submission retries

Standalone case creation (`POST /v1/cases` and `POST /v1/cases/with-files`) accepts
an optional `Idempotency-Key`. The drawer supplies one automatically. Reuse it
with the same metadata and ordered files to recover the case after a lost response.
The key is scoped to the effective account and caller. Changed content returns 422. Omitting the header creates a new case each time. Concurrent uploads can
write temporary copies. Core removes the losing copy on a best-effort basis and
retains files if it cannot confirm whether the database committed.

For a new case with a pipeline, send one multipart `POST /v1/pipelines` with a
required `Idempotency-Key` scoped to the account and caller. Send `launch` as a JSON
text field with `external_ref`, `input_payload` and ordered `stages`. Repeat the
`files` field for each source. An `idp_workflow` stage requires a pinned
`workflow_version`, `workflow_id` and one `template_ids` entry per file in order.
A `four_eyes_gate` opens a new review when reached. It cannot reuse an approval. Without one, Core
opens a review only when a Fraud or reading stage needs a person, or when the workflow has
`always_approve`; a clean case becomes `completed`.

An `idp_draft` preview sends the draft definition with one sample per template in
document order. Core binds each template to the uploaded artifact at that position
and runs the existing `idp_documents` stage. This does not publish the draft.
Retrying with changed templates, rules or files under the same key returns 422.

Core commits the case, run and credit holds together before dispatch. A 202 response
identifies the run and case. If the response is lost, repeat the same request with
the same key. Object storage is separate from Postgres. Cleanup of failed or losing
uploads is best effort. Separate calls to create a case and then start a pipeline
do not share this guarantee.

Use one `Idempotency-Key` per standalone fraud scan or published workflow submission.
Retry with the same ordered files, filenames and options. Core checks the request
digest before returning an existing run, including when two submissions race.
Reordering keys inside a JSON object is safe. Changing file order, template assignments,
locale, external reference or requested version changes the request.

If you omit the workflow version, omit it again on retry. A new publication does not
switch a repeat submission to the new version. An unchanged retry returns the original
run without creating another case, dispatching work or reserving more credits.

- HTTP 422 for a reused key with changed inputs means the new request was rejected.
  Use a new key only for intentionally new work.
- HTTP 409 for a key recorded before request verification means Core cannot verify the
  original inputs. Check the original run before deciding whether to submit again.
