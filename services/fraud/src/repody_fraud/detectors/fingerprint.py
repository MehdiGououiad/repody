"""Perceptual image/page fingerprinting (64-bit pHash/dHash and 256-bit DCT PDQ)."""

from __future__ import annotations

import imagehash
import numpy as np
from PIL import Image
from scipy.fft import dct

from repody_fraud.detectors.render import render_pages_rgb
from repody_fraud.schemas.analyses import PageFingerprint

_PDQ_SIGNS = np.array([(-1.0) ** k for k in range(1, 17)], dtype=np.float64)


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
