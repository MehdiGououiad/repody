"""Comprehensive unit tests for Tier-3 visual/neural forensics, air-gap registry, corroboration, and calibrated banking scoring."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pikepdf
import pytest
from PIL import Image, ImageDraw
from tests.conftest import make_clean_jpeg, make_clean_pdf, make_tampered_copy_move_png

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_fraud.app.corroboration import (
    bbox_containment,
    bbox_iou,
    corroborate_and_elevate,
)
from repody_fraud.app.ports import GenAiDetector, VisualTamperingDetector
from repody_fraud.app.scoring import compute_risk_score, score_findings
from repody_fraud.detectors.evidence import crop_hotspot_and_reference
from repody_fraud.detectors.genai_detector import (
    OnnxGenAiDetector,
    analyze_genai_spectral,
)
from repody_fraud.detectors.ingest import NormalizedDocument, PdfTextBlock, normalize_document
from repody_fraud.detectors.visual_classical import (
    analyze_visual_classical,
    analyze_visual_classical_bytes,
)
from repody_fraud.detectors.visual_onnx import OnnxTamperingDetector
from repody_fraud.infra.explainer import VllmVisualExplainer
from repody_fraud.infra.model_registry import (
    AirGapModelRegistry,
    DisallowedLicenseError,
    ModelIntegrityError,
    ModelSpec,
)
from repody_fraud.schemas.policy import get_default_policy


def _make_ref(data: bytes, mime_type: str, key: str = "fraud/test/doc") -> ArtifactRef:
    return ArtifactRef(
        artifact_id="art-t3-1",
        module="fraud",
        kind="source_document",
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        mime_type=mime_type,
        byte_size=len(data),
    )


def _make_vector_invoice_pdf() -> bytes:
    """Create a crisp white-background vector PDF with text, table rules, and barcode-like bars."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name.Helvetica,
            )
        )
    )
    stream = (
        b"0 0 0 rg 0 0 0 RG 1 w\n"
        # Clean table grid lines
        b"50 700 495 1 re f\n"
        b"50 660 495 1 re f\n"
        b"50 620 495 1 re f\n"
        b"50 580 495 1 re f\n"
        # Barcode-like vertical bars
        b"420 740 2 40 re f 425 740 3 40 re f 431 740 1 40 re f 435 740 4 40 re f\n"
        # Crisp vector text
        b"BT /F1 14 Tf 60 760 Td (ACME BANKING INVOICE #2026-8841) Tj ET\n"
        b"BT /F1 11 Tf 60 675 Td (Item A   Qty 2   Unit 500.00   Total 1000.00 EUR) Tj ET\n"
        b"BT /F1 11 Tf 60 635 Td (Item B   Qty 1   Unit 200.00   Total  200.00 EUR) Tj ET\n"
        b"BT /F1 12 Tf 60 595 Td (TOTAL AMOUNT DUE: 1200.00 EUR) Tj ET\n"
    )
    page.Contents = pdf.make_stream(stream)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def _make_table_grid_png() -> bytes:
    """Create a clean white image with repeated horizontal/vertical table borders and checkboxes."""
    img = Image.new("RGB", (600, 420), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    for y in range(40, 380, 40):
        draw.line([(30, y), (570, y)], fill=(20, 20, 20), width=2)
    for x in (30, 180, 340, 570):
        draw.line([(x, 40), (x, 360)], fill=(20, 20, 20), width=2)
    for row in range(6):
        y = 50 + row * 40
        draw.rectangle([(45, y), (65, y + 20)], outline=(0, 0, 0), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_moire_screen_replay_jpeg() -> bytes:
    """Synthesize a dark photo-like card with strong off-axis Moire interference + specular glare."""
    h, w = 400, 400
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # Base photographic tone (median < 195 so glare check activates).
    base = 115.0 + 18.0 * np.sin(xx / 45.0) + 12.0 * np.cos(yy / 55.0)
    # Off-axis diagonal Moire interference at ~37 degrees (outside 0/90 deg text notches).
    moire = 34.0 * np.sin(2.0 * np.pi * (0.14 * xx + 0.11 * yy)) + 24.0 * np.sin(
        2.0 * np.pi * (0.13 * xx - 0.12 * yy)
    )
    arr = np.clip(base + moire, 0, 255).astype(np.uint8)
    rgb = np.stack([arr, arr, arr], axis=-1)
    # Add localized specular glare hotspot (~2.5% of image).
    rgb[160:220, 160:225] = 255
    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, format="JPEG", quality=94)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Tier-3 Classical Visual Forensics (Low-FPR Document-Safe DSP)
# ---------------------------------------------------------------------------


def test_clean_vector_pdf_and_table_grid_produce_zero_false_positives() -> None:
    pdf_bytes = _make_vector_invoice_pdf()
    doc = normalize_document(_make_ref(pdf_bytes, "application/pdf"), pdf_bytes)
    res = analyze_visual_classical(doc)
    assert res.findings == []

    # Score cleanly as auto_pass with zero risk.
    score, severity, short_circuit, four_eyes, breakdown = score_findings(
        res.findings,
        policy=get_default_policy("invoice"),
    )
    assert score == 0
    assert severity == "clean"
    assert short_circuit is False
    assert four_eyes is False
    assert breakdown.decision_band == "auto_pass"

    # Also verify clean raster PDF fixture from conftest & repetitive table grid PNG produce 0 FP.
    clean_pdf_bytes = make_clean_pdf()
    clean_doc = normalize_document(_make_ref(clean_pdf_bytes, "application/pdf"), clean_pdf_bytes)
    assert analyze_visual_classical(clean_doc).findings == []

    grid_png = _make_table_grid_png()
    grid_doc = normalize_document(_make_ref(grid_png, "image/png"), grid_png)
    assert analyze_visual_classical(grid_doc).findings == []


def test_classical_sift_akaze_copy_move_and_backward_compat_wrappers() -> None:
    clone_png = make_tampered_copy_move_png()
    ref = _make_ref(clone_png, "image/png")
    doc = normalize_document(ref, clone_png)

    res = analyze_visual_classical(doc)
    clone_findings = [f for f in res.findings if f.code == "VISUAL_COPY_MOVE_CLONE"]
    assert len(clone_findings) == 1
    finding = clone_findings[0]
    assert finding.signal_class == "corroborating"
    assert finding.signal_family == "visual_classical"
    assert finding.bbox is not None
    assert finding.evidence_data is not None
    assert finding.evidence_data["mean_zncc"] >= 0.85
    assert len(res.evidence) == 1
    assert res.evidence[0][1].data.startswith(b"\x89PNG")

    # Verify backward-compatible byte wrappers work with both (artifact, data) and (data, mime).
    compat_a = analyze_visual_classical_bytes(ref, clone_png)
    compat_b = analyze_visual_classical(clone_png, "image/png")
    assert any(f.code == "VISUAL_COPY_MOVE_CLONE" for f in compat_a.findings)
    assert any(f.code == "VISUAL_COPY_MOVE_CLONE" for f in compat_b.findings)


def test_notched_fft_moire_catches_screen_replay_without_firing_on_text_lines() -> None:
    # Horizontal text lines (0/90 deg harmonics) must NOT trigger Moire even with KYC spoof enabled.
    pdf_bytes = _make_vector_invoice_pdf()
    pdf_doc = normalize_document(_make_ref(pdf_bytes, "application/pdf"), pdf_bytes)
    text_res = analyze_visual_classical(pdf_doc, enable_mobile_kyc_spoof=True)
    assert not any(f.code == "KYC_SCREEN_REPLAY_MOIRE" for f in text_res.findings)

    # Clean smooth JPEG must NOT trigger Moire.
    clean_jpg = make_clean_jpeg()
    clean_doc = normalize_document(_make_ref(clean_jpg, "image/jpeg"), clean_jpg)
    clean_res = analyze_visual_classical(clean_doc, enable_mobile_kyc_spoof=True)
    assert not any(f.code == "KYC_SCREEN_REPLAY_MOIRE" for f in clean_res.findings)

    # Off-axis Moire + glare photo MUST trigger KYC_SCREEN_REPLAY_MOIRE.
    moire_jpg = _make_moire_screen_replay_jpeg()
    moire_doc = normalize_document(_make_ref(moire_jpg, "image/jpeg"), moire_jpg)
    moire_res = analyze_visual_classical(moire_doc, enable_mobile_kyc_spoof=True)
    moire_findings = [f for f in moire_res.findings if f.code == "KYC_SCREEN_REPLAY_MOIRE"]
    assert len(moire_findings) == 1
    assert moire_findings[0].signal_class == "corroborating"
    assert moire_findings[0].signal_family == "kyc_spoof"
    disabled = analyze_visual_classical(moire_doc, enable_mobile_kyc_spoof=False)
    assert all(f.code != "KYC_SCREEN_REPLAY_MOIRE" for f in disabled.findings)


# ---------------------------------------------------------------------------
# 2. Tier-3 Tiled High-Res Commercial-Safe ONNX Localizer
# ---------------------------------------------------------------------------


class _Meta:
    def __init__(self, name: str, shape: list[Any]) -> None:
        self.name = name
        self.shape = shape


class _DigitMarkerTileSession:
    """Fake ONNX localizer that lights up ONLY when a red single-digit edit is in the tile."""

    def __init__(self, *, dual_input: bool = False) -> None:
        self.dual_input = dual_input
        self.calls: list[dict[str, tuple[int, ...]]] = []

    def get_inputs(self) -> list[_Meta]:
        if self.dual_input:
            return [_Meta("rgb", [1, 3, 512, 512]), _Meta("dct", [1, 1, 512, 512])]
        return [_Meta("rgb", [1, 3, 512, 512])]

    def run(self, _outputs: None, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.calls.append({k: tuple(v.shape) for k, v in feed.items()})
        rgb = feed["rgb"][0]  # (3, H, W) ImageNet-normalized
        # Red pixels (R=255, G=0, B=0) have high R channel (> 1.8) and low G channel (< -1.5).
        red_mask = (rgb[0] > 1.8) & (rgb[1] < -1.5)
        h, w = red_mask.shape
        out = np.full((1, 1, h, w), 0.02, dtype=np.float32)
        out[0, 0, red_mask] = 0.92
        return [out]


def test_tiled_onnx_detects_tiny_single_digit_edit_and_supports_dual_stream_dct() -> None:
    # A4 150 DPI page (1240x1754) with a tiny 36x44 px single-digit edit (~0.07% of page!).
    page = np.full((1754, 1240, 3), 255, dtype=np.uint8)
    page[880:924, 790:826] = [255, 0, 0]

    doc = NormalizedDocument(
        artifact=_make_ref(b"synthetic", "image/png"),
        raw_bytes=b"synthetic",
        mime_type="image/png",
        is_pdf=False,
        sha256="a" * 64,
        page_count=1,
        dpi=150,
        pages_rgb=[page],
    )

    dual_session = _DigitMarkerTileSession(dual_input=True)
    detector: VisualTamperingDetector = OnnxTamperingDetector(
        model_path=None,
        tile_size=512,
        tile_stride=384,
        threshold=0.40,
        session=dual_session,
        model_name="catnet_v2",
    )
    assert detector.is_available() is True
    assert detector.name == "catnet_v2"

    res = detector.analyze_document_sync(doc)
    assert len(res.findings) == 1
    f = res.findings[0]
    assert f.code == "VISUAL_NEURAL_TAMPERING"
    assert f.signal_class == "corroborating"
    assert f.signal_family == "visual_neural"
    assert f.bbox is not None

    # Verify localized bbox matches the tiny edited digit region at (790..826, 880..924).
    x1, y1, x2, y2 = f.bbox
    assert abs(x1 - 790 / 1240) < 0.02
    assert abs(y1 - 880 / 1754) < 0.02
    assert abs(x2 - 826 / 1240) < 0.02
    assert abs(y2 - 924 / 1754) < 0.02

    # Confirm overlapping tiling evaluated multiple tiles AND sent both RGB and DCT streams.
    assert len(dual_session.calls) >= 12
    assert all("rgb" in call and "dct" in call for call in dual_session.calls)
    assert dual_session.calls[0]["rgb"] == (1, 3, 512, 512)
    assert dual_session.calls[0]["dct"] == (1, 1, 512, 512)
    assert len(res.evidence) == 1
    assert res.evidence[0][1].data.startswith(b"\x89PNG")


def test_visual_onnx_module_contains_no_non_commercial_model_references() -> None:
    onnx_src = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "repody_fraud"
        / "detectors"
        / "visual_onnx.py"
    ).read_text(encoding="utf-8")
    lowered = onnx_src.lower()
    assert "mesorch" not in lowered
    assert "iml-vit" not in lowered
    assert "cat-net v2" in lowered
    assert "safire" in lowered


# ---------------------------------------------------------------------------
# 3. Tier-3 Commercial-Safe GenAI & ID Portrait PAD Detector
# ---------------------------------------------------------------------------


class _StaticClassifierSession:
    def __init__(self, logits: list[float]) -> None:
        self._logits = np.array([logits], dtype=np.float32)

    def get_inputs(self) -> list[_Meta]:
        return [_Meta("input", [1, 3, 384, 384])]

    def run(self, _outputs: None, _feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        return [self._logits]


def test_genai_detector_emits_corroborating_synthetic_and_kyc_pad_plus_spectral_prior() -> None:
    jpg = make_clean_jpeg()
    doc = normalize_document(_make_ref(jpg, "image/jpeg"), jpg)

    detector: GenAiDetector = OnnxGenAiDetector(
        session=_StaticClassifierSession([-2.0, 2.5]),  # softmax -> ~0.989 fake
        secondary_session=_StaticClassifierSession([-1.5, 1.8]),  # ensemble RINE
        kyc_pad_session=_StaticClassifierSession([-1.8, 2.2]),  # MiniFASNetV2 spoof
        threshold=0.65,
        kyc_pad_threshold=0.65,
        enable_spectral_prior=False,
    )
    assert detector.is_available() is True

    res = detector.analyze_document_sync(doc)
    by_code = {f.code: f for f in res.findings}
    assert "GENAI_NEURAL_SYNTHETIC" in by_code
    assert by_code["GENAI_NEURAL_SYNTHETIC"].signal_class == "corroborating"
    assert by_code["GENAI_NEURAL_SYNTHETIC"].signal_family == "genai_synthetic"
    assert "KYC_PORTRAIT_SPOOF" in by_code
    assert by_code["KYC_PORTRAIT_SPOOF"].signal_class == "corroborating"
    assert by_code["KYC_PORTRAIT_SPOOF"].signal_family == "kyc_spoof"

    # Zero-weight CPU spectral roll-off helper emits 0 findings on clean vector PDFs.
    pdf_bytes = _make_vector_invoice_pdf()
    pdf_doc = normalize_document(_make_ref(pdf_bytes, "application/pdf"), pdf_bytes)
    assert analyze_genai_spectral(pdf_doc).findings == []

    # High-frequency periodic upsampling spike triggers contextual prior only.
    h, w = 256, 256
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    synth = 128.0 + 35.0 * np.cos(0.42 * np.pi * xx) * np.cos(0.42 * np.pi * yy)
    synth_rgb = np.stack([synth, synth, synth], axis=-1).clip(0, 255).astype(np.uint8)
    synth_doc = NormalizedDocument(
        artifact=_make_ref(b"synth", "image/png"),
        raw_bytes=b"synth",
        mime_type="image/png",
        is_pdf=False,
        sha256="b" * 64,
        page_count=1,
        dpi=150,
        pages_rgb=[synth_rgb],
    )
    spec_res = analyze_genai_spectral(synth_doc)
    assert len(spec_res.findings) == 1
    assert spec_res.findings[0].code == "GENAI_SPECTRAL_ANOMALY"
    assert spec_res.findings[0].signal_class == "contextual"


# ---------------------------------------------------------------------------
# 4. Air-Gap Model Registry (SHA-256 + SPDX + Process Singleton Cache)
# ---------------------------------------------------------------------------


def test_airgap_model_registry_verifies_sha256_spdx_and_caches_singleton(tmp_path: Path) -> None:
    weight_bytes = b"mock-commercial-safe-onnx-payload-v1"
    weight_file = tmp_path / "catnet_v2.onnx"
    weight_file.write_bytes(weight_bytes)
    good_sha = hashlib.sha256(weight_bytes).hexdigest()

    manifest_file = tmp_path / "models.manifest.json"
    manifest_file.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "model_id": "catnet_v2",
                        "task": "tampering",
                        "file_path": "catnet_v2.onnx",
                        "sha256": good_sha,
                        "spdx_license": "CC-BY-4.0",
                        "input_size": 512,
                        "tile_size": 512,
                        "tile_stride": 384,
                        "threshold": 0.42,
                        "version": "2.0.0",
                    },
                    {
                        "model_id": "nc_tainted_model",
                        "task": "tampering",
                        "file_path": "catnet_v2.onnx",
                        "sha256": good_sha,
                        "spdx_license": "CC-BY-NC-4.0",
                    },
                    {
                        "model_id": "gpl_model",
                        "task": "genai",
                        "file_path": "catnet_v2.onnx",
                        "sha256": good_sha,
                        "spdx_license": "GPL-3.0",
                    },
                    {
                        "model_id": "tampered_sha_model",
                        "task": "genai",
                        "file_path": "catnet_v2.onnx",
                        "sha256": "0" * 64,
                        "spdx_license": "MIT",
                    },
                    {
                        "model_id": "remote_url_model",
                        "task": "genai",
                        "file_path": "https://example.com/model.onnx",
                        "sha256": good_sha,
                        "spdx_license": "Apache-2.0",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    created_sessions: list[tuple[str, list[str]]] = []

    def fake_factory(path: str, providers: list[str]) -> object:
        created_sessions.append((path, providers))
        return {"session_for": path}

    registry = AirGapModelRegistry(manifest_path=manifest_file, session_factory=fake_factory)

    # Rejects NC & GPL licenses BEFORE creating any ONNX session.
    with pytest.raises(DisallowedLicenseError):
        registry.get_session("nc_tainted_model")
    with pytest.raises(DisallowedLicenseError):
        registry.get_session("gpl_model")
    assert created_sessions == []

    # Rejects SHA-256 mismatch and remote URLs BEFORE creating any ONNX session.
    with pytest.raises(ModelIntegrityError, match="SHA-256 mismatch"):
        registry.get_session("tampered_sha_model")
    with pytest.raises(ModelIntegrityError, match="Remote model URLs"):
        registry.get_session("remote_url_model")
    assert created_sessions == []

    # Valid commercial weight loads once and returns the exact same singleton instance.
    s1 = registry.get_session("catnet_v2", providers=["CPUExecutionProvider"])
    s2 = registry.get_session("catnet_v2", providers=["CPUExecutionProvider"])
    assert s1 is s2
    assert len(created_sessions) == 1

    # Task lookup returns (ModelSpec, cached_session) without reloading.
    task_hit = registry.get_session_for_task("tampering", providers=["CPUExecutionProvider"])
    assert task_hit is not None
    spec, s3 = task_hit
    assert isinstance(spec, ModelSpec)
    assert s3 is s1
    assert len(created_sessions) == 1


# ---------------------------------------------------------------------------
# 5. Cropped Hotspot & Reference Explainer (`infra/explainer.py`)
# ---------------------------------------------------------------------------


def test_crop_hotspot_and_reference_produces_valid_upscaled_pngs() -> None:
    page = np.full((600, 800, 3), 245, dtype=np.uint8)
    page[200:240, 500:600] = [20, 40, 180]  # hotspot region on the right half
    page[200:240, 320:420] = [40, 120, 40]  # same-row authentic reference on the left

    hotspot_png, ref_png = crop_hotspot_and_reference(
        page,
        (500 / 800, 200 / 600, 600 / 800, 240 / 600),
        pad_ratio=0.35,
    )
    assert hotspot_png.startswith(b"\x89PNG")
    assert ref_png is not None
    assert ref_png.startswith(b"\x89PNG")

    with Image.open(io.BytesIO(hotspot_png)) as h_img:
        # 2.5x magnification of ~170x68 padded crop -> larger than original raw bbox (100x40).
        assert h_img.width > 200
        assert h_img.height > 100
    with Image.open(io.BytesIO(ref_png)) as r_img:
        assert r_img.width > 200
        assert r_img.height > 100

    # Full-page bbox leaves no room for a non-overlapping reference crop.
    full_png, no_ref = crop_hotspot_and_reference(page, (0.0, 0.0, 1.0, 1.0))
    assert full_png.startswith(b"\x89PNG")
    assert no_ref is None


async def test_vllm_visual_explainer_sends_dual_crops_and_structured_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _MockResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "choices": [
                    {"message": {"content": "Digit 9 shows heavier stroke weight and JPEG halo."}}
                ]
            }

    class _MockAsyncClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _MockAsyncClient:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> Any:
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return _MockResponse()

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)

    explainer = VllmVisualExplainer(
        base_url="http://vllm.local:8000/v1",
        api_key="local-key",
        model="Qwen/Qwen3-VL-8B-Instruct",
    )
    finding = FraudFinding(
        detector="catnet_v2",
        tier=3,
        code="VISUAL_NEURAL_TAMPERING",
        severity="high",
        title="Hotspot",
        detail="Localized tamper mask on total amount.",
        page=1,
        field_path="total_amount",
        signal_class="corroborating",
        signal_family="visual_neural",
        confidence=0.88,
    )
    note = await explainer.explain_region(
        b"\x89PNGhotspot",
        [finding],
        reference_crop_png=b"\x89PNGreference",
    )
    assert note == "Digit 9 shows heavier stroke weight and JPEG halo."
    content = captured["json"]["messages"][0]["content"]
    assert len(content) == 3  # prompt text + hotspot image + reference image
    assert "field=total_amount" in content[0]["text"]
    assert "Image 2" in content[0]["text"]


