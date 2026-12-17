---
status: accepted
date: 2026-12-09
---

# 009 Decisions are recorded in a tamper-evident audit chain; sensitive ones need four eyes

## Context and problem statement

Regulated clients must show who decided what, and that the record was not altered afterwards.
Fraud findings and corrected values must be confirmed by a second person.

## Considered options

1. An ordinary audit table.
2. An append-only, hash-chained log per account with daily checkpoints, and a maker-checker gate
   in the pipeline.

## Decision outcome

Chosen option: 2.

- `audit_events` is append-only (a database trigger refuses updates and deletes) and each event
  carries the SHA-256 of the previous one for its account. A daily cron anchors each chain's tip in
  `audit_checkpoints` and in the logs.
- A pipeline opens a four-eyes gate when a Fraud or reading stage requires it, or when the workflow
  asks for an approval on every case (`always_approve`). Otherwise a clean case completes without a
  person. The checker must not be the maker; a corrected value is stored as an override, the rules run again, and the decision wakes
  the pipeline through a durable event ([003](./003-hatchet-runs-background-work.md)).

### Consequences

- Good: an altered or deleted event breaks the chain and is detectable.
- Bad: audit writes for one account are serialized (a lock per account chain).

### Confirmation

`services/core/tests/test_audit_chain.py` detects tampering and missing links;
`test_four_eyes_approval_rejects_same_maker_and_checker` covers the maker-checker rule. The
append-only trigger is created by migration `0014_audit_chains_rls_and_leases`.
