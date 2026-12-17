# Architecture principles

The rules every change to Repody keeps, how each one is checked, and whether it holds today.
[ADR 001](./adr/001-record-decisions.md) explains why they live here; the decisions behind them
are in [docs/adr](./adr/README.md). A1–A13 kept their meaning from the earlier checklist, so
older references stay valid.

How to read this page:

- **Rule**: what holds, in one or two sentences. Settings and numbers live in the code and the
  manifests, which are linked; this page does not copy them.
- **Check**: what tells us the rule holds. _CI_ runs on every pull request, _deploy_ on every
  deploy to production (the smoke test), _review_ means a person or an agent reads it.
- **Today**: **met**, **partly** (what is missing is named), or **not met**. A principle that is
  not met yet is **proposed**: it is the direction, not yet a reason to block a merge.

Status last checked on 2026-12-09, against the staging stack that
[ADR 019](./adr/019-one-hosted-environment.md) has since removed.

## Shape of the platform

**A1 One control plane.** Core (`services/core`) is the only HTTP API and the only owner of
application data in Postgres. IDP and Fraud are stateless Hatchet workers with no database
credentials and no API besides a health probe. The web app holds no data of its own.
([ADR 002](./adr/002-core-owns-api-and-data.md))

- Check: CI (`bun run architecture:check`, import-linter), review of `deploy/vps/compose.yaml`
  and the Helm chart.
- Today: **met**.

**A2 Clean code gates.** Layers import one way; typing is strict; no lint, format or dead-code
drift; the SonarCloud gate is green. Prefer the simple design until real use demands more.

- Check: CI (`bun run verify`, ruff, pyright, tsc, oxlint, oxfmt, knip, SonarCloud).
- Today: **met**.

**A3 Durable work through Hatchet.** Durable task bodies only orchestrate: no direct database, S3
or rules I/O. A permanent error raises `NonRetryableError` at once. Every task declares its
worker pool, its timeouts and its concurrency. Every failure that ends a task for good reaches
error tracking (A7).

- Check: CI (`services/core/tests/test_hatchet_embedded.py` on embedded Hatchet), review.
- Today: **partly**. Every task declares pool, timeouts and concurrency. Unexpected permanent
  failures reached the logs only, not Bugsink, until #343 (Core and IDP, 2026-12-09). Fraud still
  turns a missing or forbidden S3 object into `NonRetryableError` without an error report; whether
  Core's report of the failed stage covers it is not verified. Only Core's pipeline has an
  `on_failure_task`, which this rule does not require.

**A4 Postgres owned by Core, safe for tenants.** Separate migrator and application roles; the
application role has no `BYPASSRLS` and every tenant table has `FORCE ROW LEVEL SECURITY`. No
database lock is held across a network call; locks are taken in one documented order.

- Check: CI (Core tests on a migrated Postgres), review of migrations.
- Today: **met**. The asyncpg statement caches are off for PgBouncer in transaction mode, which
  only the Helm lane uses (`deploy/managed/cloudnativepg`); the VPS has no PgBouncer. Re-measure
  before changing it.

**A5 Native features before our own code.** Use what the framework or library already does
(FastAPI limits, RFC 9457 errors, httpx auth, botocore retries, generated OpenAPI clients)
instead of wrapping it.

- Check: review.
- Today: **met** as far as reviews have looked.

**A6 A thin, stateless web app.** `proxy.ts` is synchronous and does no network I/O. The Core
proxy route checks the request's origin. Session refresh is safe across replicas. URLs the app
sends users to are built from the configured public origin (`BETTER_AUTH_URL`), never from the
request's own address. The code is React Compiler clean.

