"""Offline C2PA Content Credentials verification via ``c2pa-python`` (v0.39+ Context API).

Runs strictly offline (``remote_manifest_fetch=False``, ``ocsp_fetch=False``):
- Missing credentials are neutral (zero findings).
- Tampered asset hash or broken COSE claim signature emits ``C2PA_INTEGRITY_INVALID`` (hard).
- Valid manifest declaring generative AI emits ``C2PA_AI_GENERATED_DISCLOSED`` and goes to review:
  ``high`` when the whole media is generated (``trainedAlgorithmicMedia``), ``medium`` when only
  parts are (``compositeWithTrainedAlgorithmicMedia``: a phone's AI eraser writes it too). Every
  manifest of the file counts, so re-saving a generated image in an editor does not hide it.
"""

from __future__ import annotations

import io
import json
import re
from typing import Any

import c2pa

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.intake import file_type

_MIME_BY_TYPE: dict[str, str] = {
    "pdf": "application/pdf",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "tiff": "image/tiff",
}

_INTEGRITY_FAILURE_PREFIXES = (
    "assertion.dataHash.mismatch",
    "assertion.bmffHash.mismatch",
    "assertion.hashedURI.mismatch",
    "claimSignature.mismatch",
    "signingCredential.invalid",
    "signingCredential.revoked",
)

# https://cv.iptc.org/newscodes/digitalsourcetype/
_AI_GENERATED = re.compile(r"\btrainedAlgorithmicMedia\b", re.IGNORECASE)
_AI_COMPOSITE = re.compile(r"\bcompositeWithTrainedAlgorithmicMedia\b", re.IGNORECASE)


def _offline_context() -> c2pa.Context:
    return c2pa.Context.from_dict(
        {
            "verify": {
                "verify_after_reading": True,
                "verify_trust": False,
                "remote_manifest_fetch": False,
                "ocsp_fetch": False,
            }
        }
    )


def _ai_manifest(manifests: list[dict[str, Any]], marker: re.Pattern[str]) -> dict[str, Any] | None:
    """The first manifest whose assertions name this IPTC digital source type."""
    return next(
        (
            manifest
            for manifest in manifests
            if marker.search(json.dumps(manifest.get("assertions"), default=str))
        ),
        None,
    )


_NEUTRAL_C2PA_ERRORS = frozenset({"_C2paManifestNotFound", "_C2paNotSupported"})
_INTEGRITY_C2PA_ERRORS = frozenset({"_C2paSignature", "_C2paVerify", "_C2paManifest"})


def _integrity_finding(detail: str, evidence: dict[str, Any]) -> FraudFinding:
    return FraudFinding(
        detector="c2pa",
        code="C2PA_INTEGRITY_INVALID",
        severity="critical",
        signal_class="hard",
        signal_family="c2pa",
        confidence=0.98,
        title="C2PA Content Credentials failed cryptographic verification",
        detail=detail,
        evidence_data=evidence,
    )


def _classify_c2pa_store(store: dict[str, Any]) -> list[FraudFinding]:
    statuses = store.get("validation_status") or []
    integrity_errors = [
        str(entry.get("code"))
        for entry in statuses
        if isinstance(entry, dict)
        and any(str(entry.get("code", "")).startswith(p) for p in _INTEGRITY_FAILURE_PREFIXES)
    ]
    if store.get("validation_state") == "Invalid" or integrity_errors:
        return [
            _integrity_finding(
                "Embedded C2PA manifest does not match the current file bytes "
                f"({', '.join(integrity_errors) or 'validation_state=Invalid'}).",
                {
                    "kind": "c2pa_integrity_invalid",
                    "validation_state": store.get("validation_state"),
                    "error_codes": integrity_errors[:10],
                },
            )
        ]

    found = store.get("manifests")
    manifests = (
        [entry for entry in found.values() if isinstance(entry, dict)]
        if isinstance(found, dict)
        else []
    )
    generated = _ai_manifest(manifests, _AI_GENERATED)
    declaring = generated or _ai_manifest(manifests, _AI_COMPOSITE)
    if declaring is None:
        return []
    generator = str(declaring.get("claim_generator") or "unknown tool")
    return [
        FraudFinding(
            detector="c2pa",
            code="C2PA_AI_GENERATED_DISCLOSED",
            severity="high" if generated else "medium",
            signal_class="hard",
            signal_family="c2pa",
            confidence=0.95,
            title=(
                "The file says it was made with AI"
                if generated
                else "The file says it was edited with AI"
            ),
            detail=(
                f"Its signed Content Credentials (C2PA, from {generator}) declare "
                f"{'AI-generated' if generated else 'AI-edited'} media. A person should look."
            ),
            evidence_data={
                "kind": "c2pa_ai_disclosed",
                "claim_generator": generator,
            },
        )
    ]


def analyze_c2pa(data: bytes) -> list[FraudFinding]:
    """Inspect embedded C2PA Content Credentials offline (neutral when absent)."""
    detected = file_type(data)
    mime = _MIME_BY_TYPE.get(detected or "")
    if mime is None:
        return []

    try:
        ctx = _offline_context()
        with c2pa.Reader(mime, io.BytesIO(data), context=ctx) as reader:
            store = json.loads(reader.json())
    except c2pa.C2paError as exc:
        err_name = type(exc).__name__
        if err_name in _NEUTRAL_C2PA_ERRORS or err_name not in _INTEGRITY_C2PA_ERRORS:
            return []
        return [
            _integrity_finding(
                f"Embedded C2PA provenance manifest is invalid or tampered ({exc}).",
                {"kind": "c2pa_integrity_invalid", "error": str(exc)[:200]},
            )
        ]
    except (ValueError, OSError):
        return []

    return _classify_c2pa_store(store) if isinstance(store, dict) else []
