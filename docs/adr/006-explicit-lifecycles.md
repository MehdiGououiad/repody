---
status: accepted
date: 2026-12-09
---

# 006 Every status is an explicit state machine, enforced by the database

## Context and problem statement

Pipeline runs, cases, approvals, workflows and access requests all have statuses. When transitions
are scattered UPDATEs, a late worker overwrites a final state, a client sets a status nothing
should produce, and the UI handles states that never occur.

## Considered options

1. Statuses as free strings, changed where convenient.
2. One owner per lifecycle, transitions checked against a table, the database enforcing the
   invariants, and enums end to end.

## Decision outcome

Chosen option: 2.

- Each lifecycle has one owner in Core that moves it with a conditional UPDATE: a final state is
  never overwritten, and a second delivery of the same transition is a no-op.
- CHECK constraints in the migrations enforce valid statuses and their invariants.
- Statuses are enums from the database to the UI: `Literal` types, OpenAPI enums, generated
  TypeScript unions, and `Record<Status, …>` maps, so a new state is a type error until every view
  handles it.
- UI flows with phases are discriminated unions holding only their phase's data.
- [LIFECYCLES.md](../LIFECYCLES.md) documents every state machine.

### Consequences

- Good: a status bug becomes a type error, a failed CHECK, or a no-op instead of a silent bad row.
- Bad: a new state needs a migration, a code generation and a type-check pass.

### Confirmation

Core's tests run on a migrated Postgres with the constraints; `tsc` fails on an unhandled state.
