# Test plan, part 3: the platform as its users live it (UI, UX, end-to-end journeys)

Parts 1 and 2 ([part 1](./end-to-end.md), [part 2](./modules.md)) test
the engines: extraction accuracy, fraud signals, rules, load, failures and abuse, mostly through the API.
This part tests the product as a person uses it, in the browser, on staging.

It was written in two passes:

- **Ideal first:** the journeys and the experience a bank, lender or rental agency in France or Morocco
  should get, written without looking at the code.
- **Comparison second:** each ideal step is set against what the app does today. A gap is a finding to
  confirm on staging, not a verdict.

It runs on **staging only**, with the test accounts. It uses no production data and no real customer
documents. The owner's real-world documents come later, as their own run.

## 0. How to run it

| What                  | How                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Where                 | `https://staging.repody.com`, behind Cloudflare Access. A person passes Access with their email. Automation uses the Cloudflare Access service token `repody-ui-tests` (proven on 2026-12-09): `benchmarks/staging/ux.sh` runs Playwright in a container on the VPS and sends the token from `repody-testrun/.access` (mode 600).                                                                                                                                                                                                                              |
| Who                   | `tester@staging.repody.com`, an operator in `client-repody-test` (who cannot publish a workflow: `ux-admin` does). Its password is `UI_TESTER_PASSWORD` in staging's `.env`: read it into the environment and type it, never print or log it. The checker, client admin, viewer and other-tenant identities are `ux-checker`, `ux-admin`, `ux-viewer` and `ux-other` (`benchmarks/staging/ux_accounts.sh`; passwords in `repody-testrun/.ux`, mode 600). The platform admin (`admin@staging.repody.com`) needs an authenticator code, so it is walked by hand. |
| Model cost            | The UI runs use the **stub model** (`benchmarks/staging/stub.sh on`). The real model is used only for J1's first-value timing, with at most 5 documents (about $0.10). Restore Modal afterwards (`stub.sh off`).                                                                                                                                                                                                                                                                                                                                               |
| Evidence              | A Playwright trace, a screenshot per step and an axe report per page go to `benchmark-reports/ux/` (git-ignored). Each finding gets an ID (`UX-nnn`), a severity, the persona, the page, and what the ideal would be.                                                                                                                                                                                                                                                                                                                                          |
| Browsers and viewport | Chromium desktop 1440×900 is the base. Then Firefox and WebKit on the main journeys, a 390×844 phone and a 768×1024 tablet.                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| Languages             | Every journey in English and in French. Arabic text is entered in data fields: Arabic is a document language here, not a UI language.                                                                                                                                                                                                                                                                                                                                                                                                                          |

Severity:

- **S1:** blocks the journey, or loses or misstates data or money.
- **S2:** the user can finish, but only with help or a workaround.
- **S3:** friction, unclear wording, or extra steps.
- **S4:** polish.

## 1. Personas

| #   | Persona                           | Who they are                                                                                                                   | What they need from Repody                                                                                                    | Roles in the app                |
| --- | --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------- |
| P1  | **Operator (Maker)**              | Back-office clerk at a lender or rental agency. Processes 50–300 files a day, works under time pressure, and is not technical. | Drop the files, get the fields, fix what is flagged, pass the file on. Never retype what the machine read correctly.          | `operator`                      |
| P2  | **Checker (second reviewer)**     | A senior colleague or the compliance team. Approves what a Maker submitted.                                                    | See exactly what changed and why, next to the document. Decide quickly and safely. Never approve their own work.              | `operator` (a different person) |
| P3  | **Fraud analyst**                 | Risk team. Investigates documents the fraud engine flagged.                                                                    | Signals in plain language, where they are on the page, how sure the engine is, and a way to escalate or clear.                | `operator`                      |
| P4  | **Client admin**                  | The customer's team lead or IT contact.                                                                                        | Invite and remove colleagues, assign roles, see credit use, design workflows for their document types.                        | `admin`                         |
| P5  | **Viewer / auditor**              | Internal audit, a regulator's visit, or a manager.                                                                             | Read-only access to cases, decisions and the tamper-evident audit trail. Proof that the four-eyes rule held.                  | `viewer`                        |
| P6  | **Platform admin (Repody staff)** | The owner or support.                                                                                                          | Create client accounts, grant credits, answer access requests, see health, and help a client without seeing more than needed. | `platform_admin`                |
| P7  | **Integrator**                    | The client's developer, who connects their system through the API.                                                             | Clear API docs, credentials, idempotency and status polling, and ideally webhooks.                                            | service account                 |
| P8  | **Newcomer**                      | Someone who asked for access, or a client user on day one.                                                                     | Understand what Repody does and get a first result in minutes, without a demo call.                                           | none, then `operator`           |
| P9  | **Hostile user**                  | A curious or malicious user inside a client account, or someone outside.                                                       | To be stopped politely: no data from another account, no self-approval, no script execution, no credit theft.                 | any                             |