# ---------------------------------------------------------------------------
# 6. Spatial Corroboration & Calibrated Two-Tier Banking Scoring
# ---------------------------------------------------------------------------


def test_corroborate_and_elevate_maps_text_blocks_and_detects_cross_family_colocation() -> None:
    assert bbox_iou((0.0, 0.0, 0.5, 0.5), (0.0, 0.0, 0.5, 0.5)) == pytest.approx(1.0)
    assert bbox_containment((0.1, 0.1, 0.9, 0.9), (0.2, 0.2, 0.3, 0.3)) == pytest.approx(1.0)

    text_blocks = [
        PdfTextBlock(
            text="Total Amount",
            bbox=(0.10, 0.50, 0.30, 0.54),
            page=1,
            font_name="ABCDEF+Helvetica",
            font_size=12.0,
        ),
        PdfTextBlock(
            text="$9,000.00",
            bbox=(0.40, 0.50, 0.52, 0.54),
            page=1,
            font_name="XYZABC+Helvetica",
            font_size=12.0,
        ),
    ]
    visual_finding = FraudFinding(
        detector="catnet_v2",
        tier=3,
        code="VISUAL_NEURAL_TAMPERING",
        severity="medium",
        title="Hotspot over numeric amount",
        detail="Neural tampering hotspot.",
        page=1,
        bbox=(0.38, 0.49, 0.54, 0.55),
        signal_class="corroborating",
        signal_family="visual_neural",
        confidence=0.62,
    )
    font_finding = FraudFinding(
        detector="pdf_fonts",
        tier=1,
        code="FONT_SUBSET_ANOMALY_ON_NUMERIC",
        severity="medium",
        title="Font subset switch on amount",
        detail="Subset prefix changed on numeric token.",
        page=1,
        bbox=(0.40, 0.50, 0.52, 0.54),
        signal_class="corroborating",
        signal_family="pdf_fonts",
        confidence=0.62,
    )

    elevated, has_colocation = corroborate_and_elevate([visual_finding, font_finding], text_blocks)
    assert has_colocation is True
    assert elevated[0].field_path == "total_amount"
    assert elevated[1].field_path == "total_amount"
    assert elevated[0].evidence_data is not None
    assert "pdf_fonts" in elevated[0].evidence_data["colocated_families"]

    # Score WITHOUT vs WITH co-location confirms deterministic +15 elevation while staying <= 79.
    score_no_co, _, sc_no_co, _, bd_no_co = score_findings(elevated, has_colocation=False)
    score_co, sev_co, sc_co, fe_co, bd_co = score_findings(elevated, has_colocation=True)
    assert score_co > score_no_co
    assert bd_co.colocation_boost == 15.0
    assert bd_no_co.colocation_boost == 0.0
    assert score_co <= 79
    assert sev_co == "high"
    assert sc_no_co is False
    assert sc_co is False
    assert fe_co is True
    assert bd_co.decision_band == "four_eyes_review"


