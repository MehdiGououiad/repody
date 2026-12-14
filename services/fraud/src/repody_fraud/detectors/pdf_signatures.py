"""Tier-1 cryptographic PDF digital signature, LTV/DSS, and Shadow Attack verification via ``pyHanko``."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import pikepdf
import structlog
from pyhanko.keys import load_certs_from_pemder
from pyhanko.pdf_utils.crypt.api import AuthStatus
from pyhanko.pdf_utils.misc import PdfReadError
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.diff_analysis import DEFAULT_DIFF_POLICY
from pyhanko.sign.diff_analysis.policy_api import ModificationLevel
from pyhanko.sign.validation import (
    EmbeddedPdfSignature,
    validate_pdf_signature,
    validate_pdf_timestamp,
)
from pyhanko.sign.validation.dss import DocumentSecurityStore
from pyhanko.sign.validation.errors import NoDSSFoundError
from pyhanko.sign.validation.status import SignatureCoverageLevel
from pyhanko_certvalidator import ValidationContext

from repody_common.contracts import FraudFinding

log = structlog.get_logger(__name__)
_ALNUM_RE = re.compile(r"[A-Za-z0-9]+")
_BOOLEAN_FIELD_VALUES = frozenset({"yes", "no", "off", "on", "true", "false"})
_MAX_ACROFORM_DEPTH = 32
_MAX_ACROFORM_NODES = 10_000
_MAX_AP_STREAM_BYTES = 256 * 1024


_CERT_SUFFIXES = frozenset({".pem", ".crt", ".cer", ".der"})


def _load_trust_roots(trust_store_pem_path: str | None) -> list[Any] | None:
    """Load PEM/DER CA trust roots from a file or directory (e.g., DGSSI / Barid eSign bundle)."""
    if not trust_store_pem_path:
        return None
    path = Path(trust_store_pem_path)
    if path.is_file():
        files = [str(path)]
    elif path.is_dir():
        files = sorted(
            str(entry)
            for entry in path.iterdir()
            if entry.is_file() and entry.suffix.lower() in _CERT_SUFFIXES
        )
        if not files:
            log.warning("fraud_trust_store_empty", path=trust_store_pem_path)
            return None
    else:
        log.warning("fraud_trust_store_missing", path=trust_store_pem_path)
        return None
    try:
        certs = list(load_certs_from_pemder(files))
        if not certs:
            log.warning("fraud_trust_store_empty", path=trust_store_pem_path)
        return certs or None
    except Exception:
        log.warning("fraud_trust_store_load_failed", path=trust_store_pem_path, exc_info=True)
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
        raw_len = int(stream.get("/Length", 0))
    except (TypeError, ValueError):
        return ""
    if raw_len < 0 or raw_len > _MAX_AP_STREAM_BYTES:
        return ""
    try:
        raw_bytes = stream.read_raw_bytes()
        if len(raw_bytes) > _MAX_AP_STREAM_BYTES:
            return ""
        decoded = stream.read_bytes()
        if len(decoded) > _MAX_AP_STREAM_BYTES:
            return ""
        instructions = pikepdf.parse_content_stream(stream)
    except Exception as exc:  # an unreadable appearance has no text
        log.info("pdf_appearance_unreadable", exc_info=exc)
        return ""
    parts: list[str] = []
    for operands, operator in instructions:
        parts.extend(_extract_instruction_literals(operands, operator))
    return " ".join(p.strip() for p in parts if p.strip()).strip()


def _normalize_alnum(text: str) -> str:
    return "".join(_ALNUM_RE.findall(text)).lower()


def _check_single_acroform_field(
    field_obj: pikepdf.Dictionary,
    *,
    field_type: str = "",
    inherited_v: Any = None,
    inherited_name: str = "",
) -> FraudFinding | None:
    if field_type == "/Btn":
        return None
    raw_v = field_obj.get("/V", inherited_v)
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
    if v_norm == ap_norm:
        return None

    fname = str(field_obj.get("/T", "")).strip() or inherited_name or "unnamed_field"
    return FraudFinding(
        detector="pdf_signatures",
        code="PDF_SIG_SHADOW_ATTACK",
        severity="high",
        signal_class="corroborating",
        signal_family="pdf_signatures",
        confidence=0.85,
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
    *,
    visited: set[tuple[int, int]],
    depth: int = 0,
    parent_ft: str = "",
    parent_v: Any = None,
    parent_name: str = "",
) -> None:
    if (
        depth > _MAX_ACROFORM_DEPTH
        or len(visited) >= _MAX_ACROFORM_NODES
        or not isinstance(field_obj, pikepdf.Dictionary)
    ):
        return
    key = field_obj.objgen if field_obj.is_indirect else (0, id(field_obj))
    if key in visited:
        return
    visited.add(key)

    ft = str(field_obj.get("/FT", parent_ft))
    current_v = field_obj.get("/V", parent_v)
    local_t = str(field_obj.get("/T", "")).strip()
    current_name = f"{parent_name}.{local_t}" if parent_name and local_t else local_t or parent_name

    kids = field_obj.get("/Kids")
    if isinstance(kids, pikepdf.Array) and len(kids) > 0:
        for kid in kids:
            _walk_acroform_field(
                kid,
                findings,
                visited=visited,
                depth=depth + 1,
                parent_ft=ft,
                parent_v=current_v,
                parent_name=current_name,
            )
    if ft == "/Sig":
        return
    finding = _check_single_acroform_field(
        field_obj,
        field_type=ft,
        inherited_v=parent_v,
        inherited_name=current_name,
    )
    if finding is not None:
        findings.append(finding)


def _acroform_shadow_findings(pdf: pikepdf.Pdf) -> list[FraudFinding]:
    """``/AcroForm`` field values (``/V``) that contradict their appearance (``/AP /N``)."""
    findings: list[FraudFinding] = []
    try:
        acroform = pdf.Root.get("/AcroForm")
        if not isinstance(acroform, pikepdf.Dictionary):
            return findings
        fields = acroform.get("/Fields")
        if not isinstance(fields, pikepdf.Array):
            return findings
        visited: set[tuple[int, int]] = set()
        for field in fields:
            _walk_acroform_field(field, findings, visited=visited)
    except Exception as exc:  # keep the findings made before the bad field
        log.info("pdf_acroform_unreadable", exc_info=exc)
    return findings


def _check_acroform_ap_shadow_attack(
    data: bytes, *, pdf: pikepdf.Pdf | None = None
) -> list[FraudFinding]:
    """The AcroForm check on the caller's open PDF, or on ``data`` opened here."""
    if pdf is not None:
        return _acroform_shadow_findings(pdf)
    try:
        opened = pikepdf.open(io.BytesIO(data))
    except (pikepdf.PasswordError, pikepdf.PdfError) as exc:  # the intake reports it
        log.info("pdf_acroform_unreadable", exc_info=exc)
        return []
    with opened:
        return _acroform_shadow_findings(opened)


