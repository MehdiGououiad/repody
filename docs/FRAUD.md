# Fraud Shield

## Hourly scan limit

Core admits up to 120 runs per account in a rolling hour by default. Set
`REPODY_CORE_FRAUD_SCANS_PER_HOUR` to change the limit or use `0` to disable it.
Standalone scans and case pipelines with fraud stages share the same allowance.
Each admitted run counts once, regardless of file count or number of fraud stages.
Platform administrators bypass the check.

When the limit is reached, Core returns HTTP 429 with a `Retry-After` header in seconds.
If document storage is temporarily unavailable during submission, Core returns HTTP 503.
Wait for the number of seconds in `Retry-After`, then resend the same files and options
with the original `Idempotency-Key`. A scan already accepted with HTTP 202 should be
tracked through its status endpoint.
Wait that long before trying again. Another submission can take the next available slot.
Repeating a standalone scan with its original `Idempotency-Key` and the same inputs
returns the existing job even when the account is at its limit. See the
[submission retry rules](./LIFECYCLES.md#submission-retries).

## What runs today

Fraud Shield is a stateless Hatchet worker pool (`pool=fraud`, no HTTP API, zero DB credentials) orchestrated by Core ([ADR 002](./adr/002-core-owns-api-and-data.md)). Core exposes the Fraud routes (`/v1/fraud/scans`, `/v1/fraud/analyses`) and schedules per-file inspection via one Hatchet task (`fraud.inspect_file.v1`) across standalone scans, pre-checks before IDP, and post-verifications after IDP (reusing the pre-check's analysis when the pipeline already ran one).

Fraud keeps no state ([ADR 002](./adr/002-core-owns-api-and-data.md)): Core stores every result. A scan's analysis id comes from the files it read and the check version, so scanning the same files again (a retry, or the post-verify after a pre-check) gives the same id and Core reviews it once.

Fraud answers one question: **is this file genuine and unmodified?** Each file first passes intake, then the PDF or image detectors below run in isolation. It never rejects a document. It decides only whether a person should look, and Core routes those cases to Four-Eyes review.

| Check          | What it finds                                                                                                                                                                                                                                                                                                                                                                                           | Sends to review                                                             |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| Intake         | The file's type from its first bytes, encryption, JavaScript and attached files, page and pixel limits (below).                                                                                                                                                                                                                                                                                         | For a file the checks can't read; JavaScript and attached files are context |
| Signatures     | A broken signature, changes after signing that the signature doesn't permit, shadow attacks, an invalid timestamp (pyHanko, no online fetching). With a trust store (`FRAUD_TRUST_STORE_PEM_PATH`), a signer outside it too (`PDF_SIG_SIGNER_NOT_TRUSTED`). Without one, a valid signature proves only that the file hasn't changed since signing, not who signed it (`PDF_SIG_UNTRUSTED_CA`, context). | Yes                                                                         |
| Edit history   | The versions saved after creation, and the text each one changed (before and after, with its position on the page).                                                                                                                                                                                                                                                                                     | When text changed; a save that only adds a signature is context             |
| Visual overlay | Whiteout patches covering existing text (`PDF_TEXT_COVERED`), annotations drawn over text (`PDF_ANNOTATION_OVER_TEXT`) and hidden/invisible text layers (`PDF_HIDDEN_TEXT`) on PDF pages.                                                                                                                                                                                                               | Yes                                                                         |
| Fonts          | Text drawn with a second subset of a font the page already embeds (`PDF_FONT_SUBSETS_MIXED`): a program that adds text to a PDF embeds its own subset. Some writers do it on genuine files too, so it shows the reviewer the text in question.                                                                                                                                                          | No, context (`low`)                                                         |
| PDF Metadata   | The editing tool (online PDF editors, Photoshop), a modification date before the creation date, an XMP edit history (stdlib parser, Expat ≥ 2.7.2).                                                                                                                                                                                                                                                     | No, context for the reviewer                                                |
| Image Metadata | Editing software traces (`IMAGE_EDITOR_METADATA`) and EXIF timestamp paradoxes (`IMAGE_TIMESTAMP_PARADOX`) on PNG/JPEG/TIFF/WebP uploads.                                                                                                                                                                                                                                                               | Context + `incomplete_page_coverage` (images always go to Four-Eyes review) |

A linearized ("Fast Web View") PDF counts as one version. An image (a photo or a scan) gets a page preview and EXIF/metadata checks, and is marked "not fully inspected" (`incomplete_page_coverage`) so it goes to review. A PDF longer than `FRAUD_MAX_PAGES` has its first pages compared and is marked the same way.

### Untrusted files

Every file is untrusted. Intake ([`detectors/intake.py`](../services/fraud/src/repody_fraud/detectors/intake.py)) runs first and sets these codes:

| Code                    | When                                                                                                                                                           | Sends to review     |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------- |
| `FILE_TYPE_NOT_ALLOWED` | The first bytes are not a PDF, PNG, JPEG, TIFF or WebP (the declared MIME type is ignored). A PDF must start with its header. The file is not read.            | Yes                 |
| `FILE_ENCRYPTED`        | The PDF is encrypted. With a password to open, nothing else runs. Without one (permission restrictions only), the checks run but signatures can't be verified. | Yes                 |
| `FILE_LIMIT_EXCEEDED`   | Over 200 pages, an image over 40 MP, or reading the file went over the memory, CPU or wall-clock limit. The file is not inspected.                             | Yes                 |
| `FILE_UNREADABLE`       | The page renderer can't open the file, or the file crashed the child process that reads it.                                                                    | Yes                 |
| `PDF_JAVASCRIPT`        | The PDF has JavaScript actions. Genuine fillable forms have them; they are never run.                                                                          | No, context (`low`) |
| `PDF_EMBEDDED_FILES`    | The PDF carries attached files (a Factur-X invoice's XML, for example). They are not inspected.                                                                | No, context (`low`) |

A document with any of the first four codes is also marked `incomplete_page_coverage`. Bank statements restricted with a permissions password go to review too: an encrypted signed PDF hides its signature from the check, so it can't pass on its own. Once genuine documents are measured, this rule may narrow.

All the parsing of one file (intake, previews, checks) runs in its own child process ([`app/sandbox.py`](../services/fraud/src/repody_fraud/app/sandbox.py)) with a virtual address-space ceiling (`FRAUD_SANDBOX_MEMORY_MB`, 4096 MiB), a true resident RSS watchdog (`FRAUD_SANDBOX_RSS_MB`, 768 MiB on VPS / 640 MiB on 2 GiB K8s pods via `/proc/{pid}/statm`), a CPU-time limit (`FRAUD_SANDBOX_CPU_SECONDS`, 60 s), and a wall-clock kill (twice the CPU limit plus 5 s). A hostile file kills its child, not the worker: the file goes to review and the task carries on. A fresh child per file, forked from a fork server that has imported the parsers once, so a crash can't affect another file and container RSS stays bounded (`250 + concurrency * child_rss + 256`). Limits are enforced on Linux only.

Each file is inspected by a single stateless Hatchet task (`fraud.inspect_file.v1`, 3-minute timeout), fanned out in parallel by Core Spine (`aio_run_many`) and deduplicated by `(account_id, sha256, policy_version)`.

Business checks on the extracted data (totals, VAT, dates, the same name or IBAN across documents) are evaluated by `packages/repody-rules` in Core Spine, not Fraud.

[Fraud service](../services/fraud/src/repody_fraud/app/service.py) · [Review rule](../services/fraud/src/repody_fraud/app/scoring.py) · [pyHanko signature status](https://docs.pyhanko.eu/en/latest/lib-guide/validation/status.html)

## How to read a result

- `requires_four_eyes` and `decision_band` (`auto_pass` or `four_eyes_review`) say whether a person must look.
- Core opens a Four-Eyes gate when any Fraud stage needs review. A pre-check is reviewed before the extraction runs, and a post-verify that returns the same analysis is not reviewed twice.
- `risk_score` and `severity` are those of the worst finding: context findings are `low`, an edit between versions is `high`, a broken signature is `critical`.
- Each finding keeps its evidence (`evidence_data`), and `score_breakdown.review_codes` lists the codes that sent the document to review. `policy_version` names the rule set.

## Adding checks back

The checks were cut to these three on 3 December 2026 until accuracy on genuine documents is measured. Earlier detectors (fonts, embedded images, OCR overlays, C2PA, visual copy-move and ELA, template reuse, check digits, arithmetic) are in git history before that date. Add one back only after measuring it:

1. **Collect genuine documents:** 100–200 per document type from real clients, plus paired altered copies. The [Fraud decision benchmark](../benchmarks/fraud/README.md) runs a corpus through Core's Fraud API.
2. **Measure each check alone:** false reviews on genuine documents and recall by alteration type.
3. **Next candidates:** issuer fingerprints (the producer, fonts and structure each issuer normally uses), C2PA "generated by AI" claims, then a pixel-tamper model calibrated on your own documents.
