"""Perceptual image/page fingerprinting (64-bit pHash/dHash and 256-bit DCT PDQ)."""

from __future__ import annotations

import imagehash
import numpy as np
from PIL import Image
from scipy.fft import dct

from repody_fraud.detectors.render import render_pages_rgb
from repody_fraud.schemas.analyses import PageFingerprint


def _hash_to_bitstring(value: imagehash.ImageHash) -> str:
    bits = value.hash.flatten()
    bitstring = "".join("1" if bool(bit) else "0" for bit in bits)
    return bitstring.ljust(64, "0")[:64]


def _rgb_to_pdq_dct_block(rgb: np.ndarray) -> np.ndarray:
    """Downsample ``rgb`` to 64x64 luma before DCT to avoid full-resolution float64 spikes."""
    arr = np.asarray(rgb)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        pil_luma = Image.fromarray(np.asarray(arr[:, :, :3], dtype=np.uint8), mode="RGB").convert(
            "L"
        )
    elif arr.ndim == 2:
        pil_luma = Image.fromarray(np.asarray(arr, dtype=np.uint8), mode="L")
    else:
        raise ValueError("Expected an HxW or HxWx3 image array for PDQ hashing.")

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
    """Compute a 256-bit DCT PDQ perceptual hash bitstring (Meta PDQ design)."""
    block = _rgb_to_pdq_dct_block(rgb)
    return _dct_block_to_bits(block)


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
