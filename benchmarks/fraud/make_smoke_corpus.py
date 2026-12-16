# ruff: noqa: T201 - a command-line generator reports the manifest path
"""Generate repeatable, fictional file-forensic specimens for the Fraud benchmark smoke partition.

Covers 12 real file-forensic scenarios (4 genuine + 8 tampered/anomalous) matching Fraud Shield's
actual zero-ML detectors: PDF revisions (including >8 dummy revisions), PDF signatures (valid,
modified-after-signing, AcroForm shadow attack), PDFium vector whiteout, hidden text, a font
embedded twice on a page, linearized PDFs, and Pillow image metadata/EXIF timestamp paradoxes.
"""

import argparse
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pikepdf
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from PIL import Image, ImageDraw, ImageFilter, PngImagePlugin
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers


def _make_pdf_bytes(
    lines: list[str],
    *,
    linearize: bool = False,
    whiteout_replacement: str | None = None,
    hidden_line: str | None = None,
    producer: str = "RepodyERP 2.0",
) -> bytes:
    def draw_text(line: str, y: int) -> str:
        return f"BT /F1 14 Tf 0 0 0 rg 72 {y} Td ({line}) Tj ET\n"

    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(612, 792))
        page.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1,
                    BaseFont=pikepdf.Name.Helvetica,
                )
            )
        )
        content = "".join(draw_text(line, 700 - 34 * i) for i, line in enumerate(lines))
        if whiteout_replacement:
            y = 700 - 34 * (len(lines) - 1)
            content += f"q 1 1 1 rg 66 {y - 6} 245 26 re f Q\n" + draw_text(whiteout_replacement, y)
        if hidden_line:
            content += f"BT /F1 12 Tf 3 Tr 72 120 Td ({hidden_line}) Tj ET\n"
        page.Contents = pdf.make_stream(content.encode("ascii"))
        pdf.docinfo["/Producer"] = producer
        out = io.BytesIO()
        pdf.save(out, deterministic_id=True, linearize=linearize, compress_streams=False)
        return out.getvalue()


def _font_subsets_pdf(lines: list[str], added: str) -> bytes:
    """``lines`` in one subset of Helvetica, and ``added`` in a second subset, as an editor adds."""
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(595, 842))

    def font(tag: str) -> pikepdf.Object:
        return pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Font,
                Subtype=pikepdf.Name.Type1,
                BaseFont=pikepdf.Name(f"/{tag}+Helvetica"),
            )
        )

    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=font("ABCDEF"), F2=font("GHIJKL"))
    )
    drawn = [f"BT /F1 12 Tf 72 {760 - 20 * i} Td ({line}) Tj ET" for i, line in enumerate(lines)]
    drawn.append(f"BT /F2 12 Tf 300 {760 - 20 * (len(lines) - 1)} Td ({added}) Tj ET")
    page.Contents = pdf.make_stream(" ".join(drawn).encode())
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def _append_pdf_text(data: bytes, text_cmd: bytes) -> bytes:
    buf = io.BytesIO(data)
    writer = IncrementalPdfFileWriter(buf, strict=False)
    writer.add_stream_to_page(0, writer.add_object(generic.StreamObject(stream_data=text_cmd)))
    writer.write_in_place()
    return buf.getvalue()


