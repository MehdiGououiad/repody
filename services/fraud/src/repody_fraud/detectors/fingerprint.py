"""Perceptual image/page fingerprinting (64-bit pHash/dHash, 256-bit DCT PDQ, and ONNX embeddings)."""

from __future__ import annotations

from typing import Any

import imagehash
import numpy as np
from PIL import Image
from scipy.fft import dct

from repody_fraud.detectors.render import render_pages_rgb
from repody_fraud.schemas.analyses import PageFingerprint

_PDQ_SIGNS = np.array([(-1.0) ** k for k in range(1, 17)], dtype=np.float64)
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def _hash_to_bitstring(value: imagehash.ImageHash) -> str:
    bits = value.hash.flatten()
    bitstring = "".join("1" if bool(bit) else "0" for bit in bits)
    return bitstring.ljust(64, "0")[:64]


def hamming_distance_bits(a: str, b: str) -> int:
    """Compute bitwise Hamming distance between equal-length ``0``/``1`` bitstrings."""
    if len(a) != len(b):
        raise ValueError("Bitstrings must have equal length.")
    return sum(ch_a != ch_b for ch_a, ch_b in zip(a, b, strict=True))


def hamming_distance(bits_a: str, bits_b: str) -> int:
    """Compute bitwise Hamming distance between equal-length ``0``/``1`` bitstrings."""
    return hamming_distance_bits(bits_a, bits_b)


def _rgb_to_pdq_dct_block(rgb: np.ndarray) -> np.ndarray:
    """Downsample ``rgb`` to 64x64 luma and extract the 16x16 low-frequency 2D DCT-II block."""
    arr = np.asarray(rgb)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        luma = (
            0.299 * arr[:, :, 0].astype(np.float64)
            + 0.587 * arr[:, :, 1].astype(np.float64)
            + 0.114 * arr[:, :, 2].astype(np.float64)
        )
    elif arr.ndim == 2:
        luma = arr.astype(np.float64)
    else:
        raise ValueError("Expected an HxW or HxWx3 image array for PDQ hashing.")

    pil_luma = Image.fromarray(np.clip(luma, 0.0, 255.0).astype(np.float32), mode="F")
    resized = np.asarray(
        pil_luma.resize((64, 64), Image.Resampling.BILINEAR),
        dtype=np.float64,
    )
    dct_rows = np.asarray(dct(resized, axis=0, type=2, norm="ortho"), dtype=np.float64)
    dct_2d = np.asarray(dct(dct_rows, axis=1, type=2, norm="ortho"), dtype=np.float64)
    return dct_2d[1:17, 1:17]


def _dct_block_to_bits(block: np.ndarray) -> str:
    flat = block.reshape(-1)
    med = float(np.median(flat))
    return "".join("1" if float(v) > med else "0" for v in flat)


def compute_pdq_bits(rgb: np.ndarray) -> str:
    """Compute a pure-Python 256-bit DCT PDQ perceptual hash bitstring (Meta PDQ design)."""
    block = _rgb_to_pdq_dct_block(rgb)
    return _dct_block_to_bits(block)


def compute_pdq_dihedral_bits(rgb: np.ndarray) -> tuple[str, ...]:
    """Compute all 8 D4 dihedral (rotation/flip) 256-bit PDQ hashes in a single DCT pass.

    Order: ``(orig, rot90, rot180, rot270, fliplr, flipud, transpose, anti_transpose)``.
    """
    b = _rgb_to_pdq_dct_block(rgb)
    row_s = _PDQ_SIGNS[:, None]
    col_s = _PDQ_SIGNS[None, :]
    bt = b.T

    variants = (
        b,  # 0 deg
        bt * row_s,  # 90 deg CCW (flipud(transpose))
        b * row_s * col_s,  # 180 deg
        bt * col_s,  # 270 deg CCW (fliplr(transpose))
        b * col_s,  # horizontal flip
        b * row_s,  # vertical flip
        bt,  # main-diagonal transpose
        bt * row_s * col_s,  # anti-diagonal transpose
    )
    return tuple(_dct_block_to_bits(v) for v in variants)


