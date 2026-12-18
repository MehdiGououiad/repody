---
status: accepted
date: 2026-12-09
---

# 014 Extraction is paid in credits, one per page, held before the run and settled after

## Context and problem statement

On the hosted demo, clients pay for GPU time with credits. A run must not start without enough
credits, must not be charged twice when a task is redelivered, and must be charged for what was
actually read.

## Considered options

1. Charge after the run.
2. Hold an estimate when the run starts and settle each stage to the pages read, on an
   append-only ledger.

## Decision outcome

Chosen option: 2.

- Credits are an append-only ledger per account (`credit_entries`); the balance is its sum.
- Starting a pipeline holds credits for each extraction stage: one per image, and for a PDF its
  pages, counted at upload, up to the page limit (`REPODY_CORE_CREDIT_PAGE_LIMIT`). A PDF whose
  pages cannot be counted holds the limit. IDP reads no more pages than were held.
- Admission is serialized per account, and a run without enough credits is refused.
- Each stage is charged once, for the pages it read, when its result is recorded; the hold is
  released.
- On failure, cancellation or case deletion, only validated page counts committed before termination
  are charged. Release any outstanding reservation. A start alone proves no consumption.
  Repody absorbs unreported usage, including work lost to cancellation or a missing receipt.
- Fraud scans are not charged in credits; they are capped per hour per account.

### Consequences

- Good: no overdraft, no double charge on redelivery.
- Bad: a large PDF holds its whole page limit until it finishes.

### Confirmation

`services/core/tests/test_credits.py` runs on a migrated Postgres ([A8](../ARCHITECTURE-PRINCIPLES.md)).
