---
status: accepted
date: 2026-12-09
---

# 007 Tenants are isolated by Postgres row-level security

## Context and problem statement

One installation can serve several client companies (shared tenancy), each a Keycloak group
`client-<name>`. A single missing `WHERE account_id = …` would show one bank's documents to
another.

## Considered options

1. Filter by tenant in application code only.
2. A database per tenant.
3. Row-level security in one database, under a role that cannot bypass it, plus the application
   filters.

## Decision outcome

Chosen option: 3.

- Every tenant table has a policy on `current_setting('app.tenant_id')`, set per transaction by
  Core's unit of work, and `FORCE ROW LEVEL SECURITY`.
- Two roles: `repody_core_migrator` owns the schema and runs migrations; `repody_core_app`
  (`NOBYPASSRLS`, no superuser, no create) runs the API and workers.
- Tenancy fails closed: with `REPODY_CORE_TENANCY=shared`, a user who is not an admin and belongs
  to no single `client-*` group gets no permissions.
- A worker task for one pipeline run binds the run's account (`db.account_session`), so it
  cannot touch another account's rows; only platform-wide jobs (dispatch recovery, pruning,
  audit anchoring) use the system session.
- No database lock is held across an S3 or Keycloak call; locks are taken in one documented order
  (row locks, then credit admission, then the audit chain).

### Consequences

- Good: a forgotten filter returns nothing instead of another tenant's rows.
- Bad: every transaction sets the tenant; platform-wide jobs use an explicit system session.
- Bad: one database for all tenants; a client needing physical separation runs its own installation.

### Confirmation

On a migrated Postgres, `test_postgres_rls_enforces_tenant_isolation_for_core_role` and
`test_sql_unit_of_work_binds_rls_and_rolls_back_on_error` check the policies, and
`tests/test_worker_tenancy.py` checks that a run's tasks cannot reach another account, under
the application role ([A4](../ARCHITECTURE-PRINCIPLES.md), [A8](../ARCHITECTURE-PRINCIPLES.md)).
