# Fraud decision benchmark

The benchmark submits labeled documents through the Core Fraud API, waits for the Fraud CPU worker, and records
the decision band of each initial report, including reports pending Four-Eyes review. Run it
against a fresh Compose project with the same build and corpus for each comparison. The benchmark
creates reports, review tasks for flagged documents, and evidence on its target.

## Run the smoke corpus

From the repository root with the Fraud-only stack available, run:

```bash
uv run --locked python benchmarks/fraud/make_smoke_corpus.py /tmp/repody-fraud-samples
uv run --locked python benchmarks/fraud/evaluate.py /tmp/repody-fraud-samples/manifest.json \
  --partition smoke --build "$(git rev-parse --short HEAD)"
```

On Windows, use a new directory under `$env:TEMP` and enter the deployed build ID explicitly.
For an isolated Compose project with a different web port, pass
`--api-base http://127.0.0.1:<port>/api/core/v1/fraud/`. The optional
`REPODY_FRAUD_BENCHMARK_TOKEN` environment variable supplies a tester token when targeting an
authenticated Core API directly.

The fictional smoke corpus contains 12 repeatable file-forensic specimens (4 genuine and 8
tampered/anomalous): clean digital, linearized, and signed PDFs; a clean JPEG scan; single-revision
vector whiteout (`PDF_TEXT_COVERED`); incremental amount edits including edits hidden behind 10
dummy saves (`PDF_REVISION_AMOUNT_ALTERED`); post-signing modifications
(`PDF_SIG_MODIFIED_AFTER_SIGNING`); AcroForm value-vs-appearance shadow attacks
(`PDF_SIG_SHADOW_ATTACK`); opaque image patches over text (`PDF_IMAGE_OVER_TEXT`); an image saved by a pixel editor
(`IMAGE_PIXEL_EDITOR`, with `IMAGE_TIMESTAMP_PARADOX` as context); and an amount drawn with a second subset of the
page's font (`PDF_FONT_SUBSETS_MIXED`, context only: it does not route the file to review, so the
decision benchmark counts it as fraud passed without review).

Use these specimens to verify per-code recall and report paths. Fraud Shield never auto-rejects a
document; flagged files go to Four-Eyes review. Use the held-out corpus below to
estimate production error rates.

## Evaluate a held-out corpus

Use documents that the evaluation team is authorized to handle. Store the manifest and documents
outside the repository. Assign pseudonymous IDs. Each sample has an `id`, a relative `path`,
a `label` of `genuine` or `fraud`, a `group` for the issuer or template family, and a `partition`
of `calibration` or `holdout`. Record the `document_type`, `locale`, `variant` and optional
`extracted_data` fields as in the generated manifest. Keep original documents and their
modified or degraded versions in the same group. Label AI-generated specimens by their intended
use and record AI generation separately as a variant. Freeze the held-out corpus before tuning.

Pass `--partition calibration` for tuning and `--partition holdout` for the final comparison.
The runner validates that groups and exact duplicate files stay in one partition.

The JSON output includes unscored cases, counts and denominators, and slices by document type,
locale, and variant. It records genuine documents sent to review, genuine documents rejected,
fraud missed by auto-pass, escalation precision, and Four-Eyes workload. A missing denominator
produces a null rate. Unscored cases reduce coverage and make the command return a nonzero exit
code. Use approved real documents and report uncertainty by independent issuer or template group
before using these metrics to set a production threshold.

[NIST evaluation playbook](https://airc.nist.gov/airmf-resources/playbook/measure/) ·
[Classification metrics](https://scikit-learn.org/stable/modules/model_evaluation.html) ·
[Grouped validation](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.GroupShuffleSplit.html)