## 2. The ideal journeys (written before looking at the app)

### J1. First value (P8, then P1): sign-up to first extracted document in under 10 minutes

1. Land on the public page and understand in one sentence what Repody does for _my_ documents (French or Moroccan payslips, invoices, ID, tax notices, bank statements).
2. Ask for access with a short form (name, company, email, country, volume). See what happens next and when.
3. Receive an invitation email in my language, set a password, and land on a **welcome** screen: what is set up for me, my free credits, one call to action.
4. Choose a ready-made template ("Payslip FR", "Invoice MA"), or let the system suggest one from my file.
5. Drop a file and watch progress per document (queued, reading, checking), with an honest wait estimate.
6. See the fields next to the document, each value linked to where it was read on the page, with the doubtful ones highlighted.
7. Accept or correct, then export (JSON, CSV, or copy) or send it on. Know what it cost.

### J2. Daily processing (P1): the queue is the home page

1. Sign in once (SSO session lasts the working day). Land on **my work**: what is waiting for me, oldest first, with the SLA clock.
2. Submit a batch: drop 40 files, or many cases at once. Each becomes a case with a reference I can find later (external reference or client name).
3. Clean cases flow through without me. I only see exceptions: low confidence, a rule failed, fraud signals, unreadable files.
4. Exception screen: document on the left, fields on the right, the problem explained in words ("net pay 2,345.00 does not equal gross minus deductions 2,435.00"). Keyboard-first: Tab through fields, Enter to accept, a shortcut to the next case.
5. A correction asks for a reason only when policy requires one, and remembers common reasons.
6. Submit to the checker. The case leaves my queue. I can see where it went.
7. Unreadable or refused file: told immediately, in one line, with what to do (ask the customer for an unlocked PDF). Not charged.
8. Search for any case by reference, name, date or status. Filters stay when I come back.

### J3. Four-eyes (P2): decide safely and quickly

1. My queue shows only the cases waiting for a checker, excluding the ones I made.
2. The review screen shows **the difference**: machine value, Maker's value, Maker's reason, and the document region.
3. Approve, reject, or return with a note. Return and reject need a note; approve does not. The confirmation states the consequence.
4. If someone else decided first, or the run was cancelled, I'm told plainly and nothing is applied twice.
5. The decision receipt shows who made, who checked, when, and a hash. It's printable and linkable for an auditor.

### J4. Fraud investigation (P3)

1. A list of scanned documents sorted by risk, filterable by severity and status, with an unread/new marker.
2. A risk score in words ("high: the text layer was edited after signing"), not just a number.
3. A viewer that overlays where each signal is on the page, with zoom and pan, and toggles boxes on and off.
4. Actions: clear (with a note), escalate into a case, or link to an existing case. The outcome is recorded in the audit trail.
5. Shareable permalink for a colleague with the same rights.

### J5. Designing a workflow (P4)

