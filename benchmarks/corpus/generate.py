# ruff: noqa: T201, RUF001 - a CLI tool; the Arabic labels and digits are intended
"""Generate hard French and Moroccan documents with known values (docs/testing/end-to-end.md, section 1b).

    uv run --locked python benchmarks/corpus/generate.py --seed 1 --count 20
    bun benchmarks/corpus/render.mjs benchmarks/corpus/.data/generated   # HTML -> digital PDF

Every value is drawn at random from the seed and stored as ground truth before the document is
rendered, so a new seed gives documents no model can have seen. Issuers, people and banks are
fictional; no real layout or logo is copied. Types:

- `fr-invoice`: 25-60 lines over several pages, several VAT rates, discount lines, credit notes,
  French number format (`1 234,56 €`).
- `fr-payslip`: a bulletin de paie with its contribution table; net = gross - contributions - tax.
- `fr-statement`: a relevé bancaire over 3-12 pages, unruled, carried-over balances.
- `ma-invoice`: French and Arabic on one page, ICE / IF / RC / Patente, TVA 20 %, amounts in
  Western or Eastern Arabic digits.
- `ma-statement`: Arabic headers and labels, Western and Eastern Arabic digits mixed.
- `fr-long-statement`, `ma-long-statement`: the same with 500-900 rows, over 13-25 pages.

Writes `<out>/html/<id>.html` and `<out>/truth/<id>.json` (`workflow` and `expected`, in the
manifest format of build_idp.py).
"""

from __future__ import annotations

import argparse
import html
import json
import random
import string
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from fetch import DATA

CENT = Decimal("0.01")
EASTERN = str.maketrans("0123456789.,", "٠١٢٣٤٥٦٧٨٩٫٬")
FR_NAMES = ["Martin", "Bernard", "Dubois", "Lefèvre", "Moreau", "Laurent", "Girard", "Roux",
            "Fournier", "Bonnet", "Lambert", "Fontaine", "Chevalier", "Rousseau", "Blanc"]  # fmt: skip
FR_FIRST = [
    "Camille",
    "Louise",
    "Hugo",
    "Léa",
    "Lucas",
    "Chloé",
    "Nathan",
    "Manon",
    "Inès",
    "Jules",
]
MA_NAMES = [("Amine", "El Idrissi"), ("Salma", "Benjelloun"), ("Youssef", "Alaoui"),
            ("Khadija", "Tazi"), ("Mehdi", "Berrada"), ("Imane", "Chraibi"), ("Omar", "Fassi")]  # fmt: skip
FR_GOODS = ["Prestation de conseil", "Maintenance annuelle", "Licence logiciel", "Câble réseau Cat6",
            "Écran 27 pouces", "Formation sur site", "Audit de sécurité", "Hébergement mensuel",
            "Déplacement technicien", "Support premium", "Clavier sans fil", "Papier A4 (carton)",
            "Toner noir", "Installation serveur", "Développement spécifique"]  # fmt: skip
MA_GOODS = [("Ciment 50 kg", "إسمنت 50 كغ"), ("Carrelage m²", "زليج م²"), ("Peinture 20 L", "صباغة 20 ل"),
            ("Transport", "النقل"), ("Main d'œuvre", "اليد العاملة"), ("Câble électrique", "سلك كهربائي"),
            ("Robinetterie", "صنابير"), ("Location engin", "كراء آلية")]  # fmt: skip
STATEMENT_CREDITS = ["VIR SALAIRE", "VIR REMBOURSEMENT", "REMISE CHEQUE", "VIR CAF"]
STATEMENT_DEBITS = ["PRLV SEPA EDF", "CB CARREFOUR", "CB SNCF", "PRLV ASSURANCE", "VIR LOYER", "CB PHARMACIE",
                    "RETRAIT DAB", "CB AMAZON", "PRLV TELEPHONE", "CHQ 0001234", "FRAIS BANCAIRES"]  # fmt: skip
