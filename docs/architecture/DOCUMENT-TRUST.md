# Document Trust

**Proposal for Fraud Shield, 14 December 2026.** [Current behavior](../FRAUD.md) remains in effect.
This proposal changes no thresholds, APIs, models or deployment settings.

## Decision to make

Keep the stateless file inspector. Separate what a check establishes, how much it covered and
whether a reviewer needs to act. Verify individual claims when the evidence permits it. A genuine
signature can protect an invoice containing a false claim. A plausible scan may contain no usable
evidence of who issued it.

Start with one question a customer can verify. For an invoice with a changed total, can the
reviewer find the exact amount, see why it is suspect and distinguish it from an unreadable page?
Use the same contract for dates, names and identifiers on other document types.

## Why prioritize evidence quality

Two historical runs on build `df522876`, policy `2026.12-fonts-v1`, contain 100 original and
100 altered PDF-edit-forgery-100 files. Matching the scored originals from the second run to
the altered copies from the first by sample ID gave these decisions.

| Original | Altered copy | Pairs |
| -------- | ------------ | ----: |
| Review   | Review       |    68 |
| Pass     | Review       |    16 |
| Pass     | Pass         |    14 |
| Review   | Pass         |     2 |

Only 16 pairs moved from pass to review. Hidden text appeared on 62 originals and 60 altered
copies. Coverage warnings appeared on 34 of each. Counting every review as a detected forgery
would reward an inspector for failing to read a file. The first run left 99 originals unscored.
These are historical observations from separate runs, not current production accuracy. Reproduce
the comparison in one run before changing policy. Keep raw evidence outside source control.

## Responsibilities and execution

Keep [Core ownership](../adr/002-core-owns-api-and-data.md). No additional always-on service is required.

1. **Core accepts the submission.** Authorize the tenant and issue a durable run reference.
   Recover lost replies with the same submission key. Never use file similarity as authorization.
2. **Fraud inspects immutable sources.** Run bounded CPU checks in isolated processes. Preserve
   signature coverage, changed revisions and page locations. Mark unsupported, skipped, timed-out
   or failed checks explicitly. A standalone scan must work without IDP.
3. **IDP extracts only when requested.** Reuse the committed field values, source coordinates and
   page references. Keep original values separate from human corrections. Do not pay for OCR twice.
4. **Core checks claims.** Use existing rules for arithmetic, identifier checks and agreements
   across documents. A valid checksum establishes format only. Compare with a trusted issuer record
   when the customer has authorized access. Keep lookups tenant-scoped and record their freshness.
   Never follow an arbitrary URL embedded in a document.
5. **Core decides and records.** A single policy combines evidence and routes independent review.
   A reused file inspection should show its source and timestamp. A later check must name the
   new evidence it compared. A field correction reruns affected rules without rescanning the file.
   Preserve both outcomes and the reviewer's decision.

