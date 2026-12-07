# ADR 014: Core orchestrates, agents are Hatchet workers

Supersedes the service shape in [ADR 013](./013-modular-three-agent-platform.md) §1 (standalone
module APIs) and its GPU, ONNX and visual-explainer plans. Keeps ADR 013's licensing, module
toggles and frontend modules. Builds on [ADR 011](./011-hatchet.md).

## Context

Core already orchestrates: its durable pipeline task runs IDP and Fraud as Hatchet tasks through
typed stubs ([`infra/queue.py`](../../services/core/src/repody_core/infra/queue.py)), with the
contracts in [`repody_common.contracts`](../../packages/repody-common/src/repody_common/contracts.py).

But each module is also a whole platform of its own. Fraud has a public API (`fraud-api`), its
own login checks, its own job table (`fraud_jobs`, `fraud_scan_attempts`) and its own scan
workflow. The result:

- `auth.py`, `db.py` and `storage.py` exist three times (backend, core, fraud): about 730 lines
  that drift apart.
- Two ways into Fraud (Core pipelines and `fraud-api`), with two job models and two sets of
  permissions to keep consistent.
- Every new agent would need the same API, auth and job plumbing again.

## Decision

**Core is the platform. IDP, Fraud and Operator are agents: Hatchet workers that do one job.**

| Concern                                                   | Owner                     |
| --------------------------------------------------------- | ------------------------- |
| Public API for work (cases, uploads, pipelines, results)  | Core                      |
| Login, permissions, module licences                       | Core                      |
| Cases, artifacts (S3), pipeline runs, approvals, audit    | Core                      |
| Starting workflows                                        | Core only                 |
| Doing the work (extract, verify, browse)                  | One agent each            |
| State only an agent needs (Fraud's template fingerprints) | That agent, in its own DB |

### The agent contract

- An agent registers one or a few Hatchet tasks and nothing else: no HTTP API besides its health
  probe, no auth code, no job table.
- Input and output are Pydantic models in `repody_common.contracts`, versioned by
  `contract_version`. Files travel as `ArtifactRef` (an S3 key), never as bytes in a payload.
- An agent writes what it produces (evidence images, reports) to S3 and returns `ArtifactRef`s.
  Core stores the output and serves it.
- Routing is one worker label, `pool=<agent>` (`idp`, `fraud`, `browser`), set as required on
  the task ([worker affinity](https://docs.hatchet.run/v1/advanced-assignment/worker-affinity.md)).
  Timeouts, retries, concurrency and rate limits are set per task in Hatchet.

### Agents calling agents

- **Through Core's workflow.** Core chains agents step by step (IDP → Fraud → approval). This is
  the normal case.
- **Mid-task, as a Hatchet child run.** When an agent needs another agent inside its own work (the
  Operator, later), it spawns the other agent's task with Hatchet
  [child spawning](https://docs.hatchet.run/v1/child-spawning.md), using that agent's contract
  from `repody_common`. Hatchet records, retries and cancels it with the parent.
- **Never over HTTP.** No agent knows another agent's address.

### Core's workflows

- A "standalone" scan is a one-step pipeline. One entry point, one job model.
- Approvals wait for the decision event with
  [durable event waits](https://docs.hatchet.run/v1/durable-event-waits.md) and a single
  deadline, not a re-read every 30 seconds.
- Core contains no document, extraction or fraud logic: it orchestrates and stores.

## Consequences

- **Gone:** `fraud-api`, Fraud's job tables and scan workflow, Fraud's `auth`/`db`/`storage`
  copies, and most of Fraud's `app/service.py`. The Fraud UI reads results through Core, with
  TypeScript types generated from Core's OpenAPI.
- **Fraud is sold with Core**, which ADR 013 already deploys in every installation. Module
  licences still gate which agents run.
- **Hatchet is required for all work.** It already was for IDP and Fraud; its health is the
  platform's health.
- **A scan takes one extra workflow step** (milliseconds next to the scan itself).
- **Data moves.** Fraud analyses and findings become Core pipeline output. Existing
  installations get a migration through new revisions, never edited ones.
- **Deploy changes.** Compose, Helm and the release workflow drop `fraud-api` and route Fraud
  through Core. Client installations get a values change, noted in the release.

## Order

1. Core: run-agent step, standalone pipeline, event-driven approvals, OpenAPI types.
2. Fraud becomes a worker only; `fraud-api` and its jobs are deleted.
3. The frontend reads Fraud results through Core.
4. Compose, Helm, release workflow and docs.
5. IDP moves to the same shape last (`services/idp`, `pool=idp`) and legacy `backend/` is retired. _(Completed 2026-12-07; see [ADR 015](./015-agents-keep-no-tables.md) and [ADR 016](./016-golden-architecture-principles.md).)_