def _deterministic_signer(tmp_dir: Path) -> tuple[Path, Path]:
    # Fixed deterministic RSA key/cert for repeatable smoke specimens only (never used for trust).
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "FR"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Repody Smoke Fixture CA"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Repody Smoke Fixture Signer"),
        ]
    )
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(10001)
        .not_valid_before(base_time)
        .not_valid_after(base_time + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_dir / "_fixture_cert.pem"
    key_path = tmp_dir / "_fixture_key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _sign_pdf(data: bytes, cert_path: Path, key_path: Path) -> bytes:
    signer = signers.SimpleSigner.load(key_file=str(key_path), cert_file=str(cert_path))
    if signer is None:
        raise RuntimeError("Could not load fixture signing key.")
    out = io.BytesIO()
    signers.sign_pdf(
        IncrementalPdfFileWriter(io.BytesIO(data), strict=False),
        signers.PdfSignatureMetadata(field_name="Sig1"),
        signer=signer,
        output=out,
    )
    return out.getvalue()


def _render_image(
    path: Path,
    lines: list[str],
    *,
    editor_software: str | None = None,
    paradox_exif: bool = False,
) -> None:
    page = Image.new("RGB", (620, 800), "#f5f4ed")
    draw = ImageDraw.Draw(page)
    draw.rounded_rectangle((35, 35, 580, 765), radius=4, outline="#777777", width=2)
    for i, line in enumerate(lines):
        draw.text((70, 90 + 36 * i), line, fill="#202020", font_size=16)
    blurred = page.filter(ImageFilter.GaussianBlur(0.55))
    if path.suffix.lower() == ".png":
        info = PngImagePlugin.PngInfo()
        if editor_software:
            info.add_text("Software", editor_software)
        blurred.save(path, format="PNG", pnginfo=info)
        return
    exif = blurred.getexif()
    if editor_software:
        exif[0x0131] = editor_software
    if paradox_exif:
        exif[0x0132] = "2026:01:01 10:00:00"
        exif.get_ifd(0x8769)[0x9003] = "2026:06:15 12:00:00"
    blurred.save(
        path, quality=72, exif=exif.tobytes() if (editor_software or paradox_exif) else b""
    )


def generate(root: Path) -> Path:
    root.mkdir(parents=True)
    samples: list[dict[str, Any]] = []
    cert_path, key_path = _deterministic_signer(root)

    invoice_lines = [
        "REPODY TEST SPECIMEN",
        "Invoice",
        "Subtotal 1000.00",
        "Tax 200.00",
        "Total 1200.00",
    ]
    bank_lines = [
        "REPODY TEST SPECIMEN",
        "Statement",
        "Opening 1000.00",
        "Deposit 500.00",
        "Balance 1500.00",
    ]

    def record(
        sample_id: str,
        filename: str,
        *,
        group: str,
        document_type: str,
        locale: str,
        variant: str,
        label: str,
        expected_codes: list[str] | None = None,
    ) -> None:
        samples.append(
            {
                "id": sample_id,
                "path": filename,
                "label": label,
                "group": group,
                "document_type": document_type,
                "locale": locale,
                "variant": variant,
                "partition": "smoke",
                "expected_codes": expected_codes or [],
            }
        )

    # 1. Genuine clean digital PDF
    (root / "inv-digital.pdf").write_bytes(_make_pdf_bytes(invoice_lines))
    record(
        "inv-digital",
        "inv-digital.pdf",
        group="inv-digital",
        document_type="invoice",
        locale="en-GB",
        variant="digital",
        label="genuine",
    )

    # 2. Genuine linearized ("Fast Web View") PDF
    (root / "inv-linearized.pdf").write_bytes(_make_pdf_bytes(bank_lines, linearize=True))
    record(
        "inv-linearized",
        "inv-linearized.pdf",
        group="inv-linearized",
        document_type="bank_statement",
        locale="en-GB",
        variant="linearized",
        label="genuine",
    )

    # 3. Genuine signed PDF (untampered, self-signed fixture cert -> untrusted CA context only)
    signed_clean = _sign_pdf(
        _make_pdf_bytes([*invoice_lines, "Ref SIGNED-OK"]), cert_path, key_path
    )
    (root / "inv-signed-clean.pdf").write_bytes(signed_clean)
    record(
        "inv-signed-clean",
        "inv-signed-clean.pdf",
        group="inv-signed-clean",
        document_type="invoice",
        locale="en-GB",
        variant="signed_clean",
        label="genuine",
        expected_codes=["PDF_SIG_UNTRUSTED_CA"],
    )

    # 4. Genuine clean image scan (passes, with a notice that its pixels were not checked)
    _render_image(root / "pay-scan-clean.jpg", ["REPODY TEST SPECIMEN", "Payslip", "Net 2400.00"])
    record(
        "pay-scan-clean",
        "pay-scan-clean.jpg",
        group="pay-scan-clean",
        document_type="payslip",
        locale="fr-FR",
        variant="scan",
        label="genuine",
        expected_codes=["IMAGE_METADATA_ONLY"],
    )

    # 5. Fraud: single-revision PDF with opaque whiteout box covering original total
    (root / "inv-whiteout.pdf").write_bytes(
        _make_pdf_bytes(invoice_lines, whiteout_replacement="Total 9200.00")
    )
    record(
        "inv-whiteout",
        "inv-whiteout.pdf",
        group="inv-whiteout",
        document_type="invoice",
        locale="en-GB",
        variant="whiteout",
        label="fraud",
        expected_codes=["PDF_TEXT_COVERED"],
    )

    # 6. Fraud: incremental revision changing total amount
    rev_edited = _append_pdf_text(
        _make_pdf_bytes([*invoice_lines, "Ref REV-1"]),
        b"BT /F1 14 Tf 300 564 Td (9200.00) Tj ET",
    )
    (root / "inv-rev-amount.pdf").write_bytes(rev_edited)
    record(
        "inv-rev-amount",
        "inv-rev-amount.pdf",
        group="inv-rev-amount",
        document_type="invoice",
        locale="en-GB",
        variant="revision_amount",
        label="fraud",
        expected_codes=["PDF_REVISION_AMOUNT_ALTERED"],
    )

    # 7. Fraud: early amount edit hidden behind 10 dummy incremental revisions
    padded = _append_pdf_text(
        _make_pdf_bytes([*bank_lines, "Ref PADDED"]),
        b"BT /F1 14 Tf 300 564 Td (7500.00) Tj ET",
    )
    for _ in range(10):
        buf = io.BytesIO(padded)
        IncrementalPdfFileWriter(buf, strict=False).write_in_place()
        padded = buf.getvalue()
    (root / "bank-rev-padded.pdf").write_bytes(padded)
    record(
        "bank-rev-padded",
        "bank-rev-padded.pdf",
        group="bank-rev-padded",
        document_type="bank_statement",
        locale="en-GB",
        variant="revision_padded_10",
        label="fraud",
        expected_codes=["PDF_REVISION_AMOUNT_ALTERED"],
    )

    # 8. Fraud: PDF modified after digital signing
    signed_tampered = _append_pdf_text(
        _sign_pdf(_make_pdf_bytes([*invoice_lines, "Ref POST-SIGN"]), cert_path, key_path),
        b"BT /F1 14 Tf 300 564 Td (9999.00) Tj ET",
    )
    (root / "inv-signed-tampered.pdf").write_bytes(signed_tampered)
    record(
        "inv-signed-tampered",
        "inv-signed-tampered.pdf",
        group="inv-signed-tampered",
        document_type="invoice",
        locale="en-GB",
        variant="modified_after_signing",
        label="fraud",
        expected_codes=["PDF_SIG_MODIFIED_AFTER_SIGNING"],
    )

    # 9. Fraud: AcroForm /V vs /AP /N shadow attack on signed PDF (substring "100" vs "100000")
    acro_base = _make_pdf_bytes([*invoice_lines, "Ref ACROFORM"])
    pdf_acro = pikepdf.open(io.BytesIO(acro_base))
    ap_stream = pdf_acro.make_stream(b"BT /F1 12 Tf (100000) Tj ET")
    widget = pdf_acro.make_indirect(
        pikepdf.Dictionary(Subtype=pikepdf.Name.Widget, AP=pikepdf.Dictionary(N=ap_stream))
    )
    parent = pdf_acro.make_indirect(
        pikepdf.Dictionary(
            FT=pikepdf.Name.Tx,
            T=pikepdf.String("amount"),
            V=pikepdf.String("100"),
            Kids=pikepdf.Array([widget]),
        )
    )
    pdf_acro.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([parent]))
    acro_buf = io.BytesIO()
    pdf_acro.save(acro_buf, deterministic_id=True)
    (root / "inv-acroform-shadow.pdf").write_bytes(
        _sign_pdf(acro_buf.getvalue(), cert_path, key_path)
    )
    record(
        "inv-acroform-shadow",
        "inv-acroform-shadow.pdf",
        group="inv-acroform-shadow",
        document_type="invoice",
        locale="en-GB",
        variant="acroform_shadow",
        label="fraud",
        expected_codes=["PDF_SIG_SHADOW_ATTACK"],
    )

    # 10. Fraud: opaque image patch pasted over the original invoice amount
    patch_pdf = pikepdf.new()
    patch_page = patch_pdf.add_blank_page(page_size=(595, 842))
    patch_font = patch_pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font,
            Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name.Helvetica,
        )
    )
    patch_img = patch_pdf.make_stream(bytes([255, 255, 255] * 16))
    patch_img.Type = pikepdf.Name.XObject
    patch_img.Subtype = pikepdf.Name.Image
    patch_img.Width = 4
    patch_img.Height = 4
    patch_img.ColorSpace = pikepdf.Name.DeviceRGB
    patch_img.BitsPerComponent = 8
    patch_page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F1=patch_font),
        XObject=pikepdf.Dictionary(Im1=patch_pdf.make_indirect(patch_img)),
    )
    patch_page.Contents = patch_pdf.make_stream(
        b"BT /F1 12 Tf 0 0 0 rg 72 720 Td (Total Due: 120.00 EUR) Tj ET\n"
        b"q 240 0 0 24 68 714 cm /Im1 Do Q\n"
        b"BT /F1 12 Tf 0 0 0 rg 72 720 Td (Total Due: 920.00 EUR) Tj ET\n"
    )
    patch_buf = io.BytesIO()
    patch_pdf.save(patch_buf, deterministic_id=True)
    (root / "inv-image-patch.pdf").write_bytes(patch_buf.getvalue())
    record(
        "inv-image-patch",
        "inv-image-patch.pdf",
        group="inv-image-patch",
        document_type="invoice",
        locale="en-GB",
        variant="image_patch_over_text",
        label="fraud",
        expected_codes=["PDF_IMAGE_OVER_TEXT"],
    )

    # 11. Fraud: image with Photoshop/GIMP EXIF editor + timestamp paradox
    _render_image(
        root / "id-exif-paradox.jpg",
        ["FICTIONAL REPODY ID SPECIMEN", "Example Person", "Sample 0042"],
        editor_software="Adobe Photoshop 26.0",
        paradox_exif=True,
    )
    record(
        "id-exif-paradox",
        "id-exif-paradox.jpg",
        group="id-exif-paradox",
        document_type="identity_doc",
        locale="en-GB",
        variant="image_exif_paradox",
        label="fraud",
        expected_codes=["IMAGE_EDITOR_METADATA", "IMAGE_TIMESTAMP_PARADOX"],
    )

    # 12. Fraud: an amount drawn with a second subset of the page's font (context only)
    (root / "inv-font-subsets.pdf").write_bytes(_font_subsets_pdf(invoice_lines[:-1], "9999.00"))
    record(
        "inv-font-subsets",
        "inv-font-subsets.pdf",
        group="inv-font-subsets",
        document_type="invoice",
        locale="en-GB",
        variant="font_subsets",
        label="fraud",
        expected_codes=["PDF_FONT_SUBSETS_MIXED"],
    )

    # Remove temporary fixture signing material from corpus dir.
    cert_path.unlink(missing_ok=True)
    key_path.unlink(missing_ok=True)

    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"samples": samples}, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for the generated smoke corpus")
    print(generate(parser.parse_args().output))
