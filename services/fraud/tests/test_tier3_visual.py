"""Tier-3 visual forensic tests (classical pixel checks + swappable ONNX session)."""

import io

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont
from tests.conftest import make_clean_jpeg, make_tampered_copy_move_png

from repody_common.contracts import ArtifactRef
from repody_fraud.app.scoring import score_findings
from repody_fraud.detectors.visual_classical import analyze_visual_classical
from repody_fraud.detectors.visual_onnx import OnnxTamperingDetector
from repody_fraud.schemas.policy import get_default_policy


def test_classical_visual_distinguishes_clean_from_copy_move_clone() -> None:
    clean_res = analyze_visual_classical(make_clean_jpeg(), "image/jpeg")
    assert all(f.severity not in ("high", "critical") for f in clean_res.findings)

    forged_res = analyze_visual_classical(make_tampered_copy_move_png(), "image/png")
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
    result = analyze_visual_classical(
        buffer.getvalue(), mime_type, enable_mobile_kyc_spoof=policy.enable_mobile_kyc_spoof
    )
    assert all(
        finding.signal_class == "contextual"
        for finding in result.findings
        if finding.code == "VISUAL_COPY_MOVE_CLONE"
    )
    assert not score_findings(result.findings, policy=policy)[3]


class _FakeTensorMeta:
    name = "input"


class _FakeOnnxSession:
    def get_inputs(self) -> list[_FakeTensorMeta]:
        return [_FakeTensorMeta()]

    def run(self, _output_names: None, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        tensor = feed["input"]
        _, _, h, w = tensor.shape
        mask = np.zeros((1, 1, h, w), dtype=np.float32)
        mask[:, :, 120:240, 120:260] = 0.95
        return [mask]


def test_onnx_detector_gracefully_skips_when_unconfigured_and_localizes_with_session() -> None:
    ref = ArtifactRef(
        artifact_id="art-1",
        module="core",
        kind="source_document",
        storage_key="k",
        sha256="a" * 64,
        mime_type="image/jpeg",
        byte_size=100,
    )
    img = make_clean_jpeg()

    empty_detector = OnnxTamperingDetector(model_path=None)
    assert empty_detector.analyze_sync(ref, img).findings == []

    active_detector = OnnxTamperingDetector(model_path=None, session=_FakeOnnxSession())
    res = active_detector.analyze_sync(ref, img)
    assert len(res.findings) == 1
    assert res.findings[0].code == "VISUAL_NEURAL_TAMPERING"
    assert res.findings[0].bbox is not None
    assert len(res.evidence) == 1
    assert res.evidence[0][1].data.startswith(b"\x89PNG")