MA_STATEMENT_CREDITS = [("Virement reçu", "تحويل وارد"), ("Versement espèces", "إيداع نقدي")]
MA_STATEMENT_DEBITS = [("Retrait GAB", "سحب من الشباك"), ("Paiement carte", "أداء بالبطاقة"),
                       ("Frais de tenue", "مصاريف التسيير"), ("Prélèvement eau/électricité", "اقتطاع الماء والكهرباء")]  # fmt: skip


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def fr_amount(value: Decimal, symbol: str = " €") -> str:
    """`1 234,56 €` with the narrow no-break space French typography uses."""
    sign = "-" if value < 0 else ""
    whole, cents = f"{abs(value):.2f}".split(".")
    groups = f"{int(whole):,}".replace(",", " ")
    return f"{sign}{groups},{cents}{symbol}"


def ltr(text: object) -> str:
    """Force a number or code left to right in mixed Arabic/French text.

    An isolate (<bdi dir=ltr>) is not enough: Arabic-Indic digits are bidi class AN, and the
    space between two groups resolves to right-to-left, so 13 277.11 printed its groups
    swapped (277.11 13). An override puts every character in order.
    """
    return f'<bdo dir="ltr">{text}</bdo>'


def ma_amount(value: Decimal, eastern: bool) -> str:
    text = f"{value:,.2f}".replace(",", " ")
    return ltr(text.translate(EASTERN) if eastern else text)


def fr_date(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def _mod97_iban(country: str, bban: str) -> str:
    digits = "".join(str(int(c, 36)) for c in bban + country + "00")
    return f"{country}{98 - int(digits) % 97:02d}{bban}"


def fr_iban(rng: random.Random) -> str:
    bank, branch, account = (
        rng.randint(10000, 99999),
        rng.randint(10000, 99999),
        rng.randint(10**10, 10**11 - 1),
    )
    key = 97 - (89 * bank + 15 * branch + 3 * account) % 97
    return _mod97_iban("FR", f"{bank}{branch}{account}{key:02d}")


def ma_rib_iban(rng: random.Random) -> str:
    return _mod97_iban("MA", "".join(rng.choices(string.digits, k=24)))


def siren(rng: random.Random) -> str:
    body = [rng.randint(0, 9) for _ in range(8)]
    total = sum(sum(divmod(d * (2 if i % 2 else 1), 10)) for i, d in enumerate(body))
    return "".join(map(str, body)) + str((10 - total % 10) % 10)


def fr_vat(siren_number: str) -> str:
    return f"FR{(12 + 3 * (int(siren_number) % 97)) % 97:02d}{siren_number}"


def iban_spaced(iban: str) -> str:
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))


@dataclass
class Doc:
    id: str
    workflow: str
    locale: str
    body: str
    expected: dict[str, Any]
    direction: str = "ltr"


PAGE_CSS = """
@page { size: A4; margin: 16mm 14mm 18mm 14mm; }
body { font-family: Arial, 'Segoe UI', sans-serif; font-size: 10pt; color: #111; }
h1 { font-size: 16pt; margin: 0 0 4mm; }
table { width: 100%; border-collapse: collapse; }
thead { display: table-header-group; }
td, th { padding: 1.2mm 1.5mm; vertical-align: top; }
.lines th { border-bottom: 1px solid #333; text-align: left; }
.lines td.n, .lines th.n { text-align: right; white-space: nowrap; }
.ruled td { border-bottom: 0.5px solid #bbb; }
.box { border: 1px solid #333; padding: 2mm 3mm; }
.muted { color: #555; font-size: 8.5pt; }
.right { text-align: right; }
.ar { direction: rtl; text-align: right; font-family: 'Segoe UI', Arial, sans-serif; }
.totals td { padding: 0.8mm 1.5mm; }
"""


def page(doc: Doc) -> str:
    return (f'<!doctype html><html lang="{doc.locale}" dir="{doc.direction}"><head><meta charset="utf-8">'
            f"<title>{doc.id}</title><style>{PAGE_CSS}</style></head><body>{doc.body}</body></html>")  # fmt: skip