def test_scoring_canva_invoice_auto_pass_and_contextual_amplification() -> None:
    canva_finding = FraudFinding(
        detector="pdf_structure",
        tier=1,
        code="PDF_SUSPICIOUS_PRODUCER",
        severity="high",
        title="Authoring tool noted",
        detail="Authoring metadata references canva (Producer='Canva').",
        signal_class="corroborating",  # Policy downgrades allowed invoice producer -> contextual!
        signal_family="pdf_structure",
        confidence=0.70,
    )
    invoice_policy = get_default_policy("invoice")
    score, severity, short_circuit, four_eyes, breakdown = score_findings(
        [canva_finding],
        policy=invoice_policy,
    )
    assert score <= invoice_policy.contextual_standalone_cap
    assert severity in ("clean", "low")
    assert short_circuit is False
    assert four_eyes is False
    assert breakdown.decision_band == "auto_pass"

    # Pairing contextual signal with real corroborating evidence amplifies by 1.15x.
    corroborating = FraudFinding(
        detector="visual_classical",
        tier=3,
        code="VISUAL_NOISE_INCONSISTENCY",
        severity="medium",
        title="Noise mismatch",
        detail="Localized noise divergence.",
        signal_class="corroborating",
        signal_family="visual_classical",
        confidence=0.65,
    )
    base_score, _, _, _, _ = score_findings([corroborating], policy=invoice_policy)
    amp_score, _, _, _, amp_bd = score_findings(
        [corroborating, canva_finding],
        policy=invoice_policy,
    )
    assert amp_score > base_score
    assert amp_bd.contextual_modifier > 0.0


