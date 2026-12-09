# Test plan, part 2: every module

[TEST-PLAN.md](./TEST-PLAN.md) tested the platform end to end: documents, fraud, rules, hostile files,
abuse, failures, load and a production-day replay. This part widens it to every module and to what
production will meet beyond documents: sign-in, the web app, releases, backups and data deletion.

It is **run once, by hand**, not on a schedule. Each test is a script under `benchmarks/staging/` that
runs again with one command, so the whole part can be repeated later (for a release, or after a large
change). Findings go to the same findings log as part 1.

## Decisions (owner, 9 December 2026)

| Question                | Decision                                                                                           |
| ----------------------- | -------------------------------------------------------------------------------------------------- |
| Where                   | Staging only. Production is read through its health check and logs, never touched.                 |
| Continuous testing      | Not now. One run; the scripts stay re-runnable.                                                    |
| Staging changes allowed | Rollback test, backup restore drill (into a throwaway database), a stub model for the load test.   |
| Not allowed             | `IDP_SECOND_READ=all` on staging. The "second read everywhere" pass is skipped.                    |
| Expected peak (1×)      | 50,000 documents a day: about 100 uploads a minute at a busy hour (1.7/s). 2× = 3.4/s, 5× = 8.5/s. |
| GPU budget              | Up to $5 more on staging's Modal model, on top of part 1 (about $5).                               |

## Per module

Each row: what production will do to the module that part 1 did not test, and how it is tested.
"UI" means Playwright against staging's web app; "API" a Python script with the test accounts;
"DB" a read-only query; "chaos" `benchmarks/staging/chaos.sh`.

### Sign-in and roles (Keycloak)

| Scenario                                                                                     | How                  |
| -------------------------------------------------------------------------------------------- | -------------------- |
| Token expires during a long review; refresh after logout                                     | UI                   |
| User removed from an account, or role changed, while signed in: how long the old token works | API + Keycloak admin |
| A user in two client groups: which account they act in                                       | API                  |
| Keycloak down 10 minutes: web app message; API calls with valid tokens                       | chaos + UI           |
| Brute-force sign-in: lockout; disabled user                                                  | UI                   |

### Access requests (sign-up, Turnstile)

| Scenario                                                 | How        |
| -------------------------------------------------------- | ---------- |
| Same email twice; very long and Unicode names; spam rate | API        |
| Turnstile token missing, reused, or from another site    | API        |
| Approve and reject the same request at once              | API (race) |

### Accounts and platform admin

| Scenario                                                                       | How      |
| ------------------------------------------------------------------------------ | -------- |
| Suspend or delete an account while its runs are in flight                      | API + DB |
| Credit grant replayed with the same request key; negative and huge grants      | API      |
| Every platform list filters by account; every admin action is in the audit log | API + DB |

### Workflows

| Scenario                                                                 | How      |
| ------------------------------------------------------------------------ | -------- |
| Two editors, one workflow: the second save refused (`expected_revision`) | API      |
| Publish while runs use the previous version; a run keeps its version     | API      |
| 200 fields, nested tables, empty schema, rules naming missing fields     | API      |
| NuExtract template import: valid, malformed, hostile                     | API + UI |
| Archive a workflow with queued runs                                      | API      |

### Cases, files and storage

| Scenario                                                        | How                    |
| --------------------------------------------------------------- | ---------------------- |
| Maximum files per case and maximum size; 20 files in one upload | API                    |
| Every artifact type fetched with another account's id           | API                    |
| Case list and search at 100,000 cases (pagination, speed)       | API + DB               |
| Storage disk full                                               | chaos (staging volume) |

### Pipelines (Hatchet, recovery cron)

| Scenario                                                                                                    | How                           |
| ----------------------------------------------------------------------------------------------------------- | ----------------------------- |
| A service killed at a precise step: after the charge, before the result; after a decision, before the event | chaos timed on logs           |
| Dispatch failing until `MAX_DISPATCH_ATTEMPTS`: the run fails cleanly                                       | chaos (Hatchet down long)     |
| Cancel racing completion; retry of a finished run                                                           | API                           |
| Approval window (`approval_sla_hours`) reached on a waiting run                                             | API + short SLA on a test run |
| 2,000 queued runs, then workers come back                                                                   | load + chaos                  |

