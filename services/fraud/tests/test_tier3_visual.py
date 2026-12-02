"""Tier-3 classical visual forensic tests (native JPEG ELA + ZNCC copy-move)."""

import hashlib
import io

import pytest
from PIL import Image, ImageDraw, ImageFont
from tests.conftest import make_clean_jpeg, make_tampered_copy_move_png

from repody_common.contracts import ArtifactRef
from repody_fraud.app.scoring import score_findings
from repody_fraud.detectors.ingest import normalize_document
from repody_fraud.detectors.visual_classical import analyze_visual_classical
from repody_fraud.schemas.analyses import DetectorResult
from repody_fraud.schemas.policy import get_default_policy


def _analyze(data: bytes, mime_type: str) -> DetectorResult:
    ref = ArtifactRef(
        artifact_id="art-visual",
        module="fraud",
        kind="source_document",
        storage_key="fraud/tests/source",
        sha256=hashlib.sha256(data).hexdigest(),
        mime_type=mime_type,
        byte_size=len(data),
    )
    return analyze_visual_classical(normalize_document(ref, data))


def test_classical_visual_distinguishes_clean_from_copy_move_clone() -> None:
    clean_res = _analyze(make_clean_jpeg(), "image/jpeg")
    assert all(f.severity not in ("high", "critical") for f in clean_res.findings)

    forged_res = _analyze(make_tampered_copy_move_png(), "image/png")
    clone = next(f for f in forged_res.findings if f.code == "VISUAL_COPY_MOVE_CLONE")
    assert clone.signal_class == "corroborating"
    assert score_findings(forged_res.findings, policy=get_default_policy("invoice"))[3]
    assert len(forged_res.evidence) >= 1
    assert forged_res.evidence[0][1].data.startswith(b"\x89PNG")


@pytest.mark.parametrize(
    ("encoding", "mime_type"),
    [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("PDF", "application/pdf")],
)
def test_repeated_invoice_text_does_not_trigger_review(encoding: str, mime_type: str) -> None:
    image = Image.new("RGB", (1080, 1280), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=34)
    for row, line in enumerate(
        ["INVOICE", "Subtotal EUR: 100.00", "Tax EUR: 20.00", "Total EUR: 120.00"]
    ):
        draw.text((70, 85 + row * 68), line, font=font, fill="black")
    for top in (460, 555, 650):
        draw.rectangle((70, top, 950, top + 65), outline="#808894", width=2)
    buffer = io.BytesIO()
    image.save(buffer, encoding)

    policy = get_default_policy("invoice")
    result = _analyze(buffer.getvalue(), mime_type)
    assert all(
        finding.signal_class == "contextual"
        for finding in result.findings
        if finding.code == "VISUAL_COPY_MOVE_CLONE"
    )
    assert not score_findings(result.findings, policy=policy)[3]
