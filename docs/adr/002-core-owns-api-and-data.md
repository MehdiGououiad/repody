---
status: accepted
date: 2026-12-09
---

# 002 Core is the only API and data owner; agents are stateless Hatchet workers

## Context and problem statement

Repody sells modules (IDP extraction, Fraud Shield) to regulated clients who need one place to
authenticate, authorize, meter and audit every action. Earlier, each module carried its own API,
login checks, tables and job model: about 730 lines of auth, database and storage code existed
three times and drifted, and a pipeline could not be metered or audited end to end.

## Considered options

1. Each module is a full service with its own API and database.
2. One control plane (Core) owns the API and all data; modules are workers that do one job.

## Decision outcome

Chosen option: 2.

- **Core** (`services/core`) is the only HTTP API and the only owner of application data
  (Postgres `repody_core`, files in S3 through `ArtifactRef`s). It holds cases, workflows,
  pipeline runs, results, approvals, credits, users and the audit chain, and it alone starts work.
- **Agents** (`services/idp`, `services/fraud`) are Hatchet workers: no HTTP API besides a health
  probe, no database credentials, no auth code. An agent receives everything in its task input,
  reads and writes files in S3, and returns its result; Core stores, meters and audits it.
- Agents never call each other over HTTP. Core chains them in its pipeline
  ([003](./003-hatchet-runs-background-work.md)); an agent that needs another inside its own work
  spawns it as a Hatchet child task.
- The web app talks to Core only.

### Consequences

- Good: one permission model, one job model, one audit trail; a new agent is a task, not a service.
- Good: agents scale and fail independently, and hold nothing to leak.
- Bad: Hatchet is required for all work; its health is the platform's health.
- Bad: Core is large (admin, credits, workflows, pipelines, review data).

### Confirmation

- `bun run architecture:check` (import-linter) forbids FastAPI, SQLAlchemy and Alembic in the agents.
- The compose files and the Helm chart give the agents no database settings
  ([A1](../ARCHITECTURE-PRINCIPLES.md)).