Use regular Hatchet child tasks for storage, rules, external calls and inference. Keep the
[durable workflow](https://docs.hatchet.run/v1/durable-execution) deterministic. Return bounded
references for large artifacts. On redelivery, reuse the committed result for the same tenant,
source, check version and relevant inputs. A changed model, trust policy or input requires a new
evaluation. Record an uncertain external outcome before scheduling another paid attempt.

## What a reviewer should see

Show the field and page, observed and expected values, the source of the comparison, the check
version and a link to authorized evidence. Include page coverage and inspection time. Distinguish
the following dimensions even when several apply to one document.

| Dimension | Example                                   | Treatment                                                                                   |
| --------- | ----------------------------------------- | ------------------------------------------------------------------------------------------- |
| Integrity | The signed bytes fail validation          | Show the affected revision and escalate. Distinguish invalid signatures from unknown trust. |
| Claim     | The issuer confirms the invoice total     | Mark only that claim verified, with source and time.                                        |
| Anomaly   | An amount changed between saved revisions | Show both values and the location. A legitimate correction is possible.                     |
| Coverage  | Pages 4 to 7 were unavailable             | Mark the comparison inconclusive and route according to required coverage.                  |
| Action    | The reviewer requests a clearer original  | Preserve the request and response separately from the evidence.                             |

Use “No anomalies found in the completed checks” for a clear result without independent proof.
Do not show a fraud percentage until calibrated against representative prevalence. Keep weak
signals such as editor names, hidden OCR text and font subsets visible during evaluation.
Measure each signal's incremental benefit before changing whether it triggers review.

## Tools and admission criteria

| Candidate                                                                                                                                                                                                             | Use                                                                                                                          | Condition                                                                                                                                                                                                       |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [pyHanko](https://docs.pyhanko.eu/en/stable/api-docs/pyhanko.sign.validation.html), [pikepdf](https://pikepdf.readthedocs.io/), [PDFium](https://pypdfium2.readthedocs.io/), [Pillow](https://pillow.readthedocs.io/) | Keep signature validation, PDF structure, rendering and metadata on CPU.                                                     | Test trusted and unknown signers, permitted incremental changes, genuine OCR layers and malformed inputs.                                                                                                       |
| [python-stdnum](https://arthurdejong.org/python-stdnum/)                                                                                                                                                              | Reuse through [Core rules](../../packages/repody-rules/src/repody_rules/values.py).                                          | Preserve locale and identifier scheme. Never treat a format match as issuer verification.                                                                                                                       |
| [C2PA Python](https://github.com/contentauth/c2pa-python)                                                                                                                                                             | Pilot signed provenance claims offline.                                                                                      | Verify [format support](https://github.com/contentauth/c2pa-rs/blob/main/docs/supported-formats.md) in the shipped binary, including the PDF feature. Disable remote fetching. Missing credentials are neutral. |
| [ZXing-C++](https://github.com/zxing-cpp/zxing-cpp)                                                                                                                                                                   | Decode barcodes locally for issuers with a documented verification protocol.                                                 | Validate signatures or compare with an authorized issuer source. A copied code can still decode.                                                                                                                |
| [scikit-learn](https://scikit-learn.org/stable/modules/cross_validation.html)                                                                                                                                         | Offline grouped evaluation and [threshold selection](https://scikit-learn.org/stable/modules/classification_threshold.html). | Keep evaluation dependencies out of the worker image. Freeze thresholds before final testing.                                                                                                                   |
| [ONNX Runtime](https://onnxruntime.ai/docs/performance/tune-performance/threading.html)                                                                                                                               | Test compact visual models on CPU first.                                                                                     | Check export parity, bound threads per slot and measure aggregate memory. Consider Modal only if CPU misses the agreed budget.                                                                                  |

Check upstream releases, advisories, licenses, transitive native components and Linux wheel support
when admitting a dependency. Test it inside the resource limits used by the worker. Keep optional
models off by default. Send no customer data to an external provider without approval.

## Visual model experiment

Use original and altered pages matched by source. Compare the CPU baseline with a compact model
that predicts both page-level suspicion and a region mask. [DocTwin](https://arxiv.org/abs/2612.17277)
is a recent preprint. Its [EfficientNet-B0 implementation](https://github.com/UCSB-AI/DocTwin/blob/main/train/model.py)
is a candidate for reproduction. Its code license does not grant rights to the underlying datasets.
Evaluate only approved data and weights. Exclude [TruFor](https://github.com/grip-unina/TruFor/blob/main/TruFor_train_test/LICENSE.txt)
and the [DocTamper](https://github.com/qcf-568/DocTamper) and [DanceText](https://github.com/qcf-568/DanceText)
datasets from commercial use unless separately licensed.

[AIForge-Doc](https://arxiv.org/abs/2602.20569) motivates testing generated field edits separately
from ordinary edits. [DocForge-Bench](https://arxiv.org/abs/2603.01433) shows why a published pixel
threshold may fail on a new corpus. [GenText-Forensics](https://arxiv.org/abs/2609.38391) illustrates
how localization can support an explanation. A language model may summarize cited observations.
It cannot supply missing evidence or decide authenticity by itself.

## Delivery order and release gates

1. **Reproduce the baseline.** Use the [existing runner](../../benchmarks/fraud/README.md). Include
   genuine digital files, legitimate changes, OCR PDFs, camera photos, scans, regenerated pages and
   AI-edited fields. Keep originals and variants together. Hold out issuers, templates and generators.
   Record build, manifest hash, policy and model versions. Report all unscored cases.
2. **Fix the review contract.** Separate coverage from anomalies, expose inspection reuse and test
   conflicting document types, corrected fields, replay, access boundaries and independent approval.
3. **Add one check at a time.** Start with material field comparisons and a supported issuer.
   Evaluate provenance and visual localization independently. Compare against the same baseline
   at the same review capacity. Sample apparently clear files as well as escalations.
4. **Measure before enabling.** Report missed alterations, genuine review rate, review precision at
   expected prevalence, localization quality and coverage by document type, language and capture
   method. Give uncertainty by independent source group. Measure p95 latency, peak RSS, queue delay
   and cost per page under concurrency, cancellation and retry.
5. **Run in shadow mode.** Keep decisions unchanged until the owner sets acceptable miss rates,
   review capacity, retention and cost limits. Require a held-out improvement without exceeding
   those limits. Roll back to the prior policy if drift or operational regressions appear.

No automatic rejection, cross-tenant matching or new GPU deployment is proposed.
