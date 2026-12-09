# ruff: noqa: T201 - a command-line tool reports the manifest it wrote
"""Turn the fetched IDP datasets into an IDP benchmark manifest (benchmarks/idp/evaluate.py).

    uv run --locked python benchmarks/corpus/build_idp.py

Each sample names the frozen workflow it is extracted with (benchmarks/idp/workflows/) and the
values printed on the document, per workflow field. A scalar field lists every accepted spelling
(the dataset's normalised value and, when it has one, the raw printed form). `line_items` is a list
of rows. A field the dataset does not label is left out, so it is not scored.

Sets (docs/testing/end-to-end.md, section 1a):
- arabic-latin-invoices: the whole test split (91 invoices in Arabic, French and English, clean to
  photographed, three digit systems).
- french-invoices: the whole test split (100 French invoices).
- payslips: every payslip with an injected error or manipulation in the test split (56), plus clean
  ones up to 100, picked with a fixed seed. Displayed values are what is printed (the rules test
  uses the `correct_fields` the dataset also gives).
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from fetch import DATA, fetch
from sources import SOURCES

OUT = DATA / "idp"
SEED = 20261209


def _source(name: str) -> Path:
    return fetch(next(s for s in SOURCES if s.name == name))


def _image_suffix(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data.startswith(b"\xff\xd8"):
        return ".jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    raise ValueError("unknown image type")


def _write(relative: str, data: bytes) -> str:
    path = OUT / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path.relative_to(OUT).as_posix()


def _accepted(*values: Any) -> list[Any]:
    """The distinct non-empty spellings of one value."""
    return list(dict.fromkeys(v for v in values if v not in (None, "")))


def _vr(node: Any) -> list[Any]:
    """`{"value": ..., "raw": ...}` of the Arabic-Latin set as accepted spellings."""
    if not isinstance(node, dict):
        return []
    return _accepted(node.get("value"), node.get("raw"))


def arabic_latin() -> list[dict[str, Any]]:
    folder = _source("arabic-latin-invoices")
    columns = [
        "sample_id",
        "image",
        "primary_lang",
        "degradation_tier",
        "numeral_body",
        "canonical",
        "boxes",
    ]
    samples = []
    for row in pq.read_table(folder / "test.parquet", columns=columns).to_pylist():
        doc = json.loads(row["canonical"])
        drawn = {
            json.loads(line).get("field") for line in row["boxes"].splitlines() if line.strip()
        }
        data = row["image"]["bytes"]
        seller, buyer, totals = (
            doc.get("seller") or {},
            doc.get("buyer") or {},
            doc.get("totals") or {},
        )
        dates = doc.get("dates") or {}
        expected = {
            "invoice_number": _vr(doc.get("invoice_number")),
            "issue_date": _vr(dates.get("issue")),
            "due_date": _vr(dates.get("due")),
            "seller_name": _vr(seller.get("name")),
            "seller_tax_id": _vr(seller.get("tax_id")),
            "seller_iban": _vr(seller.get("iban")),
            "buyer_name": _vr(buyer.get("name")),
            "currency": _vr(doc.get("currency")),
            "subtotal": _vr(totals.get("subtotal")),
            "tax_amount": _vr(totals.get("tax_total")),
            "total": _vr(totals.get("grand_total")),
            "line_items": [
                {
                    key: _vr(line.get(key))
                    for key in ("description", "quantity", "unit_price", "line_total")
                    if f"line_items[{i}].{key}" in drawn
                }
                for i, line in enumerate(doc.get("line_items") or [])
                if f"line_items[{i}].description" in drawn
            ],
        }
        # The canonical record lists fields some templates never print (a receipt has no
        # due date or IBAN): score only what the page shows. Currency has no box; it is
        # printed as a symbol or code next to the amounts.
        shown = {"due_date": "dates.due", "seller_iban": "seller.iban", "buyer_name": "buyer.name",
                 "seller_tax_id": "seller.tax_id", "issue_date": "dates.issue"}  # fmt: skip
        for key, box in shown.items():
            if box not in drawn:
                expected.pop(key, None)
        samples.append(
            {
                "id": f"ali-{row['sample_id']}",
                "path": _write(f"arabic-latin/{row['sample_id']}{_image_suffix(data)}", data),
                "set": "arabic-latin-invoices",
                "workflow": "invoice",
                "locale": row["primary_lang"],
                "variant": f"{row['degradation_tier']}/{row['numeral_body'].lower()}",
                "expected": {k: v for k, v in expected.items() if v},
                # total = subtotal + tax does not hold with a discount or shipping line
                "total_adjusted": bool({"totals.discount_total", "totals.shipping"} & drawn),
            }
        )
    return samples


def french_invoices() -> list[dict[str, Any]]:
    folder = _source("french-invoices")
    table = pq.read_table(folder / "data/test-00000-of-00001.parquet")
    samples = []
    for row in table.to_pylist():
        truth = json.loads(row["ground_truth"])
        seller, client = truth.get("seller") or {}, truth.get("client") or {}
        data = row["image"]["bytes"]
        expected = {
            "invoice_number": _accepted(truth.get("invoice_number")),
            "issue_date": _accepted(truth.get("date")),
            "seller_name": _accepted(seller.get("name")),
            "seller_tax_id": _accepted(seller.get("vat_number")),
            "buyer_name": _accepted(client.get("name")),
            "subtotal": _accepted(truth.get("total_ht")),
            "tax_amount": _accepted(truth.get("vat_amount")),
            "total": _accepted(truth.get("total_ttc")),
            "line_items": [
                {
                    "description": _accepted(item.get("description")),
                    "quantity": _accepted(item.get("quantity")),
                    "unit_price": _accepted(item.get("unit_price")),
                    "line_total": _accepted(item.get("amount")),
                }
                for item in truth.get("items") or []
            ],
        }
        samples.append(
            {
                "id": f"fri-{row['id']}",
                "path": _write(f"french-invoices/{row['id']}{_image_suffix(data)}", data),
                "set": "french-invoices",
                "workflow": "invoice",
                "locale": "fr",
                "variant": f"{row['template']}/{'seen' if row['seen'] else 'unseen'}",
                "expected": {k: v for k, v in expected.items() if v},
            }
        )
    return samples


def payslips(total: int = 100) -> list[dict[str, Any]]:
    source = next(s for s in SOURCES if s.name == "payslips")
    folder = fetch(source)
    rows = pq.read_table(folder / "data/annotations/test.parquet").to_pylist()
    odd = [r for r in rows if r["scenario_type"] != "clean"]
    clean = sorted(
        (r for r in rows if r["scenario_type"] == "clean"), key=lambda r: r["document_id"]
    )
    chosen = odd + random.Random(SEED).sample(  # noqa: S311 - a fixed sample, not security
        clean, max(0, total - len(odd))
    )
    records = [json.loads(r["record_json"]) for r in chosen]
    fetch(source, tuple(rec["pdf_path"] for rec in records))
    samples = []
    for row, rec in zip(chosen, records, strict=True):
        shown = rec["displayed_fields"]

        def money(key: str, shown: dict[str, Any] = shown) -> list[Any]:
            return _accepted(shown[key] / 100) if key in shown else []

        expected = {
            "employer": _accepted(rec.get("employer")),
            "employee_name": _accepted(rec.get("employee_name")),
            "employee_id": _accepted(rec.get("employee_id")),
            "period_start": _accepted(rec.get("period_start")),
            "period_end": _accepted(rec.get("period_end")),
            "gross_pay": money("gross"),
            "tax": money("tax"),
            "other_deductions": money("deductions"),
            "net_pay": money("net"),
            "ytd_gross": money("ytd_gross"),
            "ytd_net": money("ytd_net"),
        }
        pdf = (folder / rec["pdf_path"]).read_bytes()
        samples.append(
            {
                "id": f"psl-{rec['document_id']}",
                "path": _write(f"payslips/{rec['document_id']}.pdf", pdf),
                "set": "payslips",
                "workflow": "payslip",
                "locale": "en",
                "variant": f"{row['cohort']}/{row['scenario_type']}/{row['anomaly_type']}",
                "expected": {k: v for k, v in expected.items() if v},
                "arithmetic_error": row["scenario_type"] != "clean"
                and rec["displayed_fields"].get("net")
                != rec["displayed_fields"].get("gross", 0)
                - rec["displayed_fields"].get("tax", 0)
                - rec["displayed_fields"].get("deductions", 0),
            }
        )
    return samples


def main() -> None:
    samples = arabic_latin() + french_invoices() + payslips()
    manifest = OUT / "manifest.json"
    manifest.write_text(
        json.dumps({"samples": samples}, indent=2, ensure_ascii=False) + "\n", "utf-8"
    )
    print(f"{len(samples)} samples: {manifest}")


if __name__ == "__main__":
    main()