def test_scoring_10_page_noisy_scan_capped_at_single_family_cap() -> None:
    noisy_scan_findings = [
        FraudFinding(
            detector="visual_classical",
            tier=3,
            code="VISUAL_NOISE_INCONSISTENCY",
            severity="high",
            title=f"Page {page} noise anomaly",
            detail="Scanner thermal drift.",
            page=page,
            signal_class="corroborating",
            signal_family="visual_classical",
            confidence=0.92,
        )
        for page in range(1, 11)
    ]
    policy = get_default_policy("bank_statement")
    score, severity, short_circuit, four_eyes, breakdown = score_findings(
        noisy_scan_findings,
        policy=policy,
    )
    assert score <= policy.single_family_cap  # Hard-capped at 55!
    assert breakdown.single_family_cap_applied is True
    assert short_circuit is False
    assert four_eyes is True
    assert severity == "high"
    assert breakdown.decision_band == "four_eyes_review"


def test_scoring_hard_signal_triggers_short_circuit_and_soft_only_caps_at_79() -> None:
    # 4 independent high-confidence soft families STILL cap at soft_only_cap=79 (never auto-reject).
    soft_findings = [
        FraudFinding(
            detector="d",
            tier=3,
            code=f"SOFT_{idx}",
            severity="high",
            title="Soft signal",
            detail="Statistical signal.",
            signal_class="corroborating",
            signal_family=family,
            confidence=0.90,
        )
        for idx, family in enumerate(
            ("visual_neural", "visual_classical", "pdf_fonts", "genai_synthetic")
        )
    ]
    soft_score, soft_sev, soft_sc, soft_fe, soft_bd = score_findings(
        soft_findings,
        policy=get_default_policy("generic"),
        has_colocation=True,
    )
    assert soft_score == 79
    assert soft_sev == "high"
    assert soft_sc is False
    assert soft_fe is True
    assert soft_bd.soft_short_circuit_cap_applied is True
    assert soft_bd.decision_band == "four_eyes_review"

    # Single deterministic hard signal (confidence >= 0.95) floors >= 85 and triggers short_circuit.
    hard_finding = FraudFinding(
        detector="pdf_signatures",
        tier=1,
        code="PDF_SIG_SHADOW_ATTACK",
        severity="critical",
        title="PDF Shadow Attack detected",
        detail="Unsigned trailing bytes alter rendered content.",
        signal_class="hard",
        signal_family="pdf_signatures",
        confidence=0.98,
    )
    hard_score, hard_sev, hard_sc, hard_fe, hard_bd = score_findings(
        [hard_finding],
        policy=get_default_policy("bank_statement"),
    )
    assert hard_score >= 85
    assert hard_sev == "critical"
    assert hard_sc is True
    assert hard_fe is True
    assert hard_bd.hard_floor_applied is True
    assert hard_bd.hard_signal_codes == ["PDF_SIG_SHADOW_ATTACK"]
    assert hard_bd.decision_band == "short_circuit_reject"

    # Backward-compatible compute_risk_score wrapper matches score_findings.
    w_score, w_sev, w_sc, w_fe = compute_risk_score([hard_finding])
    assert (w_score, w_sev, w_sc, w_fe) == (hard_score, hard_sev, hard_sc, hard_fe)
