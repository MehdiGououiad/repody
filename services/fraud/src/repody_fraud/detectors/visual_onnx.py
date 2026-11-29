"""Tier-3 tiled high-resolution commercial-safe ONNX tampering localizer.

Supports air-gapped ONNX Runtime inference for commercial-safe neural image
manipulation localization models:
- ``CAT-Net v2`` (Apache-2.0 code / CC-BY-4.0 weights; dual-stream RGB + 8x8 DCT tensor feed)
- ``SAFIRE`` (Apache-2.0 code / CC-BY-4.0 weights; single-stream RGB multi-source localizer)

Uses overlapping native-DPI tiling (default 512x512 with stride 384 and raised-cosine
border blending) instead of destructive full-page downscaling so single-digit financial
edits (e.g., ``$1,000 -> $9,000``) preserve full native pixel resolution.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime as ort
from scipy.fft import dct

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_fraud.detectors.ingest import NormalizedDocument, normalize_document
from repody_fraud.detectors.render import (
    contours_to_normalized_bboxes,
    render_heatmap_overlay,
)
from repody_fraud.schemas.analyses import DetectorResult, GeneratedEvidence

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def _sigmoid(arr: np.ndarray) -> np.ndarray:
    clipped = np.clip(arr, -30.0, 30.0)
    return 1.0 / (1.0 + np.exp(-clipped))


def _softmax_foreground(logits_2ch: np.ndarray) -> np.ndarray:
    shifted = logits_2ch - np.max(logits_2ch, axis=0, keepdims=True)
    exp_vals = np.exp(np.clip(shifted, -30.0, 30.0))
    return exp_vals[1] / np.maximum(exp_vals[0] + exp_vals[1], 1e-6)


def _build_blend_window(tile_size: int, stride: int) -> np.ndarray:
    """Create a 2D raised-cosine plateau window for seamless overlapping tile blending."""
    overlap = max(0, tile_size - stride)
    taper = min(overlap // 2, tile_size // 4)
    if taper < 2:
        return np.ones((tile_size, tile_size), dtype=np.float32)

    ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, taper, dtype=np.float32)))
    win_1d = np.ones(tile_size, dtype=np.float32)
    win_1d[:taper] = np.maximum(ramp, 1e-3)
    win_1d[-taper:] = np.maximum(ramp[::-1], 1e-3)
    return np.outer(win_1d, win_1d).astype(np.float32)


def _tile_starts(length: int, tile_size: int, stride: int) -> list[int]:
    if length <= tile_size:
        return [0]
    starts = list(range(0, length - tile_size + 1, stride))
    last_start = length - tile_size
    if starts[-1] != last_start:
        starts.append(last_start)
    return starts


def _prepare_rgb_tensor(tile_rgb: np.ndarray) -> np.ndarray:
    norm = (tile_rgb.astype(np.float32) / 255.0 - _IMAGENET_MEAN) / _IMAGENET_STD
    return np.transpose(norm, (2, 0, 1))[np.newaxis, ...].astype(np.float32)


def _prepare_dct_tensor(tile_rgb: np.ndarray, *, target_channels: int = 1) -> np.ndarray:
    """Compute normalized 8x8 luminance block DCT coefficient volume for CAT-Net v2 dual-stream."""
    gray = cv2.cvtColor(tile_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) - 128.0
    h, w = gray.shape
    bh = (h // 8) * 8
    bw = (w // 8) * 8
    dct_map = np.zeros((h, w), dtype=np.float32)
    if bh >= 8 and bw >= 8:
        blocks = gray[:bh, :bw].reshape(bh // 8, 8, bw // 8, 8).transpose(0, 2, 1, 3)
        coeffs = np.asarray(
            dct(np.asarray(dct(blocks, axis=-1, norm="ortho")), axis=-2, norm="ortho"),
            dtype=np.float32,
        )
        dct_map[:bh, :bw] = coeffs.transpose(0, 2, 1, 3).reshape(bh, bw)

    clipped = np.clip(dct_map, -20.0, 20.0) / 20.0
    if target_channels <= 1:
        return clipped[np.newaxis, np.newaxis, :, :].astype(np.float32)

    # One-hot / multi-channel histogram encoding expected by CAT-Net v2 DCT volume streams.
    quant = np.clip(np.rint(np.abs(dct_map)).astype(np.int32), 0, target_channels - 1)
    vol = np.zeros((1, target_channels, h, w), dtype=np.float32)
    for ch in range(target_channels):
        vol[0, ch] = (quant == ch).astype(np.float32)
    return vol


def _extract_prob_map(raw_output: np.ndarray, tile_size: int) -> np.ndarray:
    arr = np.asarray(raw_output, dtype=np.float32)
    if arr.ndim == 4:
        arr = arr[0]
    if arr.ndim == 3:
        if arr.shape[0] == 2:
            prob = (
                arr[1]
                if (float(arr.min()) >= 0.0 and float(arr.max()) <= 1.0)
                else _softmax_foreground(arr)
            )
        else:
            channel = arr[0]
            prob = (
                channel
                if (float(channel.min()) >= 0.0 and float(channel.max()) <= 1.0)
                else _sigmoid(channel)
            )
    elif arr.ndim == 2:
        prob = arr if (float(arr.min()) >= 0.0 and float(arr.max()) <= 1.0) else _sigmoid(arr)
    else:
        prob = np.zeros((tile_size, tile_size), dtype=np.float32)

    if prob.shape != (tile_size, tile_size):
        prob = cv2.resize(prob, (tile_size, tile_size), interpolation=cv2.INTER_LINEAR)
    return np.clip(prob, 0.0, 1.0).astype(np.float32)


def _infer_secondary_channels(input_meta: Any) -> int:
    shape = getattr(input_meta, "shape", None)
    if isinstance(shape, (list, tuple)) and len(shape) >= 2 and isinstance(shape[1], int):
        return max(1, min(int(shape[1]), 32))
    return 1


class OnnxTamperingDetector:
    """Air-gapped tiled ONNX tampering localizer (CAT-Net v2 / SAFIRE).

    Conforms to ``repody_fraud.app.ports.VisualTamperingDetector`` and remains
    backward-compatible with ``analyze_sync(artifact, data)`` and ``analyze(...)``.
    """

    name: str = "visual_onnx"
    tier: int = 3

    def __init__(
        self,
        model_path: str | None = None,
        *,
        tile_size: int = 512,
        tile_stride: int = 384,
        input_size: int | None = None,
        threshold: float = 0.42,
        min_tamper_area_px: int = 24,
        min_tamper_ratio: float = 0.0002,
        session: Any | None = None,
        model_name: str = "visual_onnx",
    ) -> None:
        self.name = model_name
        self._model_path = model_path
        resolved_tile = input_size if input_size is not None else tile_size
        self._tile_size = max(64, int(resolved_tile))
        self._tile_stride = max(32, min(int(tile_stride), self._tile_size))
        self._threshold = float(threshold)
        self._min_tamper_area_px = max(8, int(min_tamper_area_px))
        self._min_tamper_ratio = float(min_tamper_ratio)
        self._session = session

    def is_available(self) -> bool:
        """Return True when an ONNX session is injected or a local weight file exists."""
        if self._session is not None:
            return True
        return bool(self._model_path and Path(self._model_path).is_file())

    def _get_session(self) -> Any | None:
        if self._session is not None:
            return self._session
        if not self._model_path or not Path(self._model_path).is_file():
            return None
        available = ort.get_available_providers()
        providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in available]
        self._session = ort.InferenceSession(
            self._model_path,
            providers=providers or ["CPUExecutionProvider"],
        )
        return self._session

    def _run_tile(
        self, session: Any, session_inputs: list[Any], tile_rgb: np.ndarray
    ) -> np.ndarray:
        feed: dict[str, np.ndarray] = {session_inputs[0].name: _prepare_rgb_tensor(tile_rgb)}
        if len(session_inputs) >= 2:
            dct_channels = _infer_secondary_channels(session_inputs[1])
            feed[session_inputs[1].name] = _prepare_dct_tensor(
                tile_rgb,
                target_channels=dct_channels,
            )
        outputs = session.run(None, feed)
        return _extract_prob_map(outputs[0], self._tile_size)

    def _predict_page_tiled(
        self,
        session: Any,
        session_inputs: list[Any],
        rgb: np.ndarray,
    ) -> tuple[np.ndarray, int]:
        """Run overlapping native-DPI tiling with raised-cosine blending across a full page."""
        h, w = rgb.shape[:2]
        ts = self._tile_size
        stride = self._tile_stride

        # Pad smaller pages at native 1:1 resolution instead of stretching/downscaling.
        pad_h = max(0, ts - h)
        pad_w = max(0, ts - w)
        padded = (
            np.pad(rgb, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
            if (pad_h > 0 or pad_w > 0)
            else rgb
        )
        ph, pw = padded.shape[:2]

        ys = _tile_starts(ph, ts, stride)
        xs = _tile_starts(pw, ts, stride)
        window = _build_blend_window(ts, stride)

        prob_accum = np.zeros((ph, pw), dtype=np.float32)
        weight_accum = np.zeros((ph, pw), dtype=np.float32)
        tiles_evaluated = 0

        for y0 in ys:
            for x0 in xs:
                tile = padded[y0 : y0 + ts, x0 : x0 + ts]
                tile_prob = self._run_tile(session, session_inputs, tile)
                prob_accum[y0 : y0 + ts, x0 : x0 + ts] += tile_prob * window
                weight_accum[y0 : y0 + ts, x0 : x0 + ts] += window
                tiles_evaluated += 1

        stitched = prob_accum / np.maximum(weight_accum, 1e-6)
        return stitched[:h, :w], tiles_evaluated

    def analyze_document_sync(
        self,
        document: NormalizedDocument,
        *,
        max_pages: int = 5,
    ) -> DetectorResult:
        """Run tiled neural tampering localization synchronously on a ``NormalizedDocument``."""
        session = self._get_session()
        if session is None:
            return DetectorResult()

        session_inputs = list(session.get_inputs())
        if not session_inputs:
            return DetectorResult()

        findings: list[FraudFinding] = []
        evidence: list[tuple[int, GeneratedEvidence]] = []

        for page_num, rgb in enumerate(document.pages_rgb[:max_pages], start=1):
            prob_map, tiles_evaluated = self._predict_page_tiled(session, session_inputs, rgb)
            binary = (prob_map >= self._threshold).astype(np.uint8) * 255
            boxes = contours_to_normalized_bboxes(
                binary,
                min_area=self._min_tamper_area_px,
                limit=5,
            )
            tamper_ratio = float((prob_map >= self._threshold).mean())
            if not boxes or tamper_ratio < self._min_tamper_ratio:
                continue

            peak_prob = float(prob_map.max())
            confidence = round(min(0.94, max(0.55, peak_prob)), 4)
            heatmap_png = render_heatmap_overlay(rgb, prob_map)
            idx = len(findings)
            findings.append(
                FraudFinding(
                    detector=self.name,
                    tier=3,
                    code="VISUAL_NEURAL_TAMPERING",
                    severity="high" if tamper_ratio < 0.10 else "critical",
                    title="Neural pixel manipulation hotspot localized",
                    detail=(
                        f"Page {page_num} flagged {tamper_ratio * 100:.2f}% area "
                        f"(peak={peak_prob:.2f}, threshold={self._threshold:.2f}, "
                        f"tiles={tiles_evaluated})."
                    ),
                    page=page_num,
                    bbox=boxes[0],
                    signal_class="corroborating",
                    signal_family="visual_neural",
                    confidence=confidence,
                    evidence_data={
                        "kind": "visual_neural",
                        "model": self.name,
                        "threshold": self._threshold,
                        "tamper_ratio": round(tamper_ratio, 6),
                        "peak_probability": round(peak_prob, 4),
                        "tiles_evaluated": tiles_evaluated,
                        "dual_stream_dct": len(session_inputs) >= 2,
                        "bboxes": [list(b) for b in boxes],
                    },
                )
            )
            evidence.append(
                (
                    idx,
                    GeneratedEvidence(
                        kind="forensic_heatmap",
                        mime_type="image/png",
                        data=heatmap_png,
                        file_name=f"neural-heatmap-p{page_num}.png",
                    ),
                )
            )

        return DetectorResult(findings=findings, evidence=evidence)

    def analyze_sync(
        self,
        artifact: ArtifactRef,
        data: bytes,
        *,
        max_pages: int = 5,
    ) -> DetectorResult:
        """Backward-compatible synchronous entrypoint accepting raw bytes."""
        if not self.is_available():
            return DetectorResult()
        document = normalize_document(artifact, data, max_pages=max_pages, dpi=150)
        return self.analyze_document_sync(document, max_pages=max_pages)

    async def analyze(
        self,
        artifact: ArtifactRef,
        data: bytes,
        context: dict[str, Any],
    ) -> list[FraudFinding]:
        max_pages = int(context.get("max_pages", 5))
        result = await asyncio.to_thread(
            self.analyze_sync,
            artifact,
            data,
            max_pages=max_pages,
        )
        return result.findings
