---
status: proposed
date: 2026-12-09
decision-makers: the owner
---

# 015 How long uploaded documents and their results are kept

## Context and problem statement

Uploaded documents (payslips, identity papers, bank statements) are personal data, and the GDPR
requires keeping them no longer than needed (storage limitation) and deleting them on a valid
request. Today Core prunes decided access requests, but keeps cases, their files in S3, extracted
values and results with no limit, and offers no way to delete a case. The audit chain is
append-only ([009](./009-audit-chain-and-four-eyes.md)), so a deletion must not break it.

## Considered options

1. Keep everything (today).
2. A retention period per tenant: after it, a case's files and extracted values are deleted and the
   case keeps only what the audit needs (ids, hashes, decisions, who and when). A case can also be
   deleted on request, which is itself an audit event.
3. Delete whole cases, audit events included.

## Decision outcome

Proposed: option 2, because it meets storage limitation and erasure without breaking the audit
chain: events keep hashes, not the personal data. To decide: the default period, who may delete a
case, and how a client exports a case before deletion.

### Consequences

- Good: a client's data-protection review has an answer.
- Bad: deleted documents cannot be re-run or re-reviewed.

### Confirmation

To define: a test that a case past its retention has no files in S3 and no extracted values, and a
test for deletion on request ([A15](../ARCHITECTURE-PRINCIPLES.md)).
