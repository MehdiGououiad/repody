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

Core stores the results. The [analysis ID](../services/core/src/repody_core/app/fraud_stage.py) includes the account, policy version, source artifact IDs and content hashes. Reusing the same artifacts can reproduce the ID. Uploading identical bytes as new artifacts can produce another ID. Use the original submission key to recover an unconfirmed upload.

**Which findings need human review, and what could we inspect?** The checks below answer that question. A pass cannot establish that the issuer created the document or that its contents are true. Fraud never rejects a document. Core routes flagged cases to Four-Eyes review.

| Check           | What it finds                                                                                                                                                                                                                                                                                                                                                                                                                                                            | Sends to review                                                              |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------- |
| Intake          | The file's type from its first bytes, encryption, JavaScript and attached files, page and pixel limits (below).                                                                                                                                                                                                                                                                                                                                                          | For a file the checks can't read; JavaScript and attached files are context  |
| Signatures      | A broken signature, changes after signing that the signature doesn't permit, shadow attacks, an invalid timestamp (pyHanko, no online fetching). With a trust store (`FRAUD_TRUST_STORE_PEM_PATH` — file or directory of PEM/DER roots such as DGSSI / Barid eSign), a signer outside it too (`PDF_SIG_SIGNER_NOT_TRUSTED`). Without one, a valid signature proves only that the file hasn't changed since signing, not who signed it (`PDF_SIG_UNTRUSTED_CA`, context). | Yes                                                                          |
| Edit history    | The versions saved after creation: Unicode-normalized text diffs (`PDF_REVISION_AMOUNT_ALTERED` / `PDF_REVISION_TEXT_ALTERED`) and rendered grayscale pixel diffs outside `/FT /Sig` signature widgets (`PDF_REVISION_VISUAL_ALTERED`), with bounding boxes.                                                                                                                                                                                                             | When text or rendered pixels changed; clean signature-only saves are context |
| Visual overlay  | Opaque vector shapes (`PDF_TEXT_COVERED`), opaque image patches (`PDF_IMAGE_OVER_TEXT`), and drawing annotations (`PDF_ANNOTATION_OVER_TEXT`) drawn over existing visible text on PDF pages. Transparent overlays and noisy micro-font/OCR-layer heuristics are excluded.                                                                                                                                                                                                | Yes                                                                          |
| Embedded XML    | Embedded UBL 2.1 (Morocco DGI Art. 145-IX) and UN/CEFACT CII / Factur-X XML invoices parsed safely (`defusedxml`) and cross-checked against visible PDF totals, invoice IDs, and payee IBAN/RIB (`PDF_XML_MISMATCH`).                                                                                                                                                                                                                                                    | Yes                                                                          |
| 2D Barcodes     | Offline `zxing-cpp` QR/DataMatrix/PDF417 checks: catches spoofed Moroccan official verification domains (`BARCODE_SPOOFED_OFFICIAL_DOMAIN` for DGI, CNSS, OMPIC, Wraqi, Mahakim, Barid eSign) and payment QR / ICE contradictions against visible PDF text (`BARCODE_DATA_MISMATCH`). Never fetches embedded URLs.                                                                                                                                                       | Yes                                                                          |
| ICAO 9303 MRZ   | Pure-Python mathematical 7-3-1 check-digit verification on TD1 (Moroccan CNIE) and TD3 (passport) MRZ blocks in PDF text (`MRZ_CHECKSUM_INVALID`).                                                                                                                                                                                                                                                                                                                       | Yes                                                                          |
| C2PA Provenance | Offline `c2pa-python` verification of Content Credentials on PDFs and images (missing credentials are neutral). Tampered asset hashes or invalid signatures emit `C2PA_INTEGRITY_INVALID`; a valid generative-AI disclosure emits `C2PA_AI_GENERATED_DISCLOSED` and goes to review.                                                                                                                                                                                      | Hard on integrity failure and on AI disclosure                               |
| Fonts           | Text drawn with a second subset of a font the page already embeds (`PDF_FONT_SUBSETS_MIXED`): a program that adds text to a PDF embeds its own subset. Some writers do it on genuine files too, so it shows the reviewer the text in question.                                                                                                                                                                                                                           | No, context (`low`)                                                          |
| PDF Metadata    | The editing tool (online PDF editors, Photoshop), a modification date before the creation date, an XMP edit history (stdlib parser, Expat ≥ 2.7.2).                                                                                                                                                                                                                                                                                                                      | No, context for the reviewer                                                 |
| Image Forensics | Localized orientation-normalized EXIF thumbnail contradictions (`IMAGE_EXIF_THUMBNAIL_MISMATCH`, hard) plus editing software (`IMAGE_EDITOR_METADATA`) and timestamp skew (`IMAGE_TIMESTAMP_PARADOX`) as context on PNG/JPEG/TIFF/WebP uploads.                                                                                                                                                                                                                          | Hard on thumbnail mismatch                                                   |

A linearized ("Fast Web View") PDF counts as one version. An image (a photo or a scan) gets a page preview and EXIF/metadata checks, and the notice `IMAGE_METADATA_ONLY`: no check reads its pixels. The notice sets `incomplete_page_coverage` but does not send the image to review, as for a scan inside a PDF. A pipeline that needs a person on every photo adds a `four_eyes_gate` stage. A PDF longer than `FRAUD_MAX_PAGES` has its first pages compared, is marked "not fully inspected" and goes to review.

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

Core sends a separate inspection request for each source artifact, even when two files have identical bytes. In [one pipeline run](../services/core/src/repody_core/app/pipelines.py), later Fraud stages reuse the first inspection and its document type. A post-verification that reuses a pre-check does not independently compare extracted or corrected fields with the file.

Business checks on the extracted data (totals, VAT, dates, the same name or IBAN across documents) are evaluated by `packages/repody-rules` in Core Spine, not Fraud.

[Fraud service](../services/fraud/src/repody_fraud/app/service.py) · [Review rule](../services/fraud/src/repody_fraud/app/scoring.py) · [pyHanko signature status](https://docs.pyhanko.eu/en/latest/lib-guide/validation/status.html)

## How to read a result

- `requires_four_eyes` and `decision_band` (`auto_pass` or `four_eyes_review`) say whether a person must look.
- Core opens a Four-Eyes gate when any Fraud stage needs review. A pre-check is reviewed before the extraction runs, and a post-verify that returns the same analysis is not reviewed twice.
- `risk_score` and `severity` are those of the worst finding: context findings are `low`, an edit between versions is `high`, a broken signature is `critical`.
- Each finding keeps its evidence (`evidence_data`), and `score_breakdown.review_codes` lists the codes that sent the document to review. `policy_version` names the rule set.

The numeric score is a [fixed mapping from severity](../services/fraud/src/repody_fraud/app/scoring.py), not a probability of fraud. An incomplete inspection can require review even without evidence of tampering.

## Evaluating changes

Use the [decision benchmark](../benchmarks/fraud/README.md) to measure coverage, missed alterations and review workload on authorized documents. The [Document Trust proposal](./architecture/DOCUMENT-TRUST.md) describes candidate checks and the evidence required before deployment.
