---
status: accepted
date: 2026-12-09
---

# 001 Decisions are short MADR records; principles live on one page with their checks

## Context and problem statement

Repody's earlier records mixed decisions, plans and settings, were edited in place after being
accepted, and stated things that were no longer true (OpenTelemetry on everywhere, an S3
extraction cache, a contract snapshot test, continuously verified backups). People and coding
agents follow them, so a wrong record causes wrong work.

## Considered options

1. Keep the old records and add amendment notes.
2. Start a new set that describes the platform as it is, one decision per record, in
   [MADR 4.0](https://adr.github.io/madr/), with the cross-cutting rules on a separate page.

## Decision outcome

Chosen option: 2. The old records were removed on 2026-12-09; git history keeps them.

- One record, one decision: context, the options considered, the outcome and its consequences,
  and a **Confirmation** section saying how we know it holds.
- A record is not rewritten when the decision changes: a new record replaces it, and the old one
  is deleted in the same pull request. A correction of fact may be made in place.
- Settings and numbers stay in the code; a record links to them.
- The rules every change keeps (A1–A17) are on
  [ARCHITECTURE-PRINCIPLES.md](../ARCHITECTURE-PRINCIPLES.md), each with its check and its status
  today.

### Consequences

- Good: a reader sees the current platform, not its history.
- Bad: the reasoning behind replaced decisions is only in git history.

### Confirmation

A pull request that changes a decision adds or replaces its record. An architecture audit checks
each record's Confirmation against the running stack.