def min_pdq_dihedral_distance(
    dihedral_hashes: tuple[str, ...] | list[str], target_bits: str
) -> int:
    """Return the minimum 256-bit Hamming distance across all 8 dihedral PDQ orientations."""
    if not dihedral_hashes:
        raise ValueError("dihedral_hashes must not be empty.")
    return min(hamming_distance_bits(h, target_bits) for h in dihedral_hashes)


def _positive_dim(value: Any, fallback: int) -> int:
    return value if isinstance(value, int) and value > 0 else fallback


def _resolve_onnx_input_layout(shape: list[Any], default_size: int) -> tuple[int, int, bool]:
    if len(shape) != 4:
        return default_size, default_size, False
    if shape[-1] == 3 and shape[1] != 3:
        return (
            _positive_dim(shape[1], default_size),
            _positive_dim(shape[2], default_size),
            True,
        )
    return (
        _positive_dim(shape[2], default_size),
        _positive_dim(shape[3], default_size),
        False,
    )


def _prepare_onnx_batch(
    rgb: np.ndarray,
    target_w: int,
    target_h: int,
    *,
    channels_last: bool,
) -> np.ndarray:
    pil_img = Image.fromarray(np.asarray(rgb, dtype=np.uint8)).convert("RGB")
    resized = pil_img.resize((target_w, target_h), Image.Resampling.BICUBIC)
    tensor = (np.asarray(resized, dtype=np.float32) / 255.0 - _IMAGENET_MEAN) / _IMAGENET_STD
    if channels_last:
        batch = np.expand_dims(tensor, axis=0)
    else:
        batch = np.expand_dims(np.transpose(tensor, (2, 0, 1)), axis=0)
    return batch.astype(np.float32)


def _normalize_onnx_output(raw_output: Any) -> list[float] | None:
    vec = np.asarray(raw_output, dtype=np.float32)
    if vec.ndim > 2:
        # Pool token sequence if model outputs [B, tokens, dim] (e.g., ViT/DINOv2 CLS token).
        vec = vec[:, 0, :]
    flat = vec.reshape(-1)
    if flat.size == 0:
        return None
    norm = float(np.linalg.norm(flat))
    if norm > 1e-12:
        flat = flat / norm
    return [round(float(v), 6) for v in flat.tolist()]


def compute_visual_embedding_onnx(
    rgb: np.ndarray,
    session: Any,
    *,
    input_size: int = 224,
) -> list[float] | None:
    """Compute an L2-normalized dense visual layout embedding via an injected ONNX session.

    Pure helper: never imports settings or loads weights from disk. Returns ``None`` when
    ``session`` is ``None`` or inference fails.
    """
    if session is None:
        return None
    try:
        inputs = session.get_inputs()
        if not inputs:
            return None
        input_meta = inputs[0]
        input_name = str(input_meta.name)
        shape = list(getattr(input_meta, "shape", []) or [])
        target_h, target_w, channels_last = _resolve_onnx_input_layout(shape, input_size)
        batch = _prepare_onnx_batch(rgb, target_w, target_h, channels_last=channels_last)
        outputs = session.run(None, {input_name: batch})
        if not outputs:
            return None
        return _normalize_onnx_output(outputs[0])
    except Exception:
        return None


def compute_page_hashes(rgb: np.ndarray, *, page: int = 1) -> PageFingerprint:
    """Compute 64-bit pHash and dHash ``PageFingerprint`` for a single RGB page array."""
    img = Image.fromarray(np.asarray(rgb, dtype=np.uint8))
    return PageFingerprint(
        page=page,
        phash_bits=_hash_to_bitstring(imagehash.phash(img)),
        dhash_bits=_hash_to_bitstring(imagehash.dhash(img)),
    )


def compute_document_fingerprints(
    data: bytes,
    mime_type: str,
    *,
    max_pages: int = 10,
) -> list[PageFingerprint]:
    """Render document pages and compute 64-bit pHash and dHash bitstrings."""
    pages = render_pages_rgb(data, mime_type, max_pages=max_pages, dpi=100)
    return [compute_page_hashes(rgb, page=page_num) for page_num, rgb in enumerate(pages, start=1)]
