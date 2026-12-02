# Fraud decision benchmark

The benchmark submits labeled documents through the Core Fraud API, waits for the Fraud CPU worker, and records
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
`--api-base http://127.0.0.1:<port>/api/core/v1/fraud/`. The optional
`REPODY_FRAUD_BENCHMARK_TOKEN` environment variable supplies a tester token when targeting an
authenticated Core API directly.

The fictional smoke corpus contains supported PDF and JPEG formats, UK/US English and French
invoices (including ambiguous US `MM/DD/YYYY` dates), a bank statement with consistent and
inconsistent balances, a payslip, and a fictional identity specimen. The runner forwards each
sample's `document_type` and `locale` to the Fraud API. The fraud labels refer to the known edits
in the synthetic invoices and statement.

The baseline run on `fraud-context-v2` with policy `2026.11-1f2` on an isolated CPU Compose stack
scored all 14 specimens: all nine genuine specimens auto-passed (including `inv-us-digital` with
`en-US` dates), two altered specimens went to Four-Eyes, and three were rejected. The manifest
SHA-256 was `d8090b39fa1235f05e3e279b96ff406797a6d9571dc3990741e02ffa027057c3`.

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