1. Start from a template, or from a sample document from which the system proposes fields.
2. Name the fields in business terms, with types (date, amount + currency, IBAN/RIB, ICE, SIREN) and validation.
3. Add rules in a readable form ("gross − deductions = net, tolerance 0.01"), not code.
4. **Test on sample files before publishing**: see the fields and rule results, and what each run would cost.
5. Publish with a version. Old runs keep the version they ran with. Roll back to a previous version.
6. Never lose a draft (autosave, a warning when leaving).

### J6. Running the account (P4, P6)

1. Client admin: invite a user (email, role), resend, reset access, disable, remove. Each change is confirmed and audited. They can't remove themselves or the last admin.
2. Credits: balance, holds, burn rate, "about N days left at this rate", low-balance warning before it blocks, a way to buy or ask for more.
3. Platform admin: access requests inbox, create a client in one step (account + first admin + credits), grant credits with a note, see each client's health (errors, queue, spend). Never see document content unless asked by the client.

### J7. Audit (P5)

1. Read-only everything. No action buttons, rather than buttons that fail.
2. Per case: a timeline of every event (upload, extraction, corrections, decisions, exports), with actor and time in my time zone.
3. Verify the audit chain in one click, with a meaningful result ("intact, 1,204 events, last anchored today 02:17").
4. Export the evidence pack (PDF/JSON) for a case or a period.

### J8. Integration (P7)

1. Create an API credential in the UI. See it once. Rotate and revoke it.
2. Interactive API reference with examples in the client's language.
3. Webhook on case completion and decision, signed, with retries and a delivery log.
4. The same idempotency, errors and limits as the UI. A `Retry-After` header on 429/503.

### Cross-cutting ideal

- **Trust:** every number has a source on the page. Every automated decision can be explained.
- **No dead ends:** every error says what happened, whether data was kept, and what to do next.
- **Status vocabulary** is the same everywhere and explains what happens next ("waiting for a checker", not just `waiting_checker`).
- **Accessibility:** WCAG 2.2 AA, fully keyboard-operable, visible focus, screen-reader landmarks and live regions for progress.
- **French and English** are complete and natural. Dates, numbers and currency follow the locale: `1 234,56 €`, `1 234,56 MAD`.
- **Speed:** pages interactive in under 2.5 s on a laptop. Lists stay fast at 10,000 cases.
- **Safety:** destructive actions are confirmed, and undoable where possible. Sessions expire without losing work in progress.
- **Phone:** reading and approving a case works on a phone. Designing workflows can stay desktop-only.

## 3. Ideal against today (code inventory, corrected by the staging run of 2026-12-09)

`Have` = present, `Part` = partly, `None` = missing. Rows marked _(staging)_ were changed by what the browser run found; the full evidence is in `benchmark-reports/UX-FINDINGS.md` (git-ignored).

