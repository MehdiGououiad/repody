# ruff: noqa: T201 - a command-line generator reports the manifest path
"""Generate repeatable, fictional documents for the Fraud benchmark smoke partition."""

import argparse
import json
from pathlib import Path
from typing import Any

import pikepdf
from PIL import Image, ImageDraw, ImageFilter


def render_pdf(path: Path, lines: list[str], replacement: str | None = None) -> None:
    def text(line: str, y: int) -> str:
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
        content = "".join(text(line, 700 - 34 * i) for i, line in enumerate(lines))
        if replacement:
            y = 700 - 34 * (len(lines) - 1)
            content += f"q 1 1 1 rg 66 {y - 6} 245 26 re f Q\n" + text(replacement, y)
        page.Contents = pdf.make_stream(content.encode("ascii"))
        pdf.save(path, deterministic_id=True)


def render_scan(path: Path, lines: list[str]) -> None:
    page = Image.new("RGB", (620, 800), "#f5f4ed")
    draw = ImageDraw.Draw(page)
    draw.rounded_rectangle((35, 35, 580, 765), radius=4, outline="#777777", width=2)
    for i, line in enumerate(lines):
        draw.text((70, 90 + 36 * i), line, fill="#202020", font_size=16)
    page.filter(ImageFilter.GaussianBlur(0.55)).save(path, quality=56)


def generate(root: Path) -> Path:
    root.mkdir(parents=True)
    samples: list[dict[str, Any]] = []

    def add(
        group: str,
        locale: str,
        document_type: str,
        variant: str,
        label: str,
        lines: list[str],
        *,
        extracted: dict[str, Any] | None = None,
        replacement: str | None = None,
    ) -> None:
        identifier = f"{group}-{variant}"
        path = root / (identifier + (".jpg" if variant == "scan" else ".pdf"))
        if variant == "scan":
            render_scan(path, lines)
        else:
            render_pdf(path, lines, replacement)
        samples.append(
            {
                "id": identifier,
                "path": path.name,
                "label": label,
                "group": group,
                "document_type": document_type,
                "locale": locale,
                "variant": variant,
                "partition": "smoke",
                "extracted_data": extracted or {},
            }
        )

    for group, locale, header, subtotal, tax, total in (
        ("inv-en", "en-GB", "Invoice", "1000.00", "200.00", "1200.00"),
        ("inv-fr", "fr-FR", "Facture", "1 000,00", "200,00", "1 200,00"),
    ):
        lines = [
            "REPODY TEST SPECIMEN",
            header,
            f"Subtotal {subtotal}",
            f"Tax {tax}",
            f"Total {total}",
        ]
        fields = {"subtotal": subtotal, "tax": tax, "total": total}
        add(group, locale, "invoice", "digital", "genuine", lines, extracted=fields)
        add(group, locale, "invoice", "scan", "genuine", lines, extracted=fields)
        add(
            group,
            locale,
            "invoice",
            "changed_total",
            "fraud",
            [*lines[:-1], "Total 9200.00"],
            extracted=fields | {"total": "9200.00"},
        )
        add(
            group,
            locale,
            "invoice",
            "covered_total",
            "fraud",
            lines,
            extracted=fields | {"total": "9200.00"},
            replacement="Total 9200.00",
        )

    bank = [
        "REPODY TEST SPECIMEN",
        "Statement",
        "Opening 1000.00",
        "Deposit 500.00",
        "Balance 1500.00",
    ]
    entry = {
        "date": "2026-10-01",
        "description": "Deposit",
        "amount": "500.00",
        "balance": "1500.00",
    }
    balances = {"opening_balance": "1000.00", "closing_balance": "1500.00", "transactions": [entry]}
    add("bank-en", "en-GB", "bank_statement", "digital", "genuine", bank, extracted=balances)
    add("bank-en", "en-GB", "bank_statement", "scan", "genuine", bank, extracted=balances)
    add(
        "bank-en",
        "en-GB",
        "bank_statement",
        "changed_balance",
        "fraud",
        [*bank[:-1], "Balance 7500.00"],
        extracted=balances
        | {"closing_balance": "7500.00", "transactions": [entry | {"balance": "7500.00"}]},
    )
    add(
        "pay-fr",
        "fr-FR",
        "payslip",
        "scan",
        "genuine",
        ["REPODY TEST SPECIMEN", "Bulletin de paie", "Periode Octobre 2026", "Net 2400,00 EUR"],
    )
    add(
        "inv-us",
        "en-US",
        "invoice",
        "digital",
        "genuine",
        [
            "REPODY TEST SPECIMEN",
            "Invoice",
            "Invoice Date 03/05/2026",
            "Due Date 03/15/2026",
            "Subtotal 1000.00",
            "Tax 80.00",
            "Total 1080.00",
        ],
        extracted={
            "invoice_date": "03/05/2026",
            "due_date": "03/15/2026",
            "subtotal": "1000.00",
            "tax": "80.00",
            "total": "1080.00",
        },
    )
    add(
        "id-en",
        "en-GB",
        "identity_doc",
        "digital",
        "genuine",
        ["FICTIONAL REPODY ID SPECIMEN", "Example Person", "Sample 0042", "Not a credential"],
    )
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"samples": samples}, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for the generated smoke corpus")
    print(generate(parser.parse_args().output))
