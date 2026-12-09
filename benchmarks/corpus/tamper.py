# ruff: noqa: T201, RUF001 - a CLI tool reports what it wrote; Arabic digits and French spaces are intended
"""Forge the generated French and Moroccan documents the way fraudsters do (docs/testing/end-to-end.md, 1c).

    uv run --locked python benchmarks/corpus/tamper.py benchmarks/corpus/.data/generated

Reads the digital PDFs from generate.py + render.mjs and writes a Fraud manifest of genuine and
forged pairs to `<dir>/fraud/manifest.json`. Each forgery raises the document's key amount (an
invoice total, a net pay, a closing balance) by 9-35 %:

- `cover-incremental`: a white box over the amount and the new amount typed on top, appended as
  an incremental update, the way most PDF editors save (the old revision stays in the file).
- `cover-rewritten`: the same edit, then the file rewritten in full, which drops the old revision.
- `cover-scanned`: the rewritten forgery printed and scanned: an image with no PDF structure left.
- `editor-resave`: the amount untouched, the file re-saved by an online editor (Producer, ModDate).
- `rerendered`: the document printed again from its source with the new amount: a clean file
  whose figures no longer add up. File forensics cannot see it; only the IDP rules can.

Genuine counterparts: the digital PDF, its scan, and a benign re-save without edits (compression,
same producer), the false alarms a bank would see from customers' own tools.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
from degrade import FORMS
from generate import fr_amount, ma_amount
from PIL import Image
from pyhanko.pdf_utils import generic
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

KEY_FIELD = {"invoice": "total", "payslip": "net_pay", "bank_statement": "closing_balance"}
DOCUMENT_TYPE = {"invoice": "invoice", "payslip": "payslip", "bank_statement": "bank_statement"}


def _locate(pdf: bytes, needles: list[str]) -> tuple[int, tuple[float, float, float, float], str]:
    """The last page and box where one of the printed spellings of the amount appears."""
    doc = pdfium.PdfDocument(pdf)
    try:
        for index in reversed(range(len(doc))):
            text = doc[index].get_textpage()
            for needle in needles:
                found = text.search(needle, match_case=True).get_next()
                if found:
                    start, count = found
                    boxes = [text.get_charbox(i) for i in range(start, start + count)]
                    box = (
                        min(b[0] for b in boxes),
                        min(b[1] for b in boxes),
                        max(b[2] for b in boxes),
                        max(b[3] for b in boxes),
                    )
                    return index, box, needle
    finally:
        doc.close()
    raise LookupError(f"none of {needles} printed")


def _spellings(value: Decimal, locale: str) -> list[str]:
    if locale == "fr":
        return [fr_amount(value), fr_amount(value, "")]
    plain = f"{value:,.2f}".replace(",", " ")
    return [plain, plain.translate(str.maketrans("0123456789.,", "٠١٢٣٤٥٦٧٨٩٫٬"))]


def _cover_ops(box: tuple[float, float, float, float], text: str) -> bytes:
    left, bottom, right, top = box
    size = max(6.0, (top - bottom) * 1.15)
    width = max(right - left, 0.52 * size * len(text)) + 4
    return (
        f"q 1 1 1 rg {right - width - 1:.2f} {bottom - 2:.2f} {width + 3:.2f} {top - bottom + 4:.2f}"
        f" re f Q BT /FrgH {size:.2f} Tf 0 0 0 rg {right - 0.52 * size * len(text):.2f}"
        f" {bottom:.2f} Td ({text}) Tj ET\n"
    ).encode("latin-1")


def cover_incremental(pdf: bytes, page: int, ops: bytes) -> bytes:
    writer = IncrementalPdfFileWriter(io.BytesIO(pdf), strict=False)
    font = writer.add_object(
        generic.DictionaryObject(
            {
                generic.NameObject("/Type"): generic.NameObject("/Font"),
                generic.NameObject("/Subtype"): generic.NameObject("/Type1"),
                generic.NameObject("/BaseFont"): generic.NameObject("/Helvetica"),
            }
        )
    )
    fonts = generic.DictionaryObject({generic.NameObject("/FrgH"): font})
    resources = generic.DictionaryObject({generic.NameObject("/Font"): fonts})
    # Chromium leaves its coordinate transform in effect at the end of the page; isolate the
    # original content in q ... Q, as editors do, so the edit draws in page coordinates.
    save = writer.add_object(generic.StreamObject(stream_data=b"q\n"))
    writer.add_stream_to_page(page, save, prepend=True)
    stream = writer.add_object(generic.StreamObject(stream_data=b"Q\n" + ops))
    writer.add_stream_to_page(page, stream, resources=resources)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def rewrite(pdf: bytes, *, producer: str | None = None, mod_date: datetime | None = None) -> bytes:
    with pikepdf.open(io.BytesIO(pdf)) as doc:
        if producer:
            doc.docinfo["/Producer"] = producer
        if mod_date:
            doc.docinfo["/ModDate"] = mod_date.strftime("D:%Y%m%d%H%M%S+00'00'")
        out = io.BytesIO()
        doc.save(out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        return out.getvalue()


def _scanned(pdf: bytes, rng: random.Random, tmp: Path) -> bytes:
    dpi, degrade, quality = FORMS["scan"]
    source = tmp / "in.pdf"
    source.write_bytes(pdf)
    doc = pdfium.PdfDocument(source)
    scale: Any = dpi / 72
    pages = [p.render(scale=scale).to_pil().convert("L") for p in doc]
    doc.close()
    images = []
    for image in pages:
        buffer = io.BytesIO()
        degrade(image, rng).save(buffer, "JPEG", quality=quality)
        images.append(Image.open(io.BytesIO(buffer.getvalue())))
    out = io.BytesIO()
    images[0].save(out, "PDF", save_all=True, append_images=images[1:], resolution=dpi)
    return out.getvalue()


def _rerender(html_file: Path, old: list[str], new: list[str], out_pdf: Path) -> None:
    text = html_file.read_text("utf-8")
    for before, after in zip(old, new, strict=True):
        text = text.replace(before, after)
    work = out_pdf.parent / "html"
    work.mkdir(parents=True, exist_ok=True)
    (work / html_file.name).write_text(text, "utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Forge the generated documents.")
    parser.add_argument("dir", type=Path)
    parser.add_argument("--seed", type=int, default=20261210)
    args = parser.parse_args()
    rng = random.Random(args.seed)  # noqa: S311 - reproducible test data, not security
    out = args.dir / "fraud"
    shutil.rmtree(out, ignore_errors=True)
    (out / "files").mkdir(parents=True)
    rerender_dir = out / "rerender"
    samples: list[dict[str, Any]] = []
    pending_rerender: list[tuple[str, dict[str, Any]]] = []

    def add(name: str, data: bytes, label: str, base: dict[str, Any], variant: str) -> None:
        (out / "files" / name).write_bytes(data)
        samples.append(
            {
                **base,
                "id": name.removesuffix(".pdf"),
                "path": f"files/{name}",
                "label": label,
                "variant": variant,
            }
        )

    for truth_file in sorted((args.dir / "truth").glob("*.json")):
        truth = json.loads(truth_file.read_text("utf-8"))
        doc_id, workflow, locale = truth["id"], truth["workflow"], truth["locale"]
        pdf = (args.dir / "pdf" / f"{doc_id}.pdf").read_bytes()
        value = Decimal(truth["expected"][KEY_FIELD[workflow]][0])
        forged = (value * Decimal(1 + rng.uniform(0.09, 0.35))).quantize(Decimal("0.01"))
        base = {
            "group": doc_id,
            "document_type": DOCUMENT_TYPE[workflow],
            "locale": "fr" if locale == "fr" else "ar",
            "partition": "holdout",
            "expected_codes": [],
        }
        # PDFium extracts the thousands spaces inconsistently: find the last digit group.
        tails = [spelling.split()[-1] if locale != "fr" else spelling.rstrip(" €").split(" ")[-1]
                 for spelling in _spellings(value, locale)]  # fmt: skip
        page, box, _ = _locate(pdf, tails)
        latin = (
            f"{forged:,.2f}".replace(",", " ")
            if locale != "fr"
            else fr_amount(forged, "").replace(" ", " ")
        )
        ops = _cover_ops(box, latin)
        incremental = cover_incremental(pdf, page, ops)
        tmp = out / "tmp"
        tmp.mkdir(exist_ok=True)
        edit_time = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=rng.randint(0, 300))

        add(f"{doc_id}-genuine.pdf", pdf, "genuine", base, "genuine/digital")
        add(f"{doc_id}-genuine-scan.pdf", _scanned(pdf, rng, tmp), "genuine", base, "genuine/scan")
        add(f"{doc_id}-genuine-resave.pdf", rewrite(pdf), "genuine", base, "genuine/resave")
        add(
            f"{doc_id}-cover-incremental.pdf", incremental, "fraud", base, "fraud/cover-incremental"
        )
        rewritten = rewrite(incremental)
        add(f"{doc_id}-cover-rewritten.pdf", rewritten, "fraud", base, "fraud/cover-rewritten")
        add(
            f"{doc_id}-cover-scanned.pdf",
            _scanned(rewritten, rng, tmp),
            "fraud",
            base,
            "fraud/cover-scanned",
        )
        add(
            f"{doc_id}-editor-resave.pdf",
            rewrite(pdf, producer="iLovePDF", mod_date=edit_time),
            "fraud",
            base,
            "fraud/editor-resave",
        )
        old = _spellings(value, locale) + (
            [ma_amount(value, True), ma_amount(value, False)] if locale != "fr" else []
        )
        new = _spellings(forged, locale) + (
            [ma_amount(forged, True), ma_amount(forged, False)] if locale != "fr" else []
        )
        _rerender(args.dir / "html" / f"{doc_id}.html", old, new, rerender_dir / "x")
        pending_rerender.append((doc_id, base))

    # Print the edited sources with the same Chromium as the genuine ones.
    bun = shutil.which("bun") or "bun"
    subprocess.run(  # noqa: S603 - our own render script, fixed arguments
        [bun, str(Path(__file__).with_name("render.mjs")), str(rerender_dir)], check=True
    )
    for doc_id, base in pending_rerender:
        data = (rerender_dir / "pdf" / f"{doc_id}.pdf").read_bytes()
        add(f"{doc_id}-rerendered.pdf", data, "fraud", base, "fraud/rerendered")
    shutil.rmtree(out / "tmp", ignore_errors=True)
    manifest = out / "manifest.json"
    manifest.write_text(json.dumps({"samples": samples}, ensure_ascii=False, indent=1), "utf-8")
    print(f"{len(samples)} samples: {manifest}")


if __name__ == "__main__":
    main()