### IDP

| Scenario                                                                          | How             |
| --------------------------------------------------------------------------------- | --------------- |
| Page limits: 1, 99, 100 pages                                                     | API             |
| Rotated pages, stamps over numbers, tables across pages, mixed languages          | Generator + API |
| Modal: 50 documents at once (cold start, container cap), endpoint down 20 minutes | API, GPU        |
| Same documents twice: run-to-run noise                                            | API, GPU        |
| Public sets not run in part 1 (CORD, FATURA2, FantasyID): a sample each           | API, GPU        |

### Rules

| Scenario                                                       | How                 |
| -------------------------------------------------------------- | ------------------- |
| Every operator × every number and date format (FR, MA, AR, EN) | Property tests (CI) |
| Rules on table rows; tolerance edges; a rule on an empty field | Property tests      |
| A Maker override that breaks a rule: is the rule run again?    | API                 |

### Fraud

| Scenario                                                                 | How             |
| ------------------------------------------------------------------------ | --------------- |
| Signed PDFs: valid, expired, revoked certificate                         | Generator + API |
| Word/LibreOffice/Google Docs/online-editor exports, PDF/A, scan-then-OCR | Generator + API |
| Screenshots of documents; images with and without EXIF                   | Generator + API |

### Four-Eyes approvals

| Scenario                                                       | How        |
| -------------------------------------------------------------- | ---------- |
| Two Checkers decide one task at once                           | API (race) |
| Maker overrides on every field type; "returned to maker" loops | API        |
| Queue of 500 waiting tasks: order, paging, speed               | API + UI   |
| Approve a cancelled run (found failing: F-022)                 | API        |

### Credits

| Scenario                                                      | How                  |
| ------------------------------------------------------------- | -------------------- |
| Credit race: 20 submissions with credit for 5                 | API (fourth account) |
| Credit runs out between two stages of one pipeline            | API                  |
| Ledger reconciled: grants − charges = balance shown in the UI | DB + UI              |

### Audit log

| Scenario                                                                   | How          |
| -------------------------------------------------------------------------- | ------------ |
| One row changed in a copy of the database: verification fails and names it | Throwaway DB |
| Daily checkpoint cron missed for 3 days                                    | Throwaway DB |
| Verification time and memory at 10 million events                          | Throwaway DB |

### Web app

| Scenario                                                                       | How         |
| ------------------------------------------------------------------------------ | ----------- |
| Review flow in English, French and Arabic (right to left)                      | UI          |
| Keyboard only; phone width; slow network; a moment offline                     | UI          |
| Hostile filenames displayed; double-click on approve; back button after submit | UI          |
| Old page open across a deploy (old JavaScript, new API)                        | UI + deploy |

## Across modules

| Area           | Scenario                                                                                                                         | How                         |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------- | --------------------------- |
| Security       | OWASP ZAP baseline on the API and the web app; headers (CSP, HSTS), CORS; SSRF through any URL field                             | ZAP container on the server |
| Data lifecycle | Delete one person's data across cases, files and audit (and how a hash chain allows it); export and delete a whole account       | API + DB                    |
| Backups        | Restore staging's latest backup into a throwaway database; time it; count what is missing                                        | Server                      |
| Releases       | Rollback: previous release's images on staging's database, then current master again; migration time on a large copy             | Staging deploy              |
| Observability  | For each failure injected: did an alert fire, did Bugsink group it, can one request be followed through API, Hatchet and worker? | Grafana, Bugsink            |
| Capacity       | Pipelines at 1×, 2×, 5× with the stub model, 30 minutes each; API with `--workers 3`                                             | k6 + stub                   |
| Time           | Crons across midnight; clock skew between containers; Hijri dates on Arabic documents                                            | Server + generator          |

## Needs people (not run by Claude)

- Phone photos of 20 printed generated pages.
- An Arabic reader checking 10 generated Moroccan documents.
- The expected peak, later measured from real use instead of chosen.