| Ideal                                                     | Today                                                                                                                                   | Status | To confirm with |
| --------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- | ------ | --------------- |
| Public page explaining the product, access request        | Access request with Turnstile exists (API, sign-up)                                                                                     | Part   | UX-101          |
| Invitation in the user's language, first password         | Admin invites; the UI shows a one-time password to copy (`admin.passwordTitle`); no email flow found                                    | Part   | UX-102, UX-601  |
| Welcome / first-run guidance                              | _(staging)_ The hub is a dashboard of counters in internal words ("agents", "governance"); nothing says what to do first                | Part   | UX-103          |
| Ready-made templates per country and document             | _(staging)_ The builder starts blank, in plain words; no templates                                                                      | None   | UX-501          |
| Progress per document with an honest estimate             | Pipeline status glyphs; "queued" with no reason (F-004 showed queues with no explanation)                                               | Part   | UX-204          |
| Fields next to the document, value linked to its place    | _(staging)_ Fields are a table of raw keys; the source document cannot be opened beside them (S1)                                       | None   | UX-205          |
| Export (CSV/JSON) or send on                              | No export or download text in the UI                                                                                                    | None   | UX-207          |
| "My work" queue, oldest first, with an SLA clock          | Cases list with filters (pending maker, waiting checker, resolved) and KPIs; no SLA in the UI, although the backend has an approval SLA | Part   | UX-201          |
| Batch submission (many cases at once)                     | A case takes several documents; no batch of cases in the UI                                                                             | None   | UX-202          |
| Exceptions explained in words                             | Rule results and review codes; wording to check                                                                                         | Part   | UX-206          |
| Keyboard-first review, next-case shortcut                 | _(staging)_ J/K/Enter advertised and a command palette; `j j Enter` after load did not open a case (to confirm)                         | Part   | UX-208          |
| Refused file: one line, not charged                       | Fixed today (#336): one-line error, 0 credits                                                                                           | Have   | UX-209          |
| A finished case reads as finished                         | _(staging)_ A run that ended with no review left its case "In progress"; fixed by #339 (status `completed`)                             | Have   | UX-204          |
| New case starts empty                                     | _(staging)_ The drawer pre-filled `invoice.total = 1000.00`, which went into real cases; fixed by #341                                  | Have   | UX-203          |
| Search by reference, name, date                           | Search box and status filter on cases; date filter not found                                                                            | Part   | UX-210          |
| Checker sees the difference (machine / maker / reason)    | _(staging)_ Before, after and reason next to the hash, as imagined; the Maker is shown as an id and fields as raw keys                  | Have   | UX-302          |
| Self-approval blocked and explained                       | `cases.selfApprovalBlocked`                                                                                                             | Have   | UX-303          |
| Note required to reject or return                         | `checkerNoteRequired`                                                                                                                   | Have   | UX-304          |
| Cancelled run's review closed                             | Fixed today (#334)                                                                                                                      | Have   | UX-305          |
| Decision receipt with hash                                | `decisionReceiptTitle`, `payloadHash`                                                                                                   | Have   | UX-306          |
| Fraud: risk in words, boxes on the page, zoom             | _(staging)_ Viewer with zoom, score and verdict in words on a clean file; a high-risk file not walked yet                               | Have   | UX-401–403      |
| Fraud: clear with a note / escalate to a case             | _(staging)_ Escalate and open linked case only; no "clear with a note"                                                                  | Part   | UX-404          |
| Fraud permalink                                           | `copyPermalink`                                                                                                                         | Have   | UX-405          |
| Workflow: rules in readable form                          | Rules step (24 strings)                                                                                                                 | Part   | UX-503          |
| Workflow: test on sample files before publishing          | Workbench step (`builder.workbench`)                                                                                                    | Part   | UX-504          |
| Workflow versions, rollback                               | Drafts and deploy; no version history or rollback                                                                                       | None   | UX-505          |
| Never lose a draft                                        | `saveDraft`; leave warning to check                                                                                                     | Part   | UX-506          |
| User admin: invite, reset, disable, remove, audited       | _(staging)_ Platform admin only (`clients:manage`); a client `admin` gets "Access denied" and has no team page (S1)                     | None   | UX-601–605      |
| Credits: balance, held, charged; low warning              | Balance, available, reserved and pages charged; low and none warnings; no history                                                       | Have   | UX-606          |
| Credits: burn rate, days left, cost before launch         | Not found                                                                                                                               | None   | UX-607          |
| Platform admin: requests, create client, grant, audit log | Present                                                                                                                                 | Have   | UX-701–704      |
| Client health for support (errors, queue, spend)          | Not found                                                                                                                               | None   | UX-705          |
| Audit: timeline per case, verify chain                    | Timeline tab present; every role that reads the audit trail can verify its own account's chain (C1)                                     | Have   | UX-801–802      |
| Audit: evidence pack export                               | Not found                                                                                                                               | None   | UX-803          |
| Viewer sees no action buttons                             | Actions follow Core's permissions from `/v1/platform/me`: create needs `case:write`, a checkpoint `approval:make` (C1)                  | Have   | UX-804          |
| API credentials in the UI; webhooks                       | Not in the UI (service accounts are created on the server)                                                                              | None   | UX-901          |
| Email notification (review waiting, low credits)          | Not found                                                                                                                               | None   | UX-210n         |
| French and English, locale formats                        | _(staging)_ French complete but one word ("Active" on Settings); locale number formats not yet checked                                  | Part   | UX-A10          |
| Phone layout for reading and approving                    | _(staging)_ No horizontal overflow at 390 px on 5 key pages; approving on a phone not walked                                            | Part   | UX-A20          |

## 4. Scenarios

Each scenario is checked on three axes:

- **Works:** the result is correct, and the data matches the API.
- **Clear:** a first-time user of that persona understands it without help. Count the hesitations and the wrong clicks.
- **Kind:** errors, empty, loading and slow states are handled.

The expected result is the ideal from section 2. Wherever today falls short, it is recorded as a finding.

### 4.1 Entry (P8, P9)

| ID     | Scenario                                                                                                               | Checks                                                                                                                  |
| ------ | ---------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| UX-101 | Ask for access as a stranger: fill the form, a wrong email, Turnstile, submit twice                                    | One request recorded, clear confirmation, what happens next; second submit is idempotent; rate limit message has a time |
| UX-102 | First sign-in of an invited user (one-time password, forced change)                                                    | The password rules are shown before the error; the user lands on the hub, not a blank page                              |
| UX-103 | First visit of a new client (no workflows, no cases)                                                                   | The empty states lead to the first workflow and the first case in at most 2 clicks each                                 |
| UX-104 | Deep link while signed out (`/cases/<id>?tab=audit`) → sign in → returns to the same place                             | Query string kept (spec 00 checks `/cases?new=1`; extend it to a case id and tab)                                       |
| UX-105 | Session expires while a form is half filled (shorten the token lifetime on staging, or revoke the session in Keycloak) | The user is told, and the work is not silently lost; after signing in again, the action succeeds or is clearly not done |
| UX-106 | Sign out, then use Back in the browser                                                                                 | No data shown from cache; Keycloak session ended                                                                        |
| UX-107 | A user with no role, or a disabled user                                                                                | `/unauthorized` explains why and who to contact; no loop between login and app                                          |
| UX-108 | Language switch EN ↔ FR on every page, and the choice survives sign-out                                                | No English left on French pages; no layout break with longer French strings                                             |

### 4.2 Daily processing (P1)

| ID     | Scenario                                                                                                                  | Checks                                                                                                                                                                                          |
| ------ | ------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| UX-201 | Open the app in the morning with 30 cases in several states                                                               | The first screen answers "what do I do now?"; order and counts match the API; KPIs match the filters                                                                                            |
| UX-202 | Submit 10 files as 10 cases (today one at a time: time it, count clicks)                                                  | Time per case and clicks; this is the case for batch upload                                                                                                                                     |
| UX-203 | New case drawer: external reference, several documents, choose a workflow per document, add initial fields, toggle stages | Each validation message appears beside its field; the module licence state is explained; launch disabled until valid; stays usable at 390 px                                                    |
| UX-204 | Watch a case through queued → running → waiting review → done (stub model), and one case queued behind others             | Status updates without reload; "queued" explains why and for how long; no flicker; glyph and words agree                                                                                        |
| UX-205 | Review an extraction: fields beside the document, page navigation, zoom                                                   | Can the user find where a value came from? Today's answer is recorded                                                                                                                           |
| UX-206 | A case with a failed rule and one with a low-confidence field                                                             | The reason is in words, with both numbers; the field to fix is obvious                                                                                                                          |
| UX-207 | Get the result out: copy, download, or the raw JSON toggle                                                                | Record what exists; the ideal is CSV/JSON export                                                                                                                                                |
| UX-208 | Keyboard only: open a case, override a field with a reason, submit to the checker, go to the next case                    | No mouse needed; focus visible at every step; shortcut list (`?`) matches what works                                                                                                            |
| UX-209 | Upload a locked PDF, a renamed `.exe`, a 0-byte file, a 60 MB file, and a filename with `<script>` and Arabic characters  | Refused before upload where possible, with a one-line reason; nothing charged (credits page before and after); the filename is shown escaped (the hostile-filename check left over from part 1) |
| UX-210 | Find a case by reference, then by part of a reference; filter by status; page 2; back to the list                         | Filters and page kept on Back; "no results" offers a way to clear the filters                                                                                                                   |
| UX-211 | Cancel a running case                                                                                                     | Confirmation states the consequence; status becomes cancelled; its review disappears from the checker queue (F-022 fix)                                                                         |
| UX-212 | Two tabs on the same case; act in one, then the other                                                                     | The second tab gets a clear conflict message (409) and refreshes; no double action                                                                                                              |

### 4.3 Four-eyes (P1 + P2, two browsers)

| ID     | Scenario                                                                                 | Checks                                                                         |
| ------ | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| UX-301 | The checker's queue                                                                      | Only cases waiting for a checker; none of their own; the count matches the KPI |
| UX-302 | Checker reviews a case with 2 overrides                                                  | Before, after and reason for each, next to the document; payload hash shown    |
| UX-303 | The Maker tries to approve their own case (UI and direct API from the browser)           | Blocked with the reason, in both                                               |
| UX-304 | Return to Maker without a note, then with a note; the Maker fixes and resubmits; approve | Note required; the note reaches the Maker visibly; the loop works twice        |
| UX-305 | Checker opens a case whose run was cancelled in the meantime                             | Told the review is closed; no approve button that fails                        |
| UX-306 | Two checkers approve at the same moment                                                  | One wins; the other is told who decided; receipt correct                       |
| UX-307 | Decision receipt: print or save as PDF, and open the linked audit checkpoint             | Readable on paper; times in the user's time zone                               |

### 4.4 Fraud (P3)

| ID     | Scenario                                                                                     | Checks                                                                       |
| ------ | -------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| UX-401 | New scan: drop files, optional cross-check JSON (invalid JSON, a non-object), run            | Validation in words; progress; result opens                                  |
| UX-402 | Read a high-risk result: score, severity, findings                                           | Each finding understandable without knowing PDF internals; record the jargon |
| UX-403 | Viewer: boxes on/off, zoom, pan, next page/artifact, keyboard                                | Boxes align with the page at every zoom; usable at 1280 px and on a tablet   |
| UX-404 | Escalate to a case; open the linked case; try to "clear" a false positive                    | Escalation keeps the link both ways; record that there is no clear action    |
| UX-405 | Permalink copied, opened by a colleague in the same account and by a user of another account | Same account opens it; another account gets "not found", nothing leaks       |
| UX-406 | Fraud queue filters (mode, severity) and the 120/hour limit message                          | The limit message says when it resets (F-005)                                |

### 4.5 Workflows (P4)

| ID     | Scenario                                                                      | Checks                                                                                          |
| ------ | ----------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| UX-501 | Create a workflow from the start step for a French payslip                    | Steps clear (ingestion, document source, schema, rules, workbench); progress kept between steps |
| UX-502 | Schema: 15 fields of mixed types, rename, reorder, delete, undo               | Types fit the domain (amount + currency, date); errors next to the field                        |
| UX-503 | Rules: gross − deductions = net with a tolerance; a deliberately wrong rule   | Readable for a non-developer; the error points to the rule                                      |
| UX-504 | Workbench: test on 2 sample files (stub model)                                | Shows fields and rule results; cost shown or not (record it)                                    |
| UX-505 | Publish, edit, publish again; an old case still shows the version it ran with | Versioning visible or not (record it)                                                           |
| UX-506 | Leave the editor with unsaved changes; reload; come back                      | Warning on leave; draft kept                                                                    |
| UX-507 | Workflow list: search, filter by status, empty filter result, "create first"  | As 4.2                                                                                          |
| UX-508 | A viewer and an operator open the editor URL directly                         | Read-only or refused, never a form that fails on save                                           |

### 4.6 Account (P4) and platform (P6)

| ID     | Scenario                                                                                 | Checks                                                                                |
| ------ | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| UX-601 | Invite an operator; copy the one-time password; the user signs in                        | Clear that the password is shown once; copy works; audit event                        |
| UX-602 | Change a role; disable; enable; reset password; remove                                   | Every destructive action confirmed; the list updates; audit event for each            |
| UX-603 | Remove yourself, or the last admin                                                       | Prevented with a reason                                                               |
| UX-604 | Invite with an existing email, an invalid email, or an Arabic name                       | Message in words; the name is kept as typed                                           |
| UX-605 | Client admin tries to reach `/admin` and another client's page                           | Refused, no data                                                                      |
| UX-606 | Credits page against the API (balance, held, available, pages charged) while a case runs | Numbers equal the API; "held" explained; low and none banners at the right thresholds |
| UX-607 | Launch with too few credits                                                              | Told before launch (402 in words), with how to get more; nothing half created         |
| UX-701 | Platform admin: access requests inbox, accept/decline                                    | States clear, audit                                                                   |
| UX-702 | Create a client; invite its first admin; grant credits with a note; grant twice quickly  | One grant per confirmation (idempotent), confirmation shows the amount                |
| UX-703 | Platform audit log: filter, read, "more"                                                 | Events readable by a person, not raw JSON only                                        |
| UX-704 | Admin page at 390 px                                                                     | Usable or clearly desktop-only                                                        |
| UX-705 | A client says "my files are stuck": can the platform admin see why from the UI?          | Record that there is no client-health view (queue, errors)                            |

### 4.7 Audit (P5)

| ID     | Scenario                                                      | Checks                                                                         |
| ------ | ------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| UX-801 | Case timeline: upload, run, overrides, decisions              | Complete against the API's audit events; actor names, not only ids; local time |
| UX-802 | Verify the audit chain; copy an event hash; open a checkpoint | Result in words; badge state matches                                           |
| UX-803 | Export evidence for a case                                    | Record that it is missing                                                      |
| UX-804 | As a viewer, visit every page                                 | No create, decide, invite or edit control is visible or reachable              |

### 4.8 Integration (P7)

| ID     | Scenario                                                            | Checks                                                             |
| ------ | ------------------------------------------------------------------- | ------------------------------------------------------------------ |
| UX-901 | A client developer wants credentials: where in the UI?              | Record the path today (ask Repody staff)                           |
| UX-902 | API reference reachable, examples copyable, error bodies documented | Problem Details consistent; `Retry-After` on 429/503 (F-005/F-018) |

### 4.9 Hostile (P9)

| ID     | Scenario                                                                                                                  | Checks                                                           |
| ------ | ------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| UX-H01 | Change ids in URLs to another account's case, fraud analysis, workflow or client page                                     | "Not found", same as a non-existent id, no timing or detail leak |
| UX-H02 | `<img onerror>` and RTL-override characters in the case reference, field values, override reasons, notes and invite names | Rendered as text everywhere: lists, detail, audit, toasts        |
| UX-H03 | Open the app in an iframe on another origin                                                                               | Refused (frame-ancestors / X-Frame-Options)                      |
| UX-H04 | Replay a launch or decision request from devtools                                                                         | Idempotent or refused, never double-charged or double-decided    |
| UX-H05 | Hammer the launch button, then double-click every primary action                                                          | One action per click                                             |

### 4.10 Across every page

| ID     | Check                                                                                                                                        |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------- |
| UX-A01 | axe-core on every page and every open dialog/drawer: zero serious or critical violations                                                     |
| UX-A02 | Keyboard only: every control reachable, visible focus, Escape closes dialogs and returns focus, no trap                                      |
| UX-A03 | Screen reader (NVDA on Windows): landmarks, page titles, headings, status changes announced (live region for progress and toasts)            |
| UX-A04 | 200% zoom and 320 px reflow without horizontal scroll (WCAG 1.4.10)                                                                          |
| UX-A05 | Colour: status is never shown by colour alone; contrast AA in light and dark themes                                                          |
| UX-A10 | French: every string translated; dates `09/12/2026`, numbers `1 234,56`, currency after the amount; English UK/US consistent                 |
| UX-A11 | Consistent status vocabulary across lists, detail, toasts, glyphs and the API                                                                |
| UX-A20 | Phone (390×844) and tablet: hub, cases list, case detail, checker decision, credits                                                          |
| UX-A30 | Performance: LCP < 2.5 s and INP < 200 ms on hub, cases (1,300+ cases exist on staging), case detail, fraud detail; record numbers           |
| UX-A31 | Slow network (Fast 3G) and API down (stop core-api 30 s on staging): every page shows a kind state and recovers                              |
| UX-A40 | Error pages: 404, a 500 from the API, `/unauthorized`: each offers a way back                                                                |
| UX-A50 | Command palette and shortcuts: every listed shortcut works; search finds cases and workflows                                                 |
| UX-A60 | Copy: one voice, no internal terms (`stage`, `artifact`, `pipeline`, `payload`) where a business word exists; reviewed with `design:ux-copy` |

## 5. Coverage

Pages against the personas who use them. **x** = in a scenario, **r** = must be refused or read-only.

| Page                             | P1  | P2  | P3  | P4  | P5  | P6  | P8  | P9  |
| -------------------------------- | --- | --- | --- | --- | --- | --- | --- | --- |
| `/login`, `/unauthorized`        | x   | x   | x   | x   | x   | x   | x   | x   |
| `/hub`                           | x   | x   | x   | x   | x   | x   | x   |     |
| `/cases`, new case drawer        | x   | x   |     | x   | r   |     | x   | x   |
| `/cases/[id]`                    | x   | x   | x   | x   | r   |     |     | x   |
| `/fraud`, `/fraud/[id]`          | x   |     | x   |     | r   |     |     | x   |
| `/workflows`, new, edit          | r   |     |     | x   | r   |     | x   | x   |
| `/settings`                      | x   | x   | x   | x   | x   |     |     |     |
| `/admin`, client page            | r   |     |     | r   | r   | x   |     | x   |
| Command palette, theme, language | x   | x   | x   | x   | x   | x   | x   |     |

Every module in parts 1 and 2 has a UI scenario here: Sign-in, Access requests, Accounts, Workflows,
Cases, Pipelines, IDP, Rules, Fraud, Four-Eyes, Credits, Audit and the Web app. The rest (load,
failures, recovery) stays API-level in parts 1 and 2.

## 6. Order of work

1. **Automate what is deterministic** (Playwright on the VPS, stub model):
   - 4.1, 4.2, 4.3, 4.6, 4.7 and 4.9
   - axe on every page (UX-A01)
   - performance numbers (UX-A30)
   - French completeness by scanning text nodes (UX-A10)
   - The 7 existing specs (17 tests) stay. New specs go in `e2e/tests/2x-*.spec.ts`, so they can also run against a local stack.
2. **Walk through by hand, by persona**, timing each journey and counting hesitations. Use the `design-review` skill for visual hierarchy, `design:accessibility-review` for UX-A02–A05, and `design:ux-copy` for UX-A60. Screen reader and phone checks are manual.
3. **Write up** `benchmark-reports/UX-FINDINGS.md`:
   - one row per gap, with its ID, severity and persona
   - the ideal, today, and a proposed fix
   - the gaps that need a product decision (export, batch, webhooks, notifications, client health, evidence pack) grouped for the owner rather than filed as bugs

## 7. Limits

- A test account is not a real operator: the timings and hesitations are proxies. The proper next step is
  a session with one real operator and one checker from a pilot client (5 tasks each, think-aloud).
- The stub model returns one fixed payslip. Extraction quality in the UI is judged with the real model in
  J1 only, and with the owner's real-world documents later.
- Email (invitation, notifications) is out of reach on staging unless a test inbox is configured.