- Check: CI (tsc, oxlint, React Compiler lint, unit tests), the UX tests on staging.
- Today: **met**. A session that ended mid-form sent users to `https://0.0.0.0:3000/login`; fixed
  2026-12-09 (#346).

## Running it

**A7 Every error is seen, every log is kept.** All services log structured JSON to Loki. Every
error, from the Python services, the Hatchet tasks and the browser, reaches Bugsink. Requests
carry an `X-Request-ID`. Traces go to a collector.

- Check: deploy (smoke test: Bugsink accepts the services' reports and the browser's, through
  `/api/errors`), review.
- Today: **partly**. Logs: every container reaches Loki (checked 2026-12-09). Errors: reach
  Bugsink, checked on each deploy since #344 and #349; the Bugsink project was missing from
  2026-12-08 to 2026-12-09 and every report was refused. Browser errors: since #342. **Not
  met:** traces (`OTEL_SDK_DISABLED: "true"` for every service on both stacks, no collector).
  The model's logs stay in Modal.

**A8 Fail closed: tenancy, limits and memory.** A user without a client group sees nothing. Memory
limits follow the documented formula next to each worker in the compose file; pool sizes fit
Postgres's connection cap. Rate limits are checked before any paid call (Turnstile, Modal). No
secret in `argv` or logs.

- Check: CI (tenancy and limit tests), review of the formulas in `deploy/vps/compose.yaml`.
- Today: **met**.

**A9 One rollback-safe deploy path.** One compose file per lane, no overlays. Migrations run
before services change; a failed start puts the previous release back. Images are pinned by
digest. The Helm chart mirrors the compose lane.

- Check: deploy (`up --wait`, rollback, smoke test), CI (`check_compose.py`, Helm lint).
- Today: **met**. The deploy rolled staging back twice on 2026-12-09 for a one-shot service
  (#347, #348): the rollback worked as designed.

**A12 Budgets before spending.** Uploads and downloads stream. Pages, payloads and tokens are
bounded before a request. Bad documents stop with `NonRetryableError` before any GPU time.
Per-account concurrency and hourly rates are capped. Drains finish before a container is
stopped. Temporary files expire.

- Check: CI (limit tests), review, the Modal billing report.
- Today: **partly**. No S3 lifecycle rule was found for temporary artifacts.

**A13 Evidence: supply chain and recovery.** Images are signed with an SBOM and provenance and
scanned (Trivy, CodeQL, SonarCloud). Containers drop all capabilities, run read-only where
possible and set `no-new-privileges`. Each account's audit events form a hash chain with daily
checkpoints. Backups are encrypted, off site, and restored in a test.

- Check: CI (signing, scans), deploy (signature verification), the nightly backup and weekly
  repository check (crontab), `backup.sh restore-test`.
- Today: **partly**. The restore test runs by hand only, not on a schedule.

## Proposed

These describe where the platform must go. They are not met today and do not block a merge yet.
Each becomes a check before it does.

**A14 Verified while running, and someone is told.** Every integration a user depends on has a
check in the deploy's smoke test (as error tracking now has). An alert reaches a named person
within minutes.

- Check: deploy (smoke test), an alert contact point.
- Today: **partly**. The smoke test covers sign-in, a pipeline and error tracking. No alert reaches
  anyone: neither Grafana nor Bugsink has a contact point (deferred by the owner, 2026-12-09).

**A15 Personal data is kept only as long as needed.** Uploaded documents are personal data. Each
tenant has a retention period after which a case's files and extracted values are deleted; a case
can be deleted on request; deletions are audited. A decision with effect on a person keeps a human
review path (the Four-Eyes gate).

- Check: `services/core/tests/test_case_deletion.py`; a retention test is still to define.
- Today: **partly**. An administrator can delete a case with its files and results, and the deletion
  is audited ([ADR 015](./adr/015-personal-data-retention.md)). Nothing is deleted after a period yet.

**A16 A security baseline we can name.** The platform targets
[OWASP ASVS 5.0](https://owasp.org/www-project-application-security-verification-standard/)
level 2, with a short threat model per entry point (web, Core API, workers, admin).

- Check: to define (an ASVS review, kept with the threat model).
- Today: **not met** as a whole; many controls exist (A4, A6, A8, A13).

**A17 Usable by everyone.** Pages meet [WCAG 2.2](https://www.w3.org/TR/WCAG22/) AA.

- Check: to define (axe in CI on the main pages; today it runs in the staging UX harness only).
- Today: **partly**, unmeasured.

## Ways of working

**A10 Docs match the code.** Docs, ADRs, the site and the benchmarks describe what ships. A
change that alters behaviour updates them in the same pull request.

- Check: CI (`deploy:check`, lychee, knip), review.
- Today: **partly**. The ADRs were rewritten from the code on 2026-12-09 and the code's ADR
  references checked; the marketing site and the benchmark docs have not been reviewed since.

**A11 Official docs first.** Read the vendored or official docs, and the existing code, before
building on a library or auditing it. This is a working rule for people and agents; it lives in
[AGENTS.md](../AGENTS.md).

## Exceptions

A change that cannot keep a principle says so in its pull request: which principle, why, and
until when. The exception is listed here and removed when it ends.

| Principle | Exception | Until | Pull request |
| --------- | --------- | ----- | ------------ |
| —         | —         | —     | —            |