def e(value: object) -> str:
    return html.escape(str(value))


def fr_company(rng: random.Random) -> dict[str, str]:
    number = siren(rng)
    return {
        "name": f"{rng.choice(['Atelier', 'Groupe', 'Cabinet', 'Société', 'Ets'])} "
        f"{rng.choice(FR_NAMES)} {rng.choice(['SARL', 'SAS', 'SA', 'EURL'])}",
        "address": f"{rng.randint(1, 180)} rue {rng.choice(FR_NAMES)}, "
        f"{rng.randint(10, 95)}{rng.randint(100, 999)} {rng.choice(['Lyon', 'Lille', 'Nantes', 'Rennes', 'Tours'])}",
        "siret": number + f"{rng.randint(1, 99999):05d}",
        "vat": fr_vat(number),
        "iban": fr_iban(rng),
    }


def fr_invoice(rng: random.Random, index: int) -> Doc:
    seller, buyer = fr_company(rng), fr_company(rng)
    credit_note = rng.random() < 0.15
    issued = date(2025, 1, 1) + timedelta(days=rng.randint(0, 600))
    due = issued + timedelta(days=rng.choice([15, 30, 45, 60]))
    number = f"{'AV' if credit_note else 'FA'}-{issued.year}-{rng.randint(100, 99999):05d}"
    lines, rows = [], []
    for _ in range(rng.randint(25, 60)):
        discount = rng.random() < 0.08
        qty = Decimal(rng.randint(1, 20))
        price = money(Decimal(rng.uniform(4, 1800)))
        if discount:
            qty, price = Decimal(1), -money(Decimal(rng.uniform(5, 150)))
        rate = Decimal(rng.choice(["20", "20", "10", "5.5"]))
        total = money(qty * price) * (-1 if credit_note else 1)
        desc = "Remise commerciale" if discount else rng.choice(FR_GOODS)
        lines.append(
            {
                "description": desc,
                "quantity": qty,
                "unit_price": price,
                "line_total": total,
                "rate": rate,
            }
        )
    subtotal = sum((line["line_total"] for line in lines), Decimal(0))
    tax = sum((money(sum((x["line_total"] for x in lines if x["rate"] == r), Decimal(0)) * r / 100)
               for r in {x["rate"] for x in lines}), Decimal(0))  # fmt: skip
    total = subtotal + tax
    for line in lines:
        rows.append(f"<tr><td>{e(line['description'])}</td><td class='n'>{line['quantity']}</td>"
                    f"<td class='n'>{fr_amount(line['unit_price'])}</td><td class='n'>{fr_amount(line['rate'], ' %').replace(',00', '')}</td>"
                    f"<td class='n'>{fr_amount(line['line_total'])}</td></tr>")  # fmt: skip
    body = f"""
<table><tr><td><h1>{"AVOIR" if credit_note else "FACTURE"}</h1><b>{e(seller["name"])}</b><br>{e(seller["address"])}
<br><span class=muted>SIRET {seller["siret"]} — TVA intracom. {seller["vat"]}</span></td>
<td class=right><div class=box>N° {number}<br>Date : {fr_date(issued)}<br>Échéance : {fr_date(due)}</div></td></tr></table>
<p><b>Client :</b> {e(buyer["name"])}<br>{e(buyer["address"])}<br><span class=muted>TVA {buyer["vat"]}</span></p>
<table class="lines ruled"><thead><tr><th>Désignation</th><th class=n>Qté</th><th class=n>P.U. HT</th><th class=n>TVA</th><th class=n>Montant HT</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<table class=totals style="width:45%;margin-left:55%;margin-top:4mm">
<tr><td>Total HT</td><td class=right>{fr_amount(subtotal)}</td></tr>
<tr><td>TVA</td><td class=right>{fr_amount(tax)}</td></tr>
<tr><td><b>Total TTC</b></td><td class=right><b>{fr_amount(total)}</b></td></tr></table>
<p class=muted>Règlement par virement : IBAN {iban_spaced(seller["iban"])} — Pénalités de retard : 3 fois le taux d'intérêt légal.</p>"""
    expected = {
        "invoice_number": [number], "issue_date": [issued.isoformat()], "due_date": [due.isoformat()],
        "seller_name": [seller["name"]], "seller_tax_id": [seller["vat"]], "seller_iban": [seller["iban"]],
        "buyer_name": [buyer["name"]], "currency": ["EUR", "€"], "subtotal": [str(subtotal)],
        "tax_amount": [str(tax)], "total": [str(total)],
        "line_items": [{"description": [x["description"]], "quantity": [str(x["quantity"])],
                        "unit_price": [str(x["unit_price"])], "line_total": [str(x["line_total"])]} for x in lines],
    }  # fmt: skip
    return Doc(f"gen-fr-invoice-{index:03d}", "invoice", "fr", body, expected)