def _verification_unavailable(
    code: str, description: str, error: Exception | None = None, **evidence: Any
) -> FraudFinding:
    if error is not None:
        log.info("pdf_signature_check_incomplete", code=code, exc_info=error)
    return FraudFinding(
        detector="pdf_signatures",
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
            **({"error_type": type(error).__name__} if error is not None else {}),
            **evidence,
        },
    )


def _validate_single_timestamp(
    ts_sig: EmbeddedPdfSignature,
    *,
    ts_name: str,
    vc: ValidationContext,
    ltv_info: dict[str, Any],
) -> FraudFinding | None:
    try:
        ts_status = validate_pdf_timestamp(ts_sig, validation_context=vc)
    except Exception as exc:  # noqa: BLE001 - logged and reported as an incomplete check
        return _verification_unavailable(
            "PDF_SIG_TIMESTAMP_UNVERIFIED",
            "The verifier could not complete the document timestamp check.",
            exc,
            field_name=ts_name,
            ltv=ltv_info,
        )

    if ts_status.coverage is None and ts_status.intact and ts_status.valid:
        return _verification_unavailable(
            "PDF_SIG_TIMESTAMP_UNVERIFIED",
            "The verifier could not determine document timestamp coverage.",
            field_name=ts_name,
            ltv=ltv_info,
        )
    if (
        ts_status.intact
        and ts_status.valid
        and ts_status.coverage is not None
        and ts_status.coverage >= SignatureCoverageLevel.ENTIRE_REVISION
        and (
            ts_status.modification_level is None
            or ts_status.modification_level <= ModificationLevel.LTA_UPDATES
        )
    ):
        return None
    return FraudFinding(
        detector="pdf_signatures",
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
    vc_kwargs: dict[str, Any] = {"allow_fetching": False, "trust_roots": trust_roots or []}
    vc = ValidationContext(**vc_kwargs)
    try:
        dss = DocumentSecurityStore.read_dss(reader)
        ltv_info["has_dss"] = True
        ltv_info["vri_count"] = len(dss.vri_entries)
        ltv_info["dss_cert_count"] = len(dss.certs)
        ltv_info["dss_crl_count"] = len(dss.crls)
        ltv_info["dss_ocsp_count"] = len(dss.ocsps)
        vc = dss.as_validation_context(validation_context_kwargs=vc_kwargs)
    except NoDSSFoundError:
        log.debug("pdf_signatures_no_dss")
    except Exception as exc:  # validate without the DSS
        log.info("pdf_signatures_dss_unreadable", exc_info=exc)

    ts_sigs = reader.embedded_timestamp_signatures
    ltv_info["doc_timestamp_count"] = len(ts_sigs)
    for ts_idx, ts_sig in enumerate(ts_sigs, start=1):
        ts_name = ts_sig.field_name or f"doc_timestamp_{ts_idx}"
        finding = _validate_single_timestamp(ts_sig, ts_name=ts_name, vc=vc, ltv_info=ltv_info)
        if finding is not None:
            ts_findings.append(finding)

    return vc, ltv_info, ts_findings


def _validate_single_signature(
    sig: EmbeddedPdfSignature,
    *,
    field_name: str,
    vc: ValidationContext,
    ltv_info: dict[str, Any],
    trust_store_configured: bool,
) -> FraudFinding | None:
    try:
        status = validate_pdf_signature(
            sig,
            signer_validation_context=vc,
            diff_policy=DEFAULT_DIFF_POLICY,
        )
    except Exception as exc:  # noqa: BLE001 - logged and reported as an incomplete check
        return _verification_unavailable(
            "PDF_SIG_UNVERIFIED",
            "The verifier could not complete the digital signature check.",
            exc,
            field_name=field_name,
            ltv=ltv_info,
        )

    intact, valid = status.intact, status.valid
    if not intact or not valid:
        return FraudFinding(
            detector="pdf_signatures",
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

    coverage = status.coverage
    if coverage is None:
        return _verification_unavailable(
            "PDF_SIG_UNVERIFIED",
            "The verifier could not determine signature coverage.",
            field_name=field_name,
            ltv=ltv_info,
        )
    if coverage < SignatureCoverageLevel.ENTIRE_REVISION:
        return FraudFinding(
            detector="pdf_signatures",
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

    mod_level, docmdp_ok = status.modification_level, status.docmdp_ok
    if mod_level == ModificationLevel.OTHER or docmdp_ok is False:
        return FraudFinding(
            detector="pdf_signatures",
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

    if not status.trusted:
        if trust_store_configured:
            # A trust store lists the signers this installation accepts: any other signer (a
            # self-made certificate re-signing an edited file) needs a person.
            return FraudFinding(
                detector="pdf_signatures",
                code="PDF_SIG_SIGNER_NOT_TRUSTED",
                severity="medium",
                signal_class="corroborating",
                signal_family="pdf_signatures",
                confidence=0.70,
                title="Signer not in the trust store",
                detail=(
                    f"Signature '{field_name}' is intact, but its certificate doesn't chain to a "
                    "root in the configured trust store."
                ),
                evidence_data={
                    "kind": "signature_validation",
                    "field_name": field_name,
                    "trust_store_configured": True,
                    "ltv": ltv_info,
                },
            )
        return FraudFinding(
            detector="pdf_signatures",
            code="PDF_SIG_UNTRUSTED_CA",
            severity="low",
            signal_class="contextual",
            signal_family="pdf_signatures",
            confidence=0.40,
            title="Signer not verified",
            detail=(
                f"Signature '{field_name}' is intact: the file hasn't changed since it was "
                "signed. No trust store is configured, so who signed it isn't verified."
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
    pdf: pikepdf.Pdf | None = None,
) -> list[FraudFinding]:
    """Check embedded signature integrity, timestamps, trust and signed PDF revisions."""
    if not data.lstrip().startswith(b"%PDF-"):
        return []

    findings: list[FraudFinding] = []
    try:
        reader = PdfFileReader(io.BytesIO(data), strict=False)
        if reader.encrypted and reader.decrypt("").status == AuthStatus.FAILED:
            raise PdfReadError("The document requires a password.")
        embedded = reader.embedded_signatures
    except Exception as exc:  # noqa: BLE001 - logged and reported as an incomplete check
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

    # Shadow Attack check: AcroForm /V vs /AP /N contradictions inside a signed PDF.
    findings.extend(_check_acroform_ap_shadow_attack(data, pdf=pdf))

    # Only pass regular /Sig signatures to validate_pdf_signature; /DocTimeStamp objects were
    # already verified above by _inspect_ltv_and_timestamps (pyHanko raises on non-/Sig).
    for sig_idx, sig in enumerate(reader.embedded_regular_signatures, start=1):
        field_name = sig.field_name or f"sig_{sig_idx}"
        sig_finding = _validate_single_signature(
            sig,
            field_name=field_name,
            vc=vc,
            ltv_info=ltv_info,
            trust_store_configured=bool(trust_roots),
        )
        if sig_finding is not None:
            findings.append(sig_finding)

    return findings
