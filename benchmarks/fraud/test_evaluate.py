"""Unit tests for the Fraud decision benchmark runner and file-forensic smoke corpus."""

from __future__ import annotations

import hashlib
import importlib.util
import mimetypes
from pathlib import Path
from typing import Any

import httpx
import pytest

from repody_common.contracts import ArtifactRef
from repody_fraud.app.service import inspect_file
from repody_fraud.schemas.analyses import FileInspection

_BENCH_DIR = Path(__file__).resolve().parent


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, _BENCH_DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


evaluate_mod = _load("evaluate")
smoke_mod = _load("make_smoke_corpus")


def _sample(**overrides: Any) -> Any:
    base: dict[str, Any] = {
        "id": "s1",
        "path": "a.pdf",
        "label": "genuine",
        "group": "g1",
        "document_type": "invoice",
        "locale": "en-GB",
        "variant": "digital",
        "partition": "calibration",
    }
    base.update(overrides)
    return evaluate_mod.Sample(**base)


def test_scan_reads_the_report_while_review_is_pending(tmp_path: Path) -> None:
    (tmp_path / "a.pdf").write_bytes(b"sample")

    cancelled: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/cancel"):
            cancelled.append(request.url.path)
            return httpx.Response(200, json={"id": "scan-1", "status": "cancelled"})
        if request.method == "POST":
            return httpx.Response(202, json={"id": "scan-1", "status": "queued"})
        if request.url.path.endswith("/scans/scan-1"):
            return httpx.Response(
                200,
                json={"id": "scan-1", "status": "waiting_approval", "analysis_id": "report-1"},
            )
        assert request.url.path.endswith("/analyses/report-1")
        return httpx.Response(
            200,
            json={
                "id": "report-1",
                "decision_band": "four_eyes_review",
                "risk_score": 60,
                "policy_version": "fixture",
            },
        )

    with httpx.Client(
        base_url="http://test/v1/fraud/", transport=httpx.MockTransport(respond)
    ) as client:
        report = evaluate_mod.scan(client, tmp_path, _sample(), "fixture", 2)
    assert report.decision_band == "four_eyes_review"
    # the pending review is closed so it does not hold one of the account's pipeline slots
    assert cancelled == ["/v1/pipelines/scan-1/cancel"]


def test_smoke_corpus_is_deterministic_passes_validation_and_hits_expected_codes(
    tmp_path: Path,
) -> None:
    first_dir = tmp_path / "run1"
    second_dir = tmp_path / "run2"
    manifest_a = smoke_mod.generate(first_dir)
    manifest_b = smoke_mod.generate(second_dir)

    raw_a = manifest_a.read_bytes()
    assert raw_a == manifest_b.read_bytes()

    corpus = evaluate_mod.Corpus.model_validate_json(raw_a)
    corpus.validate_partitions(first_dir)
    labels = {sample.label for sample in corpus.samples}
    assert labels == {"genuine", "fraud"}
    assert len(corpus.samples) == 12

    # Verify per-code recall directly against repody_fraud's real file-forensic detectors.
    for sample in corpus.samples:
        path = first_dir / sample.path
        data = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        ref = ArtifactRef(
            artifact_id=f"art-{sample.id}",
            module="core",
            kind="source_document",
            storage_key=f"smoke/{sample.path}",
            sha256=hashlib.sha256(data).hexdigest(),
            mime_type=mime,
            byte_size=len(data),
        )
        result = FileInspection.model_validate(
            inspect_file(ref, data, max_pages=10, trust_store=None)
        )
        observed_codes = {finding.code for finding in result.findings}
        expected = set(sample.expected_codes)
        assert expected <= observed_codes, (
            f"Specimen {sample.id} missed expected codes {expected - observed_codes}; "
            f"got {observed_codes}"
        )
        if sample.label == "genuine" and not expected:
            assert observed_codes == set(), (
                f"Clean genuine specimen {sample.id} produced unexpected findings: {observed_codes}"
            )


