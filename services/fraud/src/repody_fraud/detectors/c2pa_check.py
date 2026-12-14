"""Offline C2PA Content Credentials verification via ``c2pa-python`` (v0.39+ Context API).

Runs strictly offline (``remote_manifest_fetch=False``, ``ocsp_fetch=False``):
- Missing credentials are neutral (zero findings).
- Tampered asset hash or broken COSE claim signature emits ``C2PA_INTEGRITY_INVALID`` (hard).
- Valid manifest declaring generative AI creation (``trainedAlgorithmicMedia``) emits
  ``C2PA_AI_GENERATED_DISCLOSED`` (contextual disclosure for the reviewer).
"""

from __future__ import annotations

import io
import json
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

_AI_SOURCE_MARKERS = (
    "trainedalgorithmicmedia",
    "compositewithtrainedalgorithmicmedia",
)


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


def _has_ai_source_assertion(manifest: dict[str, Any]) -> bool:
    assertions = manifest.get("assertions")
    if not isinstance(assertions, list):
        return False
    serialized = json.dumps(assertions, default=str).lower()
    return any(marker in serialized for marker in _AI_SOURCE_MARKERS)


_NEUTRAL_C2PA_ERRORS = frozenset({"_C2paManifestNotFound", "_C2paNotSupported"})
_INTEGRITY_C2PA_ERRORS = frozenset({"_C2paSignature", "_C2paVerify", "_C2paManifest"})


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
        if err_name in _NEUTRAL_C2PA_ERRORS:
            return []
        if err_name in _INTEGRITY_C2PA_ERRORS:
            return [
                FraudFinding(
                    detector="c2pa",
                    code="C2PA_INTEGRITY_INVALID",
                    severity="critical",
                    signal_class="hard",
                    signal_family="c2pa",
                    confidence=0.98,
                    title="C2PA Content Credentials failed cryptographic verification",
                    detail=f"Embedded C2PA provenance manifest is invalid or tampered ({exc}).",
                    evidence_data={"kind": "c2pa_integrity_invalid", "error": str(exc)[:200]},
                )
            ]
        return []
    except (ValueError, OSError):
        return []

    if not isinstance(store, dict):
        return []

    statuses = store.get("validation_status") or []
    integrity_errors = [
        str(entry.get("code"))
        for entry in statuses
        if isinstance(entry, dict)
        and any(str(entry.get("code", "")).startswith(p) for p in _INTEGRITY_FAILURE_PREFIXES)
    ]
    if store.get("validation_state") == "Invalid" or integrity_errors:
        return [
            FraudFinding(
                detector="c2pa",
                code="C2PA_INTEGRITY_INVALID",
                severity="critical",
                signal_class="hard",
                signal_family="c2pa",
                confidence=0.98,
                title="C2PA Content Credentials failed asset hash or signature verification",
                detail=(
                    "Embedded C2PA manifest does not match the current file bytes "
                    f"({', '.join(integrity_errors) or 'validation_state=Invalid'})."
                ),
                evidence_data={
                    "kind": "c2pa_integrity_invalid",
                    "validation_state": store.get("validation_state"),
                    "error_codes": integrity_errors[:10],
                },
            )
        ]

    active_id = store.get("active_manifest")
    manifests = store.get("manifests")
    if isinstance(active_id, str) and isinstance(manifests, dict):
        active = manifests.get(active_id)
        if isinstance(active, dict) and _has_ai_source_assertion(active):
            generator = str(active.get("claim_generator") or "unknown tool")
            return [
                FraudFinding(
                    detector="c2pa",
                    code="C2PA_AI_GENERATED_DISCLOSED",
                    severity="low",
                    signal_class="contextual",
                    signal_family="c2pa",
                    confidence=0.95,
                    title="C2PA manifest discloses generative AI creation or editing",
                    detail=(
                        f"Valid C2PA Content Credentials from {generator} declare "
                        "generative AI media (trainedAlgorithmicMedia)."
                    ),
                    evidence_data={
                        "kind": "c2pa_ai_disclosed",
                        "claim_generator": generator,
                    },
                )
            ]
    return []
