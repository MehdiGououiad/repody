# Fraud Shield

## What runs today

Fraud Shield runs as a standalone scan API and workspace, as a pre-check before IDP, or as a post-verification stage that receives fields extracted by IDP. A Case carries source document references and digests. Core schedules the stages in order and opens an approval when a Fraud result requires Four-Eyes.

| Step                  | What it checks                                                                                                                                                                                                                                                 |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Intake                | Reads approved object-store buckets, verifies the Case document's SHA-256, normalizes PDF and image pages, applies page and pixel limits, and saves previews.                                                                                                  |
| Pre-check             | Analyzes PDF signatures and revisions, metadata and fonts, embedded images, visible text versus OCR, and Content Credentials. It searches stored visual fingerprints for related documents. Strong integrity evidence can stop the pipeline before extraction. |
| Post-verification     | Checks extracted fields for inconsistencies in invoice math, bank balances, dates, identifier checksums, and related documents. It also runs classical visual checks such as repeated regions and compression artifacts.                                       |
| Evidence and decision | Records findings and their supporting details, previews, applicable regions and score breakdown. Core routes cases that need review to an independent maker and checker.                                                                                       |

The CPU worker handles both stages. Optional ONNX models add visual tampering, generated-image, or identity-document signals when compatible weights and a model manifest are installed. A GPU worker can take post-verification work if enabled. The visual explanation service is also optional. The CPU Compose path requires neither GPU Fraud workers nor a remote explainer. IDP extraction uses a separate model endpoint. [Fraud service](../services/fraud/src/repody_fraud/app/service.py) · [Worker configuration](../deploy/compose.modules.yaml)

IDP sends document type, second-read state, and the names of unconfirmed fields alongside the
extracted values. A case can supply an explicit BCP-47 `document_locale` in its `input_payload`,
and standalone scans accept an optional `locale` form hint. Post-verification uses a supported type
shared by all extracted documents unless a stage explicitly selects `document_type`; mixed,
unknown, and older outputs keep the generic policy while still applying per-document semantic
checks. Locale supplies regional date ordering (MDY for `US`, DMY otherwise) and fallback country
hints for statutory VAT, bank holiday, and phone checks when extracted fields omit a country.
Tier-2 semantic hard signals that depend on an unconfirmed field or a failed second read are
downgraded to corroborating findings so OCR disagreement routes to Four-Eyes review instead of
auto-rejection. Document context metadata (without field values) is persisted in `score_breakdown`.

## How to read a result

The 0–100 score is a policy score. It combines corroborating signals by family, caps repeated signals from the same family, and gives additional weight to findings that align in the same region. Weak context such as common PDF processing metadata carries limited weight. The output is auto-pass, Four-Eyes review, or short-circuit rejection. The default policy requires a hard signal before it can short-circuit; document profiles have different review thresholds. An auto-pass result means the checks produced no signal strong enough to escalate under that policy. [Scoring](../services/fraud/src/repody_fraud/app/scoring.py) · [Policy defaults](../services/fraud/src/repody_fraud/schemas/policy.py)

- **PDF signatures.** pyHanko checks covered bytes, signature validity, permitted post-signing changes, timestamps, and trust separately. An unsupported or unreadable signature check is recorded as incomplete. Signature integrity failures can carry hard evidence. The detector supports a local trust store and keeps online fetching off. Test approved trust anchors, legitimate incremental updates, and long-term validation material with the intended customers before enabling hard rejection. [pyHanko signature status](https://docs.pyhanko.eu/en/latest/lib-guide/validation/status.html)
- **Content Credentials.** Fraud uses the official Python SDK with remote manifest and OCSP fetches disabled. A mismatch reported for the active manifest can carry hard evidence. Ingredient failures, unscoped failures, trust failures, and routine edits provide context. A trusted declaration of AI generation can corroborate a finding. It describes provenance and stands separately from any business judgment about the document. [C2PA specification](https://spec.c2pa.org/specifications/specifications/2.5/specs/C2PA_Specification.html) · [C2PA Python SDK settings](https://github.com/contentauth/c2pa-python/blob/main/docs/context-settings.md)
- **Visual and fingerprint checks.** A matching layout across submissions and narrow within-page repeats are contextual evidence. Copy-move matches can corroborate tampering when connected keypoints span a two-dimensional region at both locations. The database uses pgvector Hamming distance for binary fingerprints. ONNX execution providers determine the available acceleration for optional models. [OpenCV shape descriptors](https://docs.opencv.org/4.x/d3/dc0/group__imgproc__shape.html) · [pgvector documentation](https://github.com/pgvector/pgvector#querying) · [ONNX Runtime execution providers](https://onnxruntime.ai/docs/execution-providers/)

## What the smoke tests establish

The local Compose run verified a real upload, IDP extraction, Fraud post-verification, and an independent checker. Fraud-only Compose also found seeded invoice arithmetic and IBAN inconsistencies on CPU. The earlier fixture run corrected a false alert on the fictional PDF bank statement. A sample printed invoice still went to review on a copy-move finding. These fixture results identify cases to investigate and provide a workflow regression check. Accuracy, CPU load capacity and physical GPU throughput still need measurement. [Compose smoke test](../e2e/helpers/compose_mode_check.py)

## Next phases

The [Fraud decision benchmark](../benchmarks/fraud/README.md) measures decision outcomes through
the standalone API. It includes a labeled smoke corpus and accepts private calibration and
held-out corpora.

1. **Establish ground truth.** Build a labeled corpus of invoices, statements, payslips and identity-document specimens. Include benign scans, re-exports, signatures, stamps, repeating layouts and hard cases. Pair altered specimens with known clean originals and split by template or issuer so related examples stay in the same partition.
2. **Measure and calibrate.** Report false reviews and false hard rejections separately for clean documents, and recall by alteration type. Review the copy-move sample alongside paired controls. Track the proportion of files each detector could evaluate and record why it skipped any others. Tune on the calibration partition and use the held-out partition once for the release decision.
3. **Verify the workflow and resource budget.** Run the held-out checks on the intended CPU host with realistic document sizes and concurrency. Measure latency percentiles, peak memory and reviewer workload. Validate optional ONNX weights and GPU throughput separately when a deployment needs them. Carry explicit document policy selection into pipelines where a product workflow needs a specific profile.
4. **Pilot in staging.** Confirm account scope, checker permissions, evidence access and the database upgrade against an existing IDP installation. Start with reviewer-assisted decisions and use the agreed benchmark results before enabling automatic rejection for customers.
