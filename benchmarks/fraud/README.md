# Fraud decision benchmark

The benchmark submits labeled documents through the Fraud API, waits for the CPU worker, and records
the production decision bands. Run it against a fresh Compose project so results can be compared
with the same policy, corpus, sample order, and prior fingerprint history. The benchmark creates
reports and evidence on its target.

## Run the smoke corpus

From the repository root with the Fraud-only stack available, run:

```bash
uv run --locked python benchmarks/fraud/make_smoke_corpus.py /tmp/repody-fraud-samples
uv run --locked python benchmarks/fraud/evaluate.py /tmp/repody-fraud-samples/manifest.json \
  --partition smoke --build "$(git rev-parse --short HEAD)"
```

On Windows, use a new directory under `$env:TEMP` and enter the deployed build ID explicitly.
For an isolated Compose project with a different web port, pass
`--api-base http://127.0.0.1:<port>/api/fraud/v1/`. The optional
`REPODY_FRAUD_BENCHMARK_TOKEN` environment variable supplies a tester token when targeting an
authenticated Fraud API directly.

The fictional smoke corpus contains supported PDF and JPEG formats, English and French invoices,
a bank statement with consistent and inconsistent balances, a payslip, and a fictional identity
specimen. The fraud labels refer to the known edits in the synthetic invoices and statement.

The first run used the `fraud-jobs-20261201` build with policy `2026.11-1f2` on an isolated CPU
Compose stack. All eight genuine specimens auto-passed. Two altered specimens were sent to
Four-Eyes and three were rejected. All 13 were scored. The manifest SHA-256 was
`7a360beb1537188de6694f7b6bc3f3e96dcad07053d531df3d53b08548cd93c6`.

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
