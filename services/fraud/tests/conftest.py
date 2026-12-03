"""Test PDFs, a test signing certificate and in-memory doubles for ``repody_fraud``."""

import hashlib
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pikepdf
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers

from repody_common.contracts import ArtifactRef, FraudFinding, FraudSeverity
from repody_fraud.app.service import FraudService
from repody_fraud.schemas.analyses import AnalysisMode, AnalysisResponse
from repody_fraud.schemas.policy import ScoreBreakdown


def text_pdf(
    content: bytes = b"BT /F1 12 Tf 72 720 Td (INVOICE TOTAL 120.00) Tj ET",
    *,
    producer: str = "RepodyERP 2.0",
    linearize: bool = False,
    docinfo: dict[str, str] | None = None,
    xmp: dict[str, str] | None = None,
) -> bytes:
    """A one-page PDF with Helvetica text and the given metadata."""
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(
            F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica
            )
        )
    )
    page.Contents = pdf.make_stream(content)
    pdf.docinfo["/Producer"] = producer
    for key, value in (docinfo or {}).items():
        pdf.docinfo[key] = value
    with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
        meta["pdf:Producer"] = producer
        for key, value in (xmp or {}).items():
            meta[key] = value
    out = io.BytesIO()
    pdf.save(out, compress_streams=False, linearize=linearize)
    return out.getvalue()


def append_text(data: bytes, content: bytes) -> bytes:
    """An incremental update that draws more text on page 1."""
    buf = io.BytesIO(data)
    writer = IncrementalPdfFileWriter(buf, strict=False)
    writer.add_stream_to_page(0, writer.add_object(generic.StreamObject(stream_data=content)))
    writer.write_in_place()
    return buf.getvalue()


def tampered_pdf() -> bytes:
    """A PDF whose later save paints a different total over the original one."""
    return append_text(
        text_pdf(), b"q 1 1 1 rg 150 712 80 20 re f Q BT /F1 12 Tf 300 720 Td (9999.00) Tj ET"
    )


def signing_cert(tmp_path: Path) -> tuple[Path, Path]:
    """A self-signed certificate and key that can sign test PDFs."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "FR"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Repody Test Bank CA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Repody Test Signer"),
        ]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "signer.pem", tmp_path / "signer.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def sign(data: bytes, cert_path: Path, key_path: Path, field: str = "Sig1") -> bytes:
    signer = signers.SimpleSigner.load(key_file=str(key_path), cert_file=str(cert_path))
    assert signer is not None
    out = io.BytesIO()
    signers.sign_pdf(
        IncrementalPdfFileWriter(io.BytesIO(data), strict=False),
        signers.PdfSignatureMetadata(field_name=field),
        signer=signer,
        output=out,
    )
    return out.getvalue()


def png_bytes() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (64, 32), (240, 240, 240)).save(out, format="PNG")
    return out.getvalue()


def source(
    data: bytes, *, artifact_id: str = "art-src", mime: str = "application/pdf"
) -> ArtifactRef:
    return ArtifactRef(
        artifact_id=artifact_id,
        module="core",
        kind="source_document",
        storage_key=f"cases/c1/{artifact_id}.{'pdf' if mime.endswith('pdf') else 'png'}",
        bucket="core-artifacts",
        sha256=hashlib.sha256(data).hexdigest(),
        mime_type=mime,
        byte_size=len(data),
    )


class InMemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes:
        data = self.objects[key]
        if max_bytes is not None and len(data) > max_bytes:
            raise ValueError("Artifact exceeds the read limit.")
        return data


class InMemoryStore:
    def __init__(self) -> None:
        self.analyses: dict[str, AnalysisResponse] = {}

    async def ping(self) -> bool:
        return True

    async def save_analysis(
        self,
        *,
        analysis_id: str,
        case_id: str | None,
        account_id: str | None,
        mode: AnalysisMode,
        risk_score: int,
        severity: FraudSeverity,
        short_circuit_recommended: bool,
        requires_four_eyes: bool,
        findings: list[FraudFinding],
        generated_artifacts: list[ArtifactRef],
        source_filenames: list[str] | None = None,
        score_breakdown: ScoreBreakdown | None = None,
    ) -> AnalysisResponse:
        report = AnalysisResponse(
            id=analysis_id,
            case_id=case_id,
            account_id=account_id,
            mode=mode,
            risk_score=risk_score,
            severity=severity,
            short_circuit_recommended=short_circuit_recommended,
            requires_four_eyes=requires_four_eyes,
            findings=findings,
            generated_artifacts=generated_artifacts,
            source_filenames=list(source_filenames or []),
            document_type=score_breakdown.document_type if score_breakdown else "generic",
            policy_version=score_breakdown.policy_version if score_breakdown else None,
            decision_band=score_breakdown.decision_band if score_breakdown else None,
            score_breakdown=score_breakdown,
            created_at=datetime.now(UTC),
        )
        self.analyses[analysis_id] = report
        return report

    async def get_analysis(
        self, analysis_id: str, *, account: str | None
    ) -> AnalysisResponse | None:
        report = self.analyses.get(analysis_id)
        if report is None or (account is not None and report.account_id != account):
            return None
        return report


@pytest.fixture
def storage() -> InMemoryStorage:
    return InMemoryStorage()


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore()


@pytest.fixture
def service(store: InMemoryStore, storage: InMemoryStorage) -> FraudService:
    return FraudService(store=store, storage=storage)
