"""Tier-3 commercial-safe GenAI synthetic document & ID portrait PAD detector.

Supports air-gapped ONNX inference for commercial-safe models:
- ``OwensLab/commfor-model-384`` (MIT; ViT-S/16 GenAI detector)
- ``RINE`` (Apache-2.0 + MIT CLIP ViT-L/14; optional secondary ensemble model)
- ``MiniFASNetV2`` (Apache-2.0; ID portrait presentation-attack / spoof detector)

Also provides a zero-weight CPU radial-FFT spectral roll-off helper (< 30 ms)
emitting strictly ``contextual`` priors (never hard-blocking alone).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import EmbeddedImageInfo, NormalizedDocument
from repody_fraud.schemas.analyses import DetectorResult

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def _sigmoid_scalar(value: float) -> float:
    clipped = max(-30.0, min(30.0, float(value)))
    return float(1.0 / (1.0 + np.exp(-clipped)))


def _extract_binary_probability(raw_output: np.ndarray, *, positive_index: int = 1) -> float:
    """Parse 1-logit, 2-logit, or N-class ONNX classifier outputs into a [0, 1] probability."""
    arr = np.asarray(raw_output, dtype=np.float32).ravel()
    if arr.size == 0:
        return 0.0
    if arr.size == 1:
        val = float(arr[0])
        return val if 0.0 <= val <= 1.0 else _sigmoid_scalar(val)

    # Multi-class logits or probabilities.
    if float(arr.min()) >= 0.0 and float(arr.max()) <= 1.0 and abs(float(arr.sum()) - 1.0) <= 0.05:
        idx = min(positive_index, arr.size - 1)
        return float(arr[idx])

    shifted = arr - float(arr.max())
    exps = np.exp(np.clip(shifted, -30.0, 30.0))
    probs = exps / max(float(exps.sum()), 1e-6)
    idx = min(positive_index, probs.size - 1)
    return float(probs[idx])


def _prepare_classifier_tensor(rgb: np.ndarray, input_size: int) -> np.ndarray:
    resized = cv2.resize(rgb, (input_size, input_size), interpolation=cv2.INTER_AREA)
    norm = (resized.astype(np.float32) / 255.0 - _IMAGENET_MEAN) / _IMAGENET_STD
    return np.transpose(norm, (2, 0, 1))[np.newaxis, ...].astype(np.float32)


def _prepare_minifas_tensor(rgb: np.ndarray, input_size: int) -> np.ndarray:
    """MiniFASNetV2 expects BGR float32 in [0, 255] (or NCHW scaled) at 80x80."""
    resized = cv2.resize(rgb, (input_size, input_size), interpolation=cv2.INTER_AREA)
    bgr = cv2.cvtColor(resized, cv2.COLOR_RGB2BGR).astype(np.float32)
    return np.transpose(bgr, (2, 0, 1))[np.newaxis, ...].astype(np.float32)


def _decode_embedded_rgb(img_info: EmbeddedImageInfo) -> np.ndarray | None:
    if not img_info.raw_bytes or img_info.width < 64 or img_info.height < 64:
        return None
    try:
        with Image.open(io.BytesIO(img_info.raw_bytes)) as img:
            return np.asarray(img.convert("RGB"), dtype=np.uint8)
    except Exception:
        return None


def analyze_radial_spectral_rolloff(rgb: np.ndarray) -> tuple[bool, dict[str, float]]:
    """Zero-weight CPU (< 30 ms) radial-FFT spectral roll-off & periodic peak check.

    Detects unnaturally steep high-frequency spectral collapse or strong periodic
    upsampling peaks in photographic / raster regions while ignoring flat white
    digital vector PDFs.
    """
    h, w = rgb.shape[:2]
    n = min(256, h, w)
    if n < 64:
        return False, {"radial_slope": 0.0, "high_freq_excess": 0.0, "hf_energy_ratio": 0.0}

    y0 = (h - n) // 2
    x0 = (w - n) // 2
    crop = rgb[y0 : y0 + n, x0 : x0 + n]
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY).astype(np.float32)

    # Guard: skip flat white-paper digital vector pages where spectral roll-off is meaningless.
    if float(np.std(gray)) < 10.0 or float(np.median(gray)) > 235.0:
        return False, {"radial_slope": 0.0, "high_freq_excess": 0.0, "hf_energy_ratio": 0.0}

    win_1d = np.hanning(n).astype(np.float32)
    windowed = (gray - float(gray.mean())) * np.outer(win_1d, win_1d)
    mag = np.abs(np.fft.fftshift(np.fft.fft2(windowed)))
    log_power = np.log1p(mag * mag).astype(np.float32)

    cy, cx = n // 2, n // 2
    yy, xx = np.ogrid[:n, :n]
    radius = np.rint(np.hypot(yy - cy, xx - cx)).astype(np.int32)
    max_r = n // 2 - 1

    radial_profile = np.zeros(max_r + 1, dtype=np.float32)
    radial_p98 = np.zeros(max_r + 1, dtype=np.float32)
    for r in range(1, max_r + 1):
        ring = log_power[radius == r]
        if ring.size:
            radial_profile[r] = float(ring.mean())
            radial_p98[r] = float(np.percentile(ring, 98))

    r_start = max(4, int(0.12 * max_r))
    r_mid = max(r_start + 4, int(0.50 * max_r))
    r_end = max(r_mid + 4, int(0.88 * max_r))

    radii = np.arange(r_start, r_end, dtype=np.float32)
    log_r = np.log(radii)
    prof_slice = radial_profile[r_start:r_end]

    # Two-pass outlier-trimmed power-law fit in log-frequency space so sharp periodic spikes
    # cannot pull up their own baseline.
    slope, intercept = np.polyfit(log_r, prof_slice, 1)
    first_res = prof_slice - (slope * log_r + intercept)
    first_mad = max(float(np.median(np.abs(first_res - float(np.median(first_res))))), 0.12)
    inliers = first_res <= (float(np.median(first_res)) + 2.5 * 1.4826 * first_mad)
    if int(inliers.sum()) >= 8:
        slope, intercept = np.polyfit(log_r[inliers], prof_slice[inliers], 1)

    # Measure high-frequency spike excess on radial p98 envelope (sensitive to GAN/diffusion
    # periodic upsampling peaks while invariant to isotropic natural noise).
    p98_slice = radial_p98[r_start:r_end]
    p98_slope, p98_intercept = np.polyfit(log_r, p98_slice, 1)
    p98_res0 = p98_slice - (p98_slope * log_r + p98_intercept)
    p98_mad0 = max(float(np.median(np.abs(p98_res0 - float(np.median(p98_res0))))), 0.15)
    p98_inliers = p98_res0 <= (float(np.median(p98_res0)) + 2.5 * 1.4826 * p98_mad0)
    if int(p98_inliers.sum()) >= 8:
        p98_slope, p98_intercept = np.polyfit(log_r[p98_inliers], p98_slice[p98_inliers], 1)

    p98_residuals = p98_slice - (p98_slope * log_r + p98_intercept)
    hf_residuals = p98_residuals[r_mid - r_start :]
    inlier_res = p98_residuals[p98_inliers] if int(p98_inliers.sum()) >= 8 else p98_residuals
    res_med = float(np.median(inlier_res))
    res_mad = max(float(np.median(np.abs(inlier_res - res_med))), 0.15)
    hf_peak_z = (
        float((hf_residuals.max() - res_med) / (1.4826 * res_mad)) if hf_residuals.size else 0.0
    )

    low_energy = float(radial_profile[r_start:r_mid].mean())
    high_energy = float(radial_profile[r_mid:r_end].mean())
    hf_ratio = high_energy / max(low_energy, 1e-3)

    # Anomaly: extreme high-frequency spectral spike or severe abnormal roll-off collapse.
    anomalous = hf_peak_z >= 7.0 or (float(slope) < -4.2 and hf_ratio < 0.25)
    metrics = {
        "radial_slope": round(float(slope), 4),
        "high_freq_excess": round(hf_peak_z, 3),
        "hf_energy_ratio": round(hf_ratio, 4),
    }
    return anomalous, metrics


def analyze_genai_spectral(
    document: NormalizedDocument,
    *,
    max_pages: int = 5,
) -> DetectorResult:
    """Run zero-weight CPU radial-FFT spectral roll-off check emitting ``contextual`` priors."""
    findings: list[FraudFinding] = []

    # Inspect embedded raster images first (photos inside PDFs), else standalone raster pages.
    inspected_pages: set[int] = set()
    for emb in document.embedded_images:
        if emb.page > max_pages or emb.page in inspected_pages:
            continue
        rgb = _decode_embedded_rgb(emb)
        if rgb is None:
            continue
        anomalous, metrics = analyze_radial_spectral_rolloff(rgb)
        if anomalous:
            inspected_pages.add(emb.page)
            findings.append(
                FraudFinding(
                    detector="genai_spectral",
                    tier=3,
                    code="GENAI_SPECTRAL_ANOMALY",
                    severity="low",
                    title="Anomalous radial-FFT spectral roll-off (contextual prior)",
                    detail=(
                        f"Page {emb.page} image exhibits unusual high-frequency radial spectrum "
                        f"(slope={metrics['radial_slope']:.2f}, excess={metrics['high_freq_excess']:.1f})."
                    ),
                    page=emb.page,
                    bbox=emb.bbox or (0.0, 0.0, 1.0, 1.0),
                    signal_class="contextual",
                    signal_family="genai_synthetic",
                    confidence=0.40,
                    evidence_data={"kind": "genai_spectral", **metrics},
                )
            )

    if not document.is_pdf:
        for page_num, rgb in enumerate(document.pages_rgb[:max_pages], start=1):
            if page_num in inspected_pages:
                continue
            anomalous, metrics = analyze_radial_spectral_rolloff(rgb)
            if anomalous:
                findings.append(
                    FraudFinding(
                        detector="genai_spectral",
                        tier=3,
                        code="GENAI_SPECTRAL_ANOMALY",
                        severity="low",
                        title="Anomalous radial-FFT spectral roll-off (contextual prior)",
                        detail=(
                            f"Page {page_num} exhibits unusual high-frequency radial spectrum "
                            f"(slope={metrics['radial_slope']:.2f}, excess={metrics['high_freq_excess']:.1f})."
                        ),
                        page=page_num,
                        bbox=(0.0, 0.0, 1.0, 1.0),
                        signal_class="contextual",
                        signal_family="genai_synthetic",
                        confidence=0.40,
                        evidence_data={"kind": "genai_spectral", **metrics},
                    )
                )

    return DetectorResult(findings=findings)


class OnnxGenAiDetector:
    """Air-gapped ONNX GenAI & ID portrait PAD detector conforming to ``GenAiDetector``.

    - Primary GenAI model: ``OwensLab/commfor-model-384`` (MIT) or ``RINE`` (Apache-2.0)
    - Optional secondary ensemble GenAI model (e.g., ``RINE`` paired with ``commfor-model-384``)
    - Optional ID portrait PAD model: ``MiniFASNetV2`` (Apache-2.0)
    """

    name: str = "genai_detector"
    tier: int = 3

    def __init__(
        self,
        model_path: str | None = None,
        *,
        input_size: int = 384,
        threshold: float = 0.65,
        session: Any | None = None,
        model_name: str = "commfor_384",
        secondary_session: Any | None = None,
        secondary_input_size: int = 224,
        secondary_model_name: str = "rine",
        kyc_pad_model_path: str | None = None,
        kyc_pad_session: Any | None = None,
        kyc_pad_input_size: int = 80,
        kyc_pad_threshold: float = 0.65,
        enable_spectral_prior: bool = True,
    ) -> None:
        self._model_path = model_path
        self._input_size = max(64, int(input_size))
        self._threshold = float(threshold)
        self._session = session
        self._model_name = model_name
        self._secondary_session = secondary_session
        self._secondary_input_size = max(64, int(secondary_input_size))
        self._secondary_model_name = secondary_model_name
        self._kyc_pad_model_path = kyc_pad_model_path
        self._kyc_pad_session = kyc_pad_session
        self._kyc_pad_input_size = max(32, int(kyc_pad_input_size))
        self._kyc_pad_threshold = float(kyc_pad_threshold)
        self._enable_spectral_prior = enable_spectral_prior

    def _has_genai_model(self) -> bool:
        return (
            self._session is not None
            or self._secondary_session is not None
            or bool(self._model_path and Path(self._model_path).is_file())
        )

    def _has_kyc_pad_model(self) -> bool:
        return self._kyc_pad_session is not None or bool(
            self._kyc_pad_model_path and Path(self._kyc_pad_model_path).is_file()
        )

    def is_available(self) -> bool:
        """Return True when at least one ONNX GenAI or KYC PAD session is configured."""
        return self._has_genai_model() or self._has_kyc_pad_model()

    def _load_ort_session(self, path: str) -> Any:
        available = ort.get_available_providers()
        providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in available]
        return ort.InferenceSession(path, providers=providers or ["CPUExecutionProvider"])

    def _get_genai_session(self) -> Any | None:
        if self._session is not None:
            return self._session
        if not self._model_path or not Path(self._model_path).is_file():
            return None
        self._session = self._load_ort_session(self._model_path)
        return self._session

    def _get_kyc_pad_session(self) -> Any | None:
        if self._kyc_pad_session is not None:
            return self._kyc_pad_session
        if not self._kyc_pad_model_path or not Path(self._kyc_pad_model_path).is_file():
            return None
        self._kyc_pad_session = self._load_ort_session(self._kyc_pad_model_path)
        return self._kyc_pad_session

    def _score_genai_crop(self, rgb: np.ndarray) -> tuple[float, dict[str, float]]:
        scores: dict[str, float] = {}
        primary = self._get_genai_session()
        if primary is not None:
            inp_name = primary.get_inputs()[0].name
            tensor = _prepare_classifier_tensor(rgb, self._input_size)
            out = primary.run(None, {inp_name: tensor})
            scores[self._model_name] = _extract_binary_probability(out[0], positive_index=1)

        if self._secondary_session is not None:
            inp_name = self._secondary_session.get_inputs()[0].name
            tensor = _prepare_classifier_tensor(rgb, self._secondary_input_size)
            out = self._secondary_session.run(None, {inp_name: tensor})
            scores[self._secondary_model_name] = _extract_binary_probability(
                out[0], positive_index=1
            )

        if not scores:
            return 0.0, scores
        return float(np.mean(list(scores.values()))), scores

    def _score_kyc_portrait(self, rgb: np.ndarray) -> float:
        pad_session = self._get_kyc_pad_session()
        if pad_session is None:
            return 0.0
        inp_name = pad_session.get_inputs()[0].name
        tensor = _prepare_minifas_tensor(rgb, self._kyc_pad_input_size)
        out = pad_session.run(None, {inp_name: tensor})
        # MiniFASNetV2 outputs spoof/real logits; positive_index=1 corresponds to spoof class.
        return _extract_binary_probability(out[0], positive_index=1)

    def _iter_crops(
        self,
        document: NormalizedDocument,
        *,
        max_pages: int,
    ) -> list[tuple[int, np.ndarray, tuple[float, float, float, float], str]]:
        crops: list[tuple[int, np.ndarray, tuple[float, float, float, float], str]] = []
        for emb in document.embedded_images:
            if emb.page > max_pages:
                continue
            rgb = _decode_embedded_rgb(emb)
            if rgb is not None:
                crops.append((emb.page, rgb, emb.bbox or (0.0, 0.0, 1.0, 1.0), "xobject"))

        for page_num, rgb in enumerate(document.pages_rgb[:max_pages], start=1):
            # Avoid duplicate full-page inference when standalone raster already yielded an identical crop.
            if not document.is_pdf and any(c[0] == page_num for c in crops):
                continue
            crops.append((page_num, rgb, (0.0, 0.0, 1.0, 1.0), "page"))
        return crops

    def analyze_document_sync(
        self,
        document: NormalizedDocument,
        *,
        max_pages: int = 5,
    ) -> DetectorResult:
        """Run commercial-safe GenAI neural screening, optional KYC PAD, and spectral prior."""
        findings: list[FraudFinding] = []
        crops = self._iter_crops(document, max_pages=max_pages)

        # 1. Neural GenAI classification (commfor-model-384 / RINE) — corroborating only!
        if self._has_genai_model():
            best_by_page: dict[
                int, tuple[float, dict[str, float], tuple[float, float, float, float], str]
            ] = {}
            for page_num, rgb, bbox, source in crops:
                prob, model_scores = self._score_genai_crop(rgb)
                if prob >= self._threshold:
                    prev = best_by_page.get(page_num)
                    if prev is None or prob > prev[0]:
                        best_by_page[page_num] = (prob, model_scores, bbox, source)

            for page_num, (prob, model_scores, bbox, source) in sorted(best_by_page.items()):
                findings.append(
                    FraudFinding(
                        detector=self.name,
                        tier=3,
                        code="GENAI_NEURAL_SYNTHETIC",
                        severity="high" if prob >= 0.80 else "medium",
                        title="Potential AI-generated / synthetic visual content",
                        detail=(
                            f"Page {page_num} ({source}) scored {prob:.2f} synthetic probability "
                            f"(threshold={self._threshold:.2f})."
                        ),
                        page=page_num,
                        bbox=bbox,
                        signal_class="corroborating",
                        signal_family="genai_synthetic",
                        confidence=round(min(0.90, max(0.55, prob)), 4),
                        evidence_data={
                            "kind": "genai_synthetic",
                            "source": source,
                            "synthetic_probability": round(prob, 4),
                            "model_scores": {k: round(v, 4) for k, v in model_scores.items()},
                            "threshold": self._threshold,
                        },
                    )
                )

        # 2. Optional MiniFASNetV2 (Apache-2.0) portrait presentation-attack detection.
        if self._has_kyc_pad_model():
            pad_best_by_page: dict[int, tuple[float, tuple[float, float, float, float], str]] = {}
            for page_num, rgb, bbox, source in crops:
                h, w = rgb.shape[:2]
                if h < 48 or w < 48:
                    continue
                spoof_prob = self._score_kyc_portrait(rgb)
                if spoof_prob >= self._kyc_pad_threshold:
                    prev = pad_best_by_page.get(page_num)
                    if prev is None or spoof_prob > prev[0]:
                        pad_best_by_page[page_num] = (spoof_prob, bbox, source)

            for page_num, (spoof_prob, bbox, source) in sorted(pad_best_by_page.items()):
                findings.append(
                    FraudFinding(
                        detector=self.name,
                        tier=3,
                        code="KYC_PORTRAIT_SPOOF",
                        severity="high",
                        title="Potential ID portrait replay or print spoof detected",
                        detail=(
                            f"Page {page_num} ({source}) MiniFASNetV2 PAD scored {spoof_prob:.2f} "
                            f"(threshold={self._kyc_pad_threshold:.2f})."
                        ),
                        page=page_num,
                        bbox=bbox,
                        signal_class="corroborating",
                        signal_family="kyc_spoof",
                        confidence=round(min(0.90, max(0.60, spoof_prob)), 4),
                        evidence_data={
                            "kind": "kyc_portrait_pad",
                            "model": "MiniFASNetV2",
                            "source": source,
                            "spoof_probability": round(spoof_prob, 4),
                            "threshold": self._kyc_pad_threshold,
                        },
                    )
                )

        # 3. Lightweight CPU radial-FFT spectral roll-off contextual prior (< 30 ms).
        if self._enable_spectral_prior:
            spectral_res = analyze_genai_spectral(document, max_pages=max_pages)
            findings.extend(spectral_res.findings)

        return DetectorResult(findings=findings)