def fr_payslip(rng: random.Random, index: int) -> Doc:
    employer, first, last = fr_company(rng), rng.choice(FR_FIRST), rng.choice(FR_NAMES)
    month = date(2025, rng.randint(1, 12), 1)
    end = (month + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    gross = money(Decimal(rng.uniform(1900, 7500)))
    contributions = [("Sécurité sociale plafonnée", Decimal("6.90")), ("Sécurité sociale déplafonnée", Decimal("0.40")),
                     ("Complémentaire retraite T1", Decimal("4.01")), ("CSG déductible", Decimal("6.80")),
                     ("CSG/CRDS non déductible", Decimal("2.90")), ("Prévoyance", Decimal("0.78"))]  # fmt: skip
    rows, total_contrib = [], Decimal(0)
    for label, rate in contributions:
        amount = money(gross * Decimal("0.9825" if "CSG" in label else "1") * rate / 100)
        total_contrib += amount
        rows.append(
            f"<tr><td>{label}</td><td class=n>{fr_amount(gross, '')}</td><td class=n>{fr_amount(rate, '')}</td><td class=n>{fr_amount(amount)}</td></tr>"
        )
    taxable = gross - total_contrib + money(gross * Decimal("0.029"))
    tax = money(taxable * Decimal(rng.choice(["0", "2.5", "5.8", "9.6", "12.4"])) / 100)
    net = gross - total_contrib - tax
    months = month.month
    ytd_gross, ytd_net = gross * months, net * months
    matricule = f"{rng.randint(1000, 99999):05d}"
    body = f"""
<table><tr><td><h1>BULLETIN DE PAIE</h1><b>{e(employer["name"])}</b><br>{e(employer["address"])}<br>
<span class=muted>SIRET {employer["siret"]} — Code APE 6201Z — Convention collective Syntec</span></td>
<td class=right><div class=box>Période du {fr_date(month)} au {fr_date(end)}<br>Paiement le {fr_date(end)}</div></td></tr></table>
<div class=box style="margin:3mm 0"><b>{e(first)} {e(last.upper())}</b> — Matricule {matricule}<br>Emploi : Ingénieur d'études — Statut cadre</div>
<table class="lines ruled"><thead><tr><th>Rubrique</th><th class=n>Base</th><th class=n>Taux</th><th class=n>Part salarié</th></tr></thead>
<tbody><tr><td>Salaire de base</td><td class=n>151,67 h</td><td></td><td class=n>{fr_amount(gross)}</td></tr>
<tr><td><b>SALAIRE BRUT</b></td><td></td><td></td><td class=n><b>{fr_amount(gross)}</b></td></tr>{"".join(rows)}
<tr><td><b>Total cotisations salariales</b></td><td></td><td></td><td class=n><b>{fr_amount(total_contrib)}</b></td></tr>
<tr><td>Net à payer avant impôt sur le revenu</td><td></td><td></td><td class=n>{fr_amount(gross - total_contrib)}</td></tr>
<tr><td>Impôt sur le revenu prélevé à la source (net imposable {fr_amount(taxable)})</td><td></td><td></td><td class=n>{fr_amount(tax)}</td></tr>
</tbody></table>
<table class=totals style="width:50%;margin-left:50%;margin-top:3mm"><tr><td><b>NET À PAYER</b></td><td class=right><b>{fr_amount(net)}</b></td></tr></table>
<p class=muted>Cumuls annuels — Brut : {fr_amount(ytd_gross)} — Net payé : {fr_amount(ytd_net)}</p>"""
    expected = {
        "employer": [employer["name"]], "employee_name": [f"{first} {last.upper()}", f"{first} {last}"],
        "employee_id": [matricule], "period_start": [month.isoformat()], "period_end": [end.isoformat()],
        "gross_pay": [str(gross)], "tax": [str(tax)], "other_deductions": [str(total_contrib)],
        "net_pay": [str(net)], "ytd_gross": [str(ytd_gross)], "ytd_net": [str(ytd_net)],
    }  # fmt: skip
    return Doc(f"gen-fr-payslip-{index:03d}", "payslip", "fr", body, expected)


def statement(
    rng: random.Random, index: int, moroccan: bool, rows_between: tuple[int, int] = (60, 300)
) -> Doc:
    eastern = moroccan and rng.random() < 0.5
    first, last = rng.choice(MA_NAMES) if moroccan else (rng.choice(FR_FIRST), rng.choice(FR_NAMES))
    holder = f"{first} {last}"
    iban = ma_rib_iban(rng) if moroccan else fr_iban(rng)
    start = date(2025, rng.randint(1, 11), 1)
    end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    opening = money(Decimal(rng.uniform(-800, 25000)))
    balance, credits, debits, rows, transactions = opening, Decimal(0), Decimal(0), [], []
    day = start
    for _ in range(rng.randint(*rows_between)):
        day = min(end, day + timedelta(days=rng.choice([0, 0, 1, 2])))
        is_credit = rng.random() < 0.22
        amount = money(Decimal(rng.uniform(200, 4000) if is_credit else rng.uniform(3, 900)))
        if moroccan:
            label = rng.choice(MA_STATEMENT_CREDITS if is_credit else MA_STATEMENT_DEBITS)[
                rng.randint(0, 1)
            ]
        else:
            label = rng.choice(STATEMENT_CREDITS if is_credit else STATEMENT_DEBITS)
        balance += amount if is_credit else -amount
        credits += amount if is_credit else 0
        debits += 0 if is_credit else amount
        shown = ma_amount(amount, eastern) if moroccan else fr_amount(amount, "")
        stamp = ltr(day.strftime("%d/%m/%Y").translate(EASTERN)) if eastern else fr_date(day)
        rows.append(
            f"<tr><td>{stamp}</td><td>{e(label)}</td><td class=n>{'' if is_credit else shown}</td><td class=n>{shown if is_credit else ''}</td></tr>"
        )
        transactions.append(
            {
                "date": [day.isoformat()],
                "label": [label],
                "debit": [] if is_credit else [str(amount)],
                "credit": [str(amount)] if is_credit else [],
            }
        )
    fmt = (lambda v: ma_amount(v, eastern)) if moroccan else (lambda v: fr_amount(v, ""))
    if moroccan:
        bank = rng.choice(["Banque Atlas du Commerce", "Crédit de l'Oriental Fictif"])
        head = f"""<table><tr><td><h1>Relevé de compte</h1><b>{bank}</b></td><td class=ar><h1>كشف الحساب</h1>{e(bank)}</td></tr></table>
<div class=box>Titulaire / صاحب الحساب : <b>{e(holder)}</b><br>RIB / IBAN : {ltr(iban_spaced(iban))}<br>
Période / الفترة : {ltr(fr_date(start))} — {ltr(fr_date(end))}</div>
<p class=ar>الرصيد السابق : {fmt(opening)} درهم</p><p>Solde précédent : {fmt(opening)} MAD</p>"""
        cols = "<th>التاريخ Date</th><th>البيان Libellé</th><th class=n>مدين Débit</th><th class=n>دائن Crédit</th>"
        foot = f"<p class=ar>مجموع العمليات المدينة : {fmt(debits)} — مجموع العمليات الدائنة : {fmt(credits)}</p><p><b>Nouveau solde / الرصيد الجديد : {fmt(balance)} MAD</b></p>"
    else:
        bank = rng.choice(["Banque Populaire Fictive", "Caisse Régionale d'Exemple"])
        head = f"""<h1>RELEVÉ DE COMPTE</h1><b>{bank}</b><div class=box style="margin:3mm 0">Titulaire : <b>{e(holder)}</b><br>
IBAN : {iban_spaced(iban)}<br>Du {fr_date(start)} au {fr_date(end)}</div><p>Ancien solde au {fr_date(start)} : {fmt(opening)} EUR</p>"""
        cols = "<th>Date</th><th>Libellé</th><th class=n>Débit</th><th class=n>Crédit</th>"
        foot = f"<p>Total des opérations : débits {fmt(debits)} — crédits {fmt(credits)}</p><p><b>Nouveau solde au {fr_date(end)} : {fmt(balance)} EUR</b></p>"
    body = f"{head}<table class=lines><thead><tr>{cols}</tr></thead><tbody>{''.join(rows)}</tbody></table>{foot}"
    expected = {
        "bank_name": [bank], "account_holder": [holder], "iban": [iban],
        "period_start": [start.isoformat()], "period_end": [end.isoformat()],
        "opening_balance": [str(opening)], "closing_balance": [str(balance)],
        "total_debits": [str(debits)], "total_credits": [str(credits)],
        "transactions": transactions,
    }  # fmt: skip
    kind = "ma-statement" if moroccan else "fr-statement"
    return Doc(
        f"gen-{kind}-{index:03d}", "bank_statement", "ar" if moroccan else "fr", body, expected
    )


def long_statement(rng: random.Random, index: int, moroccan: bool) -> Doc:
    """More rows than one model answer can hold."""
    doc = statement(rng, index, moroccan, rows_between=(500, 900))
    return replace(doc, id=doc.id.replace("statement", "long-statement"))


def ma_invoice(rng: random.Random, index: int) -> Doc:
    eastern = rng.random() < 0.4
    seller = rng.choice(["Atlas Matériaux SARL", "Société Oasis Bâtiment", "Rif Distribution SA"])
    seller_ar = {"Atlas Matériaux SARL": "شركة الأطلس للمواد", "Société Oasis Bâtiment": "شركة الواحة للبناء",
                 "Rif Distribution SA": "شركة الريف للتوزيع"}[seller]  # fmt: skip
    buyer = f"{rng.choice(MA_NAMES)[1]} Travaux SARL"
    ice = "".join(rng.choices(string.digits, k=15))
    tax_if = str(rng.randint(10**7, 10**8 - 1))
    issued = date(2025, 1, 1) + timedelta(days=rng.randint(0, 600))
    number = f"F{issued.year}/{rng.randint(1, 9999):04d}"
    lines, rows = [], []
    for _ in range(rng.randint(4, 18)):
        fr_label, ar_label = rng.choice(MA_GOODS)
        qty, price = Decimal(rng.randint(1, 120)), money(Decimal(rng.uniform(15, 3500)))
        total = money(qty * price)
        lines.append(
            {
                "description": f"{fr_label} / {ar_label}",
                "quantity": qty,
                "unit_price": price,
                "line_total": total,
            }
        )
        num = lambda v: ma_amount(v, eastern)  # noqa: E731
        rows.append(
            f"<tr><td>{e(fr_label)} <span class=ar>{e(ar_label)}</span></td><td class=n>{str(qty).translate(EASTERN) if eastern else qty}</td><td class=n>{num(price)}</td><td class=n>{num(total)}</td></tr>"
        )
    subtotal = sum((x["line_total"] for x in lines), Decimal(0))
    tax = money(subtotal * Decimal("0.20"))
    total = subtotal + tax
    num = lambda v: ma_amount(v, eastern)  # noqa: E731
    body = f"""
<table><tr><td><h1>FACTURE</h1><b>{e(seller)}</b><br>ICE : {ice}<br>IF : {tax_if} — RC : {rng.randint(10000, 999999)} — Patente : {rng.randint(10**7, 10**8 - 1)}</td>
<td class=ar><h1>فاتورة</h1><b>{seller_ar}</b><br>التعريف الموحد للمقاولة : {ltr(ice)}</td></tr></table>
<div class=box style="margin:3mm 0">N° / رقم الفاتورة : {ltr(number)}<br>Date / التاريخ : {ltr(fr_date(issued))}<br>Client / الزبون : <b>{e(buyer)}</b></div>
<table class="lines ruled"><thead><tr><th>Désignation / الوصف</th><th class=n>Qté / الكمية</th><th class=n>P.U. / ثمن الوحدة</th><th class=n>Montant / المبلغ</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<table class=totals style="width:55%;margin-left:45%;margin-top:3mm">
<tr><td>Total HT / المجموع دون احتساب الرسوم</td><td class=right>{num(subtotal)} DH</td></tr>
<tr><td>TVA 20 % / الضريبة على القيمة المضافة</td><td class=right>{num(tax)} DH</td></tr>
<tr><td><b>Total TTC / المبلغ الإجمالي</b></td><td class=right><b>{num(total)} DH</b></td></tr></table>"""
    expected = {
        "invoice_number": [number], "issue_date": [issued.isoformat()], "seller_name": [seller, seller_ar],
        "seller_tax_id": [ice, tax_if], "buyer_name": [buyer], "currency": ["MAD", "DH"],
        "subtotal": [str(subtotal)], "tax_amount": [str(tax)], "total": [str(total)],
        "line_items": [{"description": [x["description"], x["description"].split(" / ")[0]], "quantity": [str(x["quantity"])],
                        "unit_price": [str(x["unit_price"])], "line_total": [str(x["line_total"])]} for x in lines],
    }  # fmt: skip
    return Doc(f"gen-ma-invoice-{index:03d}", "invoice", "ar", body, expected)


KINDS = {
    "fr-invoice": fr_invoice,
    "fr-payslip": fr_payslip,
    "fr-statement": lambda rng, i: statement(rng, i, moroccan=False),
    "ma-invoice": ma_invoice,
    "ma-statement": lambda rng, i: statement(rng, i, moroccan=True),
    "fr-long-statement": lambda rng, i: long_statement(rng, i, moroccan=False),
    "ma-long-statement": lambda rng, i: long_statement(rng, i, moroccan=True),
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate hard FR/MA documents with known values.")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--count", type=int, default=20, help="documents per type")
    parser.add_argument("--out", type=Path, default=DATA / "generated")
    args = parser.parse_args()
    rng = random.Random(args.seed)  # noqa: S311 - reproducible test data, not security
    for folder in ("html", "truth"):
        (args.out / folder).mkdir(parents=True, exist_ok=True)
    for kind, make in KINDS.items():
        for index in range(args.count):
            doc = make(rng, index)
            (args.out / "html" / f"{doc.id}.html").write_text(page(doc), "utf-8")
            truth = {"id": doc.id, "set": f"generated/{kind}", "workflow": doc.workflow,
                     "locale": doc.locale, "seed": args.seed, "expected": doc.expected}  # fmt: skip
            (args.out / "truth" / f"{doc.id}.json").write_text(
                json.dumps(truth, ensure_ascii=False, indent=1), "utf-8"
            )
    print(f"{len(KINDS) * args.count} documents: {args.out}")


if __name__ == "__main__":
    main()
