"""Tier-1 cryptographic PDF digital signature, LTV/DSS, and Shadow Attack verification via ``pyHanko``."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import pikepdf
import structlog
from pyhanko.keys import load_certs_from_pemder
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.diff_analysis import DEFAULT_DIFF_POLICY
from pyhanko.sign.diff_analysis.policy_api import ModificationLevel
from pyhanko.sign.validation import validate_pdf_signature, validate_pdf_timestamp
from pyhanko.sign.validation.dss import DocumentSecurityStore
from pyhanko.sign.validation.errors import NoDSSFoundError
from pyhanko.sign.validation.status import SignatureCoverageLevel
from pyhanko_certvalidator import ValidationContext

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.document import extract_pdf_revision_ends

log = structlog.get_logger(__name__)
_ALNUM_RE = re.compile(r"[A-Za-z0-9]+")


def _load_trust_roots(trust_store_pem_path: str | None) -> list[Any] | None:
    """Load optional PEM/DER CA trust roots from an injected filesystem path."""
    if not trust_store_pem_path:
        return None
    path = Path(trust_store_pem_path)
    if not path.is_file():
        return None
    try:
        certs = list(load_certs_from_pemder([str(path)]))
        return certs or None
    except Exception:
        return None


def _extract_instruction_literals(operands: Any, operator: Any) -> list[str]:
    if not operands:
        return []
    op = str(operator)
    if op in ("Tj", "'", '"'):
        return [str(operands[-1])]
    if op == "TJ" and isinstance(operands[0], pikepdf.Array):
        return [str(item) for item in operands[0] if isinstance(item, pikepdf.String)]
    return []


def _extract_stream_text_literals(stream: pikepdf.Stream) -> str:
    """Extract rendered string literals from a Form XObject ``/AP /N`` appearance stream."""
    try:
        instructions = pikepdf.parse_content_stream(stream)
    except Exception:
        return ""
    parts: list[str] = []
    for operands, operator in instructions:
        parts.extend(_extract_instruction_literals(operands, operator))
    return " ".join(p.strip() for p in parts if p.strip()).strip()


def _normalize_alnum(text: str) -> str:
    return "".join(_ALNUM_RE.findall(text)).lower()


def _parse_byterange(sig: Any) -> tuple[int, int, int, int] | None:
    sig_obj = getattr(sig, "sig_object", None)
    if sig_obj is None:
        return None
    try:
        raw_br = sig_obj.get("/ByteRange")
        if raw_br is None or len(raw_br) != 4:
            return None
        return (int(raw_br[0]), int(raw_br[1]), int(raw_br[2]), int(raw_br[3]))
    except Exception:
        return None


def _check_unsigned_tail_gap(
    data: bytes,
    signed_end: int,
    revision_ends: set[int],
) -> str | None:
    # The signed revision should terminate at a legitimate %%EOF boundary (allowing trailing EOL/spaces).
    tail_window = data[max(0, signed_end - 32) : signed_end]
    near_eof = b"%%EOF" in tail_window
    aligned_to_rev = any(abs(signed_end - rev_end) <= 4 for rev_end in revision_ends)
    if near_eof or aligned_to_rev:
        return None

    # Check if there are substantial unsigned bytes before the next %%EOF in the same revision.
    next_eof = data.find(b"%%EOF", signed_end)
    gap_bytes = (next_eof - signed_end) if next_eof != -1 else (len(data) - signed_end)
    if gap_bytes <= 16:
        return None
    return (
        f"signed /ByteRange ends at byte {signed_end} leaving {gap_bytes} unsigned "
        "byte(s) before revision %%EOF"
    )


def _check_byterange_shadow_attack(
    data: bytes,
    sig: Any,
    *,
    field_name: str,
    revision_ends: set[int],
) -> FraudFinding | None:
    """Detect Ruhr-University-Bochum ByteRange gaps / unsigned trailing payload inside a signed revision."""
    parsed = _parse_byterange(sig)
    if parsed is None:
        return None

    o1, l1, o2, l2 = parsed
    total_len = len(data)
    signed_end = o2 + l2
    reasons: list[str] = []

    if o1 != 0:
        reasons.append(f"/ByteRange starts at non-zero offset {o1}")
    if l1 <= 0 or l2 <= 0 or o2 <= o1 + l1 or signed_end > total_len:
        reasons.append(f"malformed /ByteRange intervals [{o1}, {l1}, {o2}, {l2}]")
    else:
        gap_reason = _check_unsigned_tail_gap(data, signed_end, revision_ends)
        if gap_reason is not None:
            reasons.append(gap_reason)

    if not reasons:
        return None

    return FraudFinding(
        detector="pdf_signatures",
        tier=1,
        code="PDF_SIG_SHADOW_ATTACK",
        severity="critical",
        signal_class="hard",
        signal_family="pdf_signatures",
        confidence=0.98,
        title="Potential PDF Shadow Attack detected in signature /ByteRange",
        detail=f"Signature '{field_name}' exhibits /ByteRange coverage anomaly: {'; '.join(reasons)}.",
        evidence_data={
            "kind": "signature_shadow_attack",
            "attack_vector": "byterange_gap",
            "field_name": field_name,
            "byte_range": [o1, l1, o2, l2],
            "file_size": total_len,
            "reasons": reasons,
        },
    )


_BOOLEAN_FIELD_VALUES = frozenset({"yes", "no", "off", "on", "true", "false"})


def _check_single_acroform_field(
    field_obj: pikepdf.Dictionary,
    *,
    field_type: str = "",
) -> FraudFinding | None:
    if field_type == "/Btn":
        return None
    raw_v = field_obj.get("/V")
    ap = field_obj.get("/AP")
    if raw_v is None or not isinstance(ap, pikepdf.Dictionary):
        return None
    normal_ap = ap.get("/N")
    if not isinstance(normal_ap, pikepdf.Stream):
        return None

    v_text = str(raw_v).strip()
    ap_text = _extract_stream_text_literals(normal_ap)
    v_norm = _normalize_alnum(v_text)
    ap_norm = _normalize_alnum(ap_text)
    if not v_norm or not ap_norm or v_norm in _BOOLEAN_FIELD_VALUES:
        return None
    if v_norm == ap_norm or v_norm in ap_norm or ap_norm in v_norm:
        return None

    fname = str(field_obj.get("/T", "unnamed_field")).strip()
    return FraudFinding(
        detector="pdf_signatures",
        tier=1,
        code="PDF_SIG_SHADOW_ATTACK",
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_signatures",
        confidence=0.78,
        title="AcroForm field value differs from rendered appearance stream",
        detail=(
            f"Signed PDF AcroForm field '{fname}' stores /V={v_text!r} while "
            f"/AP /N visually renders {ap_text!r} (verify for Shadow Attack Replace or formatting)."
        ),
        field_path=fname,
        evidence_data={
            "kind": "signature_shadow_attack",
            "attack_vector": "acroform_ap_mismatch",
            "field_name": fname,
            "field_value": v_text,
            "appearance_text": ap_text,
        },
    )


def _walk_acroform_field(
    field_obj: Any,
    findings: list[FraudFinding],
    parent_ft: str = "",
) -> None:
    if not isinstance(field_obj, pikepdf.Dictionary):
        return
    ft = str(field_obj.get("/FT", parent_ft))
    kids = field_obj.get("/Kids")
    if isinstance(kids, pikepdf.Array) and len(kids) > 0:
        for kid in kids:
            _walk_acroform_field(kid, findings, ft)
    if ft == "/Sig":
        return
    finding = _check_single_acroform_field(field_obj, field_type=ft)
    if finding is not None:
        findings.append(finding)


def _check_acroform_ap_shadow_attack(data: bytes) -> list[FraudFinding]:
    """Detect ``/AcroForm`` field value (``/V``) vs normal appearance stream (``/AP /N``) contradictions."""
    findings: list[FraudFinding] = []
    try:
        pdf = pikepdf.open(io.BytesIO(data))
    except Exception:
        return findings

    try:
        with pdf:
            acroform = pdf.Root.get("/AcroForm")
            if not isinstance(acroform, pikepdf.Dictionary):
                return findings
            fields = acroform.get("/Fields")
            if not isinstance(fields, pikepdf.Array):
                return findings
            for field in fields:
                _walk_acroform_field(field, findings)
    except Exception:
        return findings

    return findings


def _verification_unavailable(
    code: str, description: str, error: Exception, **evidence: Any
) -> FraudFinding:
    return FraudFinding(
        detector="pdf_signatures",
        tier=1,
        code=code,
        severity="low",
        signal_class="contextual",
        signal_family="pdf_signatures",
        confidence=0.30,
        title="PDF signature verification incomplete",
        detail=description,
        evidence_data={
            "kind": "signature_validation",
            "outcome": "unavailable",
            "error_type": type(error).__name__,
            **evidence,
        },
    )


def _validate_single_timestamp(
    ts_sig: Any,
    *,
    ts_name: str,
    vc: ValidationContext,
    ltv_info: dict[str, Any],
) -> FraudFinding | None:
    try:
        ts_status: Any = validate_pdf_timestamp(ts_sig, validation_context=vc)
    except Exception as exc:
        return _verification_unavailable(
            "PDF_SIG_TIMESTAMP_UNVERIFIED",
            "The verifier could not complete the document timestamp check.",
            exc,
            field_name=ts_name,
            ltv=ltv_info,
        )

    if bool(getattr(ts_status, "intact", False)) and bool(getattr(ts_status, "valid", False)):
        return None
    return FraudFinding(
        detector="pdf_signatures",
        tier=1,
        code="PDF_SIG_TIMESTAMP_INVALID",
        severity="critical",
        signal_class="hard",
        signal_family="pdf_signatures",
        confidence=0.97,
        title="Cryptographically invalid PDF document timestamp (/DocTimeStamp)",
        detail=(
            f"Document timestamp '{ts_name}' failed integrity verification ({ts_status.summary()})."
        ),
        evidence_data={
            "kind": "signature_validation",
            "field_name": ts_name,
            "ltv": ltv_info,
        },
    )


def _inspect_ltv_and_timestamps(
    reader: PdfFileReader,
    *,
    trust_roots: list[Any] | None,
) -> tuple[ValidationContext, dict[str, Any], list[FraudFinding]]:
    """Inspect ``/DSS``, ``/VRI``, and ``/DocTimeStamp`` objects and construct an LTV context."""
    ltv_info: dict[str, Any] = {
        "has_dss": False,
        "vri_count": 0,
        "dss_cert_count": 0,
        "dss_crl_count": 0,
        "dss_ocsp_count": 0,
        "doc_timestamp_count": 0,
    }
    ts_findings: list[FraudFinding] = []
    base_vc_kwargs: dict[str, Any] = {
        "allow_fetching": False,
        "trust_roots": trust_roots if trust_roots is not None else [],
    }

    vc = ValidationContext(**base_vc_kwargs)
    try:
        dss = DocumentSecurityStore.read_dss(reader)
        ltv_info["has_dss"] = True
        ltv_info["vri_count"] = len(getattr(dss, "vris", {}) or {})
        ltv_info["dss_cert_count"] = len(getattr(dss, "certs", {}) or {})
        ltv_info["dss_crl_count"] = len(getattr(dss, "crls", ()) or ())
        ltv_info["dss_ocsp_count"] = len(getattr(dss, "ocsps", ()) or ())
        vc = dss.as_validation_context(validation_context_kwargs=base_vc_kwargs)
    except NoDSSFoundError:
        log.debug("pdf_signatures_no_dss")
    except Exception as exc:
        log.debug("pdf_signatures_dss_read_failed", error=repr(exc))

    try:
        ts_sigs = list(reader.embedded_timestamp_signatures)
    except Exception:
        ts_sigs = []

    ltv_info["doc_timestamp_count"] = len(ts_sigs)
    for ts_idx, ts_sig in enumerate(ts_sigs, start=1):
        ts_name = ts_sig.field_name or f"doc_timestamp_{ts_idx}"
        finding = _validate_single_timestamp(ts_sig, ts_name=ts_name, vc=vc, ltv_info=ltv_info)
        if finding is not None:
            ts_findings.append(finding)

    return vc, ltv_info, ts_findings


def _validate_single_signature(
    sig: Any,
    *,
    field_name: str,
    vc: ValidationContext,
    ltv_info: dict[str, Any],
    trust_store_configured: bool,
    already_flagged_byterange: bool = False,
) -> FraudFinding | None:
    try:
        status: Any = validate_pdf_signature(
            sig,
            signer_validation_context=vc,
            diff_policy=DEFAULT_DIFF_POLICY,
        )
    except Exception as exc:
        return _verification_unavailable(
            "PDF_SIG_UNVERIFIED",
            "The verifier could not complete the digital signature check.",
            exc,
            field_name=field_name,
            ltv=ltv_info,
        )

    intact = bool(getattr(status, "intact", False))
    valid = bool(getattr(status, "valid", False))
    if not intact or not valid:
        return FraudFinding(
            detector="pdf_signatures",
            tier=1,
            code="PDF_SIG_INVALID",
            severity="critical",
            signal_class="hard",
            signal_family="pdf_signatures",
            confidence=0.98,
            title="Cryptographically invalid PDF digital signature",
            detail=(
                f"Signature '{field_name}' failed cryptographic integrity check "
                f"({status.summary()})."
            ),
            evidence_data={
                "kind": "signature_validation",
                "field_name": field_name,
                "intact": intact,
                "valid": valid,
                "ltv": ltv_info,
            },
        )

    coverage = getattr(status, "coverage", None)
    if (
        not already_flagged_byterange
        and isinstance(coverage, SignatureCoverageLevel)
        and coverage < SignatureCoverageLevel.ENTIRE_REVISION
    ):
        return FraudFinding(
            detector="pdf_signatures",
            tier=1,
            code="PDF_SIG_SHADOW_ATTACK",
            severity="critical",
            signal_class="hard",
            signal_family="pdf_signatures",
            confidence=0.98,
            title="PDF signature does not cover the entire signed revision",
            detail=(
                f"Signature '{field_name}' reports incomplete coverage ({coverage.name}), "
                "indicating unsigned bytes inside the signed revision."
            ),
            evidence_data={
                "kind": "signature_shadow_attack",
                "attack_vector": "pyhanko_partial_coverage",
                "field_name": field_name,
                "coverage": coverage.name,
                "ltv": ltv_info,
            },
        )

    mod_level = getattr(status, "modification_level", None)
    docmdp_ok = getattr(status, "docmdp_ok", True)
    if mod_level == ModificationLevel.OTHER or docmdp_ok is False:
        return FraudFinding(
            detector="pdf_signatures",
            tier=1,
            code="PDF_SIG_MODIFIED_AFTER_SIGNING",
            severity="critical",
            signal_class="hard",
            signal_family="pdf_signatures",
            confidence=0.98,
            title="PDF modified after digital signature",
            detail=(
                f"Signature '{field_name}' covers an earlier revision, and unauthorized "
                "changes were appended afterward."
            ),
            evidence_data={
                "kind": "signature_validation",
                "field_name": field_name,
                "modification_level": str(mod_level),
                "docmdp_ok": bool(docmdp_ok),
                "ltv": ltv_info,
            },
        )

    if not bool(getattr(status, "trusted", False)):
        return FraudFinding(
            detector="pdf_signatures",
            tier=1,
            code="PDF_SIG_UNTRUSTED_CA",
            severity="low",
            signal_class="contextual",
            signal_family="pdf_signatures",
            confidence=0.40,
            title="PDF signed by unverified or self-signed certificate",
            detail=(
                f"Signature '{field_name}' is intact, but its CA root is not in the "
                "configured on-prem trust store."
            ),
            evidence_data={
                "kind": "signature_validation",
                "field_name": field_name,
                "trust_store_configured": trust_store_configured,
                "ltv": ltv_info,
            },
        )

    return None


def analyze_pdf_signatures(
    data: bytes,
    *,
    trust_store_pem_path: str | None = None,
    revision_ends: list[int] | None = None,
) -> list[FraudFinding]:
    """Check embedded signature integrity, timestamps, trust and signed PDF revisions."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []

    findings: list[FraudFinding] = []
    try:
        reader = PdfFileReader(io.BytesIO(data), strict=False)
        embedded = list(reader.embedded_signatures)
    except Exception as exc:
        return [
            _verification_unavailable(
                "PDF_SIG_UNREADABLE", "The verifier could not parse PDF signature structures.", exc
            )
        ]

    if not embedded:
        return findings

    trust_roots = _load_trust_roots(trust_store_pem_path)
    vc, ltv_info, ts_findings = _inspect_ltv_and_timestamps(reader, trust_roots=trust_roots)
    findings.extend(ts_findings)

    rev_end_set = set(
        revision_ends if revision_ends is not None else extract_pdf_revision_ends(data)
    )

    # Shadow Attack check: AcroForm /V vs /AP /N contradictions inside a signed PDF.
    findings.extend(_check_acroform_ap_shadow_attack(data))

    for sig_idx, sig in enumerate(embedded, start=1):
        field_name = sig.field_name or f"sig_{sig_idx}"

        # Shadow Attack check: /ByteRange completeness & trailing gap.
        br_shadow = _check_byterange_shadow_attack(
            data,
            sig,
            field_name=field_name,
            revision_ends=rev_end_set,
        )
        if br_shadow is not None:
            findings.append(br_shadow)

        sig_finding = _validate_single_signature(
            sig,
            field_name=field_name,
            vc=vc,
            ltv_info=ltv_info,
            trust_store_configured=bool(trust_roots),
            already_flagged_byterange=br_shadow is not None,
        )
        if sig_finding is not None:
            findings.append(sig_finding)

    return findings