def test_validate_partitions_rejects_duplicate_ids_and_cross_partition_leakage(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 sample-a")
    (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4 sample-b")
    (tmp_path / "a_copy.pdf").write_bytes(b"%PDF-1.4 sample-a")

    with pytest.raises(ValueError, match="Duplicate sample ID"):
        evaluate_mod.Corpus(
            samples=[
                _sample(id="dup", path="a.pdf", group="g1", partition="calibration"),
                _sample(id="dup", path="b.pdf", group="g2", partition="holdout"),
            ]
        ).validate_partitions(tmp_path)

    with pytest.raises(ValueError, match="more than one partition"):
        evaluate_mod.Corpus(
            samples=[
                _sample(id="s1", path="a.pdf", group="shared", partition="calibration"),
                _sample(id="s2", path="b.pdf", group="shared", partition="holdout"),
            ]
        ).validate_partitions(tmp_path)

    with pytest.raises(ValueError, match="duplicates bytes"):
        evaluate_mod.Corpus(
            samples=[
                _sample(id="s1", path="a.pdf", group="g1", partition="calibration"),
                _sample(id="s2", path="a_copy.pdf", group="g2", partition="holdout"),
            ]
        ).validate_partitions(tmp_path)


def test_sample_path_rejects_traversal_even_with_unresolved_root(tmp_path: Path) -> None:
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(b"secret")

    unresolved_root = corpus_dir / "."
    with pytest.raises(ValueError, match="inside the corpus directory"):
        evaluate_mod.sample_path(unresolved_root, _sample(path="../secret.pdf"))


def test_summarize_preserves_unscored_coverage_and_missing_denominators() -> None:
    rows = [
        evaluate_mod.Observation(
            id="g1",
            label="genuine",
            document_type="invoice",
            locale="en-GB",
            variant="digital",
            decision="auto_pass",
            risk_score=0,
        ),
        evaluate_mod.Observation(
            id="g2",
            label="genuine",
            document_type="invoice",
            locale="en-GB",
            variant="scan",
            decision="four_eyes_review",
            risk_score=50,
        ),
        evaluate_mod.Observation(
            id="f1",
            label="fraud",
            document_type="invoice",
            locale="en-GB",
            variant="whiteout",
            decision="four_eyes_review",
            risk_score=80,
        ),
        evaluate_mod.Observation(
            id="f2",
            label="fraud",
            document_type="invoice",
            locale="en-GB",
            variant="revision_amount",
            decision="unscored",
            error="TimeoutError",
        ),
    ]
    summary = evaluate_mod.summarize(rows)
    assert summary["scored"] == {"count": 3, "total": 4, "rate": 0.75}
    assert summary["genuine_reviewed"] == {"count": 1, "total": 2, "rate": 0.5}
    assert summary["fraud_missed"] == {"count": 0, "total": 1, "rate": 0.0}
    assert summary["escalation_precision"] == {"count": 1, "total": 2, "rate": 0.5}
    assert summary["four_eyes_workload"] == {"count": 2, "total": 3, "rate": pytest.approx(2 / 3)}

    only_unscored = evaluate_mod.summarize([rows[-1]])
    assert only_unscored["scored"] == {"count": 0, "total": 1, "rate": 0.0}
    assert only_unscored["genuine_reviewed"]["rate"] is None
    assert only_unscored["fraud_missed"]["rate"] is None
    assert only_unscored["escalation_precision"]["rate"] is None


def test_evaluate_records_unscored_on_api_error_and_rejects_empty_partition(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 sample")
    corpus = evaluate_mod.Corpus(samples=[_sample(path="a.pdf", partition="smoke")])

    seen_requests: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request.read())
        return httpx.Response(503, json={"detail": "queue down"})

    with httpx.Client(
        base_url="http://core.test/api/core/v1/fraud/",
        transport=httpx.MockTransport(handler),
    ) as client:
        rows = evaluate_mod.evaluate(client, corpus, tmp_path, "smoke", timeout=5)
        assert len(rows) == 1
        assert rows[0].decision == "unscored"
        assert rows[0].error == "Expected HTTP 202, got 503."
        assert b'name="locale"' in seen_requests[0]
        assert b"en-GB" in seen_requests[0]

        with pytest.raises(ValueError, match="No documents in the holdout partition"):
            evaluate_mod.evaluate(client, corpus, tmp_path, "holdout", timeout=5)
