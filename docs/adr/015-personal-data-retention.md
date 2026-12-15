---
status: accepted
date: 2026-12-15
decision-makers: the owner
---

# 015 How long uploaded documents and their results are kept

## Context and problem statement

Uploaded documents (payslips, identity papers, bank statements) are personal data, and the GDPR
requires keeping them no longer than needed (storage limitation) and deleting them on a valid
request. Until this decision Core pruned decided access requests, but kept cases, their files in S3, extracted
values and results with no limit, and offered no way to delete a case. The audit chain is
append-only ([009](./009-audit-chain-and-four-eyes.md)), so a deletion must not break it.

## Considered options

1. Keep everything.
2. A retention period per tenant: after it, a case's files and extracted values are deleted and the
   case keeps only what the audit needs (ids, hashes, decisions, who and when). A case can also be
   deleted on request, which is itself an audit event.
3. Delete whole cases, audit events included.

## Decision outcome

Chosen: option 2, because it meets storage limitation and erasure without breaking the audit
chain: events keep ids, hashes, decisions and people, never extracted values.

**On request (built).** An administrator of the account deletes a case (`DELETE /v1/cases/{id}`,
permission `case:delete`, a button on the case page).

- One transaction deletes the case with its runs, results, reviews and corrections, and records
  `case.deleted` with the documents' hashes. The credit ledger stays.
- The same transaction notes the runs to stop and where the files are. Every minute Core's worker
  stops those runs, waits two minutes for their last writes, deletes the files in both buckets
  and records `case.files_deleted`. A failure is retried the next minute.
- All files made from a document are stored under its id
  (`packages/repody-common/src/repody_common/storage_keys.py`), so files a stopped run never
  recorded are found too.

  Fraud evidence stored before this decision (`fraud/evidence/`) was never linked to a case and is
  not found; it has to be removed once by hand.

**After a period (not built).** The owner still has to choose the default period. It will call the
same deletion.

Copies that expire on their own: the pages prepared for the model (`idp-work/`, one day), the
workflow engine's history (7 days) and the encrypted backups
(`deploy/vps/backup.sh` keeps monthly ones for 12 months). A restored backup brings back the cases deleted since
it was made; the audit trail does not list those, so delete them again.

### Consequences

- Good: a client's data-protection review has an answer.
- Bad: deleted documents cannot be re-run or re-reviewed.

### Confirmation

`services/core/tests/test_case_deletion.py` checks that a deleted case has no rows and no files, that
another case keeps its own, and that the audit chain still verifies ([A15](../ARCHITECTURE-PRINCIPLES.md)).
