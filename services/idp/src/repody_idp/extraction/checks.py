"""Check each extracted value against the text printed on the document.

Pure comparison, no I/O. Only values a reader can look up are checked: amounts, dates, IBANs,
currencies and codes such as an invoice number. A value that fits nothing printed is a ``mismatch``.

A name, or a whole number under 100, that is not printed is ``not_checked``: its spelling varies, or
OCR missed it, so it is not called wrong, but a person must look. Printed, a name is located when
one line holds it; when its words are on several lines, or the number is small (printed all over a
page), finding it proves too little and it has no entry. Other types (a choice, a country) have no
check.

A PDF's own text can say something else than its page shows, and the model reads that text too. So a
value found there must also be seen by OCR, on pages OCR can read.

In a long answer the model can write the same rows twice, each value of them printed. So a row may
not come back more often than its rarest value is printed.

A number is compared whole. ``418,90`` is not found in ``1 418,90``: dropping the leading thousands
is the misreading this check exists for.

The sign counts too: ``170,21`` is not what a credit note printing ``-170,21`` says. A value without
the minus is wrong when every place that prints it has one, in the PDF's own text or in what OCR saw
(either can lose a dash). A value with a minus needs one place that has it. On a credit note the model
often leaves out a minus printed another way, ``(170,21)``, ``170,21-`` or ``170,21 CR``: there the
sign is taken from the page (``with_printed_signs``). When every line is of one unit, its price and its
amount are the same number, printed with and without a minus: nothing tells which column is which, so a
person looks (``sign``).

An IBAN must also have valid check digits: a VAT number printed on the page is not one. An IBAN field
left empty is ``missing`` when the page prints a valid one.

``05/11/2026`` is two dates. The document's other dates tell which (``25/11/2026``). Else the day comes
first, except in dollars: both orders are in use there, so a person looks. ``day_month`` says so.

A currency is wrong when every currency the page names is another one (``currency``).

OCR slips that leave every digit right do not count against a value: a space after the decimal mark
(``1 418, 90``), a label run into a code (``SIRET42074353689602``), a lost first letter.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Set
from datetime import date
from decimal import Decimal
from itertools import islice
from typing import Any, Literal

from stdnum import iban
from stdnum.iso7064 import mod_97_10

from repody_common.contracts import CheckReason, CheckSource, CheckStatus, ValueCheck
from repody_common.document_templates import SchemaField, is_empty, scalar_type
from repody_idp.extraction import currency
from repody_idp.extraction.fields import cells, leaves
from repody_idp.extraction.printed import Line

SMALLEST_WHOLE_NUMBER = 100
_NUMBER_TYPES = frozenset({"number", "integer"})
_DATE_TYPES = frozenset({"date", "date-time"})
_TEXT_TYPES = frozenset({"verbatim-string", "iban"})

_CHARACTERS = str.maketrans(
    {"٫": ".", "٬": ",", "،": ",", "’": "'", "−": "-", "–": "-", "º": "°", "№": "#", "٪": "%"}  # noqa: RUF001
)
# Thousands in groups of three with one separator, or plain digits; then the decimals.
_GROUPED = r"\d{1,3}([ .,'])\d{3}(?:\1\d{3})*(?!\d)(?:[.,]\d+)?"
_NUMBER = re.compile(rf"(?:{_GROUPED}|\d+(?:[.,]\d+)?)(\s?%)?")
# What stands before and after a negative amount: ``-170,21``, ``-€170``, ``-R 170``, ``170,21-``. Only
# an amount with decimals is negative in brackets or after a dash and a space (``Avoir - 170,21``):
# before a whole number those are a separator, a list or a year. A dash between two figures is a range.
_CURRENCY = r"(?:[€£]|[a-z]{0,2}\$|r|dhs?|eur|usd|gbp|mad|zar|nad)"
_MINUS_BEFORE = re.compile(rf"(?:^|[\s(:|€$£])-(?:{_CURRENCY}\s?)?$")
_SPACED_MINUS_BEFORE = re.compile(rf"(?:^|[^\d\s]\s)-\s(?:{_CURRENCY}\s?)?$")
_MINUS_AFTER = re.compile(r"-(?!\s*\d)(?=$|[\s)|€$£])")
_BRACKET_BEFORE = re.compile(rf"\((?:{_CURRENCY}\s?)?$")
_BRACKET_AFTER = re.compile(rf"\s?{_CURRENCY}?\s?\)")
# Only on a credit note: on a bank statement ``CR`` marks money that came in.
_CREDIT_AFTER = re.compile(r"\s?cr\b")
_SPACED_DECIMALS = re.compile(r"(?<=\d)([.,]) (?=\d\d(?!\d|[.,]\d))")
# Where OCR ran a label into a code: ``NuméroINV-001598``, ``SIRET42074353689602``. In capitals only
# (``TVAFR78420743536``) nothing tells where the code starts, and ``R78420743536`` would pass too.
_LABEL_END = re.compile(r"(?<=[^\W\d_A-Z])(?=[A-Z])|(?<=[^\W\d_]{4})(?=\d)")
# At least this many digits still tell a code apart when its first letter was not read.
LONG_CODE_DIGITS = 8
_DATE_NUMERIC = re.compile(r"(?<!\d)(\d{1,4})\s?[/.\-]\s?(\d{1,2})\s?[/.\-]\s?(\d{1,4})(?!\d)")
_DATE_WORDS = re.compile(
    r"(?<!\d)(\d{1,2})(?:er|st|nd|rd|th)?[\s\-.,]*([^\W\d_]{3,})\.?[\s\-.,]*(\d{4})(?!\d)"
    r"|([^\W\d_]{3,})\.?\s*(\d{1,2})(?:st|nd|rd|th)?[\s,]+(\d{4})(?!\d)"
)
type _Order = Literal["day_first", "month_first"]
# An IBAN, or a RIB of 24 digits, in groups however they are spaced.
_ACCOUNT = re.compile(r"(?<![A-Z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]+)+|(?<!\d)\d(?: ?\d){23}(?!\d)")
_MONTHS = {
    name: month
    for month, names in enumerate(
        (
            "jan janv janvier january يناير",
            "feb fev fevr fevrier february فبراير",
            "mar mars march مارس",
            "apr avr avril april ابريل",
            "mai may ماي مايو",
            "jun juin june يونيو",
            "jul juil juillet july يوليو يوليوز",
            "aug aou aout august غشت اغسطس",
            "sep sept septembre september شتنبر سبتمبر",
            "oct octobre october اكتوبر",
            "nov novembre november نونبر نوفمبر",
            "dec decembre december دجنبر ديسمبر",
        ),
        1,
    )
    for name in names.split()
}


def check_values(
    schema: list[SchemaField],
    values: dict[str, Any],
    lines: Iterable[Line],
    *,
    complete: bool,
    ocr_pages: Set[int] = frozenset(),
    credit_note: bool = False,
) -> dict[str, ValueCheck]:
    """One check per value that can be looked up, by its key (``total``, ``lines[0].total``).

    ``complete``: every page sent to the model was read. Otherwise, or when fewer than half of the
    values are found (a script the OCR cannot read, a font that decodes to the wrong characters),
    the printed text proves nothing against a value: it is ``not_checked``.

    ``ocr_pages`` (from 1): the pages OCR has read, whether or not it found text there.
    ``credit_note``: ``170,21 CR`` is a negative amount.
    """
    lines = list(lines)
    printed = _Printed(lines, credit_note=credit_note)
    checks: dict[str, ValueCheck] = {}
    missed: list[str] = []
    reasons: dict[str, CheckReason] = {}
    unseen: list[str] = []  # found, but not shown on the page, not that often, or not an IBAN
    legible = {page for page in ocr_pages if printed.legible(page)}
    found_count = 0
    for leaf, field, _ in leaves(schema):
        if complete and field.children:
            unseen += _repeated(field, values.get(leaf), leaf, printed)
        for key, kind, value in cells(field, values.get(leaf), leaf):
            found, conclusive = printed.find(kind, value)
            if kind == "iban" and not _is_account(str(value)):
                reasons[key] = "check_digits"
            if found:
                checks[key] = _located(found)
                found_count += conclusive
                if key in reasons or (conclusive and _hidden(found, legible)):
                    unseen.append(key)
            elif conclusive:
                missed.append(key)
                if kind in _NUMBER_TYPES and printed.has_number(value):
                    reasons[key] = "sign"
            elif not printed.mentions(kind, value):
                checks[key] = ValueCheck(status="not_checked")
    readable = complete and found_count >= len(missed)
    status: CheckStatus = "mismatch" if readable else "not_checked"
    checks |= {key: ValueCheck(status=status, reason=reasons.get(key)) for key in missed}
    checks |= {
        key: ValueCheck(status="mismatch", reason=reasons.get(key))
        for key in unseen
        if key in checks
    }
    checks |= _doubts(schema, values, lines, printed, checks, legible)
    return checks | (_unsigned(schema, values, printed, checks) if credit_note else {})


def with_printed_signs(
    schema: list[SchemaField], values: dict[str, Any], lines: Iterable[Line]
) -> dict[str, Any]:
    """The values of a credit note, with the minus its page prints for them.

    A column of a table has the sign of most of its numbers. A number printed with and without a
    minus (a line of one unit: its price, then its amount) has the sign of its column, or of the
    other numbers outside the tables.
    """
    printed = _Printed(lines, credit_note=True)
    groups: dict[str, list[Any]] = defaultdict(list)
    for leaf, field, _ in leaves(schema):
        for key, kind, value in cells(field, values.get(leaf), leaf):
            if kind in _NUMBER_TYPES and isinstance(value, int | float):
                groups[_column(key)].append(value)
    negative = {
        name
        for name, found in groups.items()
        if (minus := sum(map(printed.only_negative, found)))
        and (not name or minus > sum(not printed.also_negative(value) for value in found))
    }

    def signed(value: Any, field: SchemaField, key: str) -> Any:
        if isinstance(value, list):
            return [signed(item, field, f"{key}[0]") for item in value]
        if isinstance(value, dict):
            by_name = {child.name: child for child in field.children}
            return {
                name: signed(cell, by_name[name], f"{key}.{name}") if name in by_name else cell
                for name, cell in value.items()
            }
        if scalar_type(field.template_type) not in _NUMBER_TYPES or isinstance(value, bool):
            return value
        if not isinstance(value, int | float) or value <= 0:
            return value
        # A number in no table stands for itself.
        alone = not _column(key) and printed.only_negative(value)
        shared = _column(key) in negative and printed.also_negative(value)
        return -value if alone or shared else value

    return values | {
        leaf: signed(values.get(leaf), field, leaf) for leaf, field, _ in leaves(schema)
    }


def _column(key: str) -> str:
    """The column of a value in a table; empty for the values outside the tables."""
    return re.sub(r"\[\d+\]", "[]", key) if "[" in key else ""


def _hidden(found: list[Line], legible: Set[int]) -> bool:
    """Only the PDF's own text has the value, on pages whose figures OCR can read."""
    return all(line.source == "pdf_text" and line.page in legible for line in found)


def _located(found: list[Line]) -> ValueCheck:
    """Where the value is printed. Printed twice, its page or box would be a guess."""
    # The PDF's own text places a value better than OCR, which has read the same line.
    found = [line for line in found if line.source == "pdf_text"] or found
    pages = {line.page for line in found}
    return ValueCheck(
        status="confirmed",
        source=found[0].source,
        page=found[0].page if len(pages) == 1 else None,
        box=_rounded(found[0]) if len(found) == 1 else None,
    )


def _rounded(line: Line) -> tuple[float, float, float, float] | None:
    if line.box is None:
        return None
    left, top, right, bottom = (round(min(max(side, 0.0), 1.0), 4) for side in line.box)
    return left, top, right, bottom


class _Printed:
    """The printed lines, by the numbers, dates and text they hold."""

    def __init__(self, lines: Iterable[Line], *, credit_note: bool = False) -> None:
        self._numbers: dict[Decimal, list[Line]] = defaultdict(list)
        self._signs: dict[Decimal, dict[CheckSource, set[bool]]] = defaultdict(
            lambda: defaultdict(set)
        )
        self._dates: dict[date, list[Line]] = defaultdict(list)
        self._orders: set[_Order] = set()  # how the dates that read one way only are written
        self._either: dict[date, set[_Order]] = defaultdict(set)  # the readings of those with two
        self._certain: set[date] = set()
        self._texts: list[tuple[str, str, Line]] = []
        self._words: set[str] = set()
        self._small: set[Decimal] = set()
        self._rates: set[Decimal] = set()  # printed with a percent sign
        amounts: dict[tuple[CheckSource, int], set[Decimal]] = defaultdict(set)
        for line in lines:
            text = _normal(line.text)
            joined = _SPACED_DECIMALS.sub(r"\1", text)
            signed = {
                *_signed_numbers(text, credit_note=credit_note),
                *_signed_numbers(joined, credit_note=credit_note),
            }
            for number, negative in signed:
                self._signs[number][line.source].add(negative)
            for number in {number for number, _ in signed}:
                self._numbers[number].append(line)
                if not _everywhere(number):
                    amounts[line.source, line.page].add(number)
            # The 10 of ``12/10/2023`` is a month, not a number somebody wrote.
            self._small.update(filter(_everywhere, _numbers(_DATE_NUMERIC.sub(" ", text))))
            for match in _NUMBER.finditer(text):
                if match.group().endswith("%"):
                    self._rates.update(_numbers(match.group()))
            self._words.update(_words(text))
            for day in set(_dates(text)):
                self._dates[day].append(line)
            self._read_orders(text)
            if line.source == "ocr":
                text = _normal(_LABEL_END.sub(" ", line.text))
            self._texts.append((text, _compact(text), line))

        self._amounts = {place: len(found) for place, found in amounts.items()}

    def _read_orders(self, text: str) -> None:
        self._certain.update(_sure_dates(text))
        for readings in _numeric_dates(text):
            if len(readings) == 1:
                self._orders.update(readings)
            elif len(set(readings.values())) == 2:
                for order, day in readings.items():
                    self._either[day].add(order)

    def swapped(self, value: Any, currencies: Set[str]) -> bool:
        """Whether the day and the month of a date may have been read the wrong way round. Not
        when the document has no currency and no other date that tells."""
        order: _Order | None = None  # either
        if len(self._orders) == 1:
            (order,) = self._orders
        elif not currencies:
            return False
        elif "USD" not in currencies:
            order = "day_first"
        days = set(_dates(_normal(str(value))[:10]))
        return any(
            day in self._either and day not in self._certain and order not in self._either[day]
            for day in days
        )

    def legible(self, page: int) -> bool:
        """Whether OCR read any figures on ``page`` (or the PDF's own text holds none).

        RapidOCR cannot read Eastern Arabic digits (so OCR finds 0 figures on such a page). Once
        OCR reads visible figures on a page, inflating the PDF text layer with extra hidden numbers
        cannot disarm visual verification.
        """
        return (
            self._amounts.get(("ocr", page), 0) > 0 or self._amounts.get(("pdf_text", page), 0) == 0
        )

    def find(self, kind: str, value: Any) -> tuple[list[Line], bool]:
        """The lines that print ``value``, and whether finding none counts against it."""
        text = _normal(str(value))
        if kind in _NUMBER_TYPES and not isinstance(value, bool):
            wanted = {*_numbers(text)} if isinstance(value, str) else {abs(Decimal(str(value)))}
            wanted = {number for number in wanted if number.is_finite()}
            if not wanted or all(map(_everywhere, wanted)):
                return [], False
            negative = _is_negative(value)
            same = (number for number in wanted if self._has_sign(number, negative=negative))
            return [line for number in same for line in self._numbers[number]], True
        if kind in _DATE_TYPES:
            days = {*_dates(text[:10])}
            return [line for day in days for line in self._dates.get(day, ())], bool(days)
        if kind in _TEXT_TYPES:
            is_code = kind == "iban" or _is_code(text)
            found = self._containing(text)
            if is_code and not any(line.source == "ocr" for line in found):
                found += self._first_letter_lost(text)
            return found, is_code
        return [], False

    def has_number(self, value: Any) -> bool:
        """Whether ``value`` is printed, with or without a minus."""
        return any(abs(number) in self._numbers for number in _numbers(_normal(str(value))))

    def _has_sign(self, number: Decimal, *, negative: bool) -> bool:
        if number not in self._numbers:
            return False
        seen = self._signs[number].values()
        return any(True in signs for signs in seen) if negative else {True} not in seen

    def only_negative(self, value: Any) -> bool:
        """Whether every place that prints ``value`` has a minus."""
        number = _amount(value)
        return number in self._numbers and not self._has_sign(number, negative=False)

    def also_negative(self, value: Any) -> bool:
        """Whether a place that prints ``value`` has a minus. A rate has none of its own."""
        number = _amount(value)
        return number not in self._rates and self._has_sign(number, negative=True)

    def either_sign(self, value: Any) -> bool:
        """Whether a positive ``value`` is printed both with and without a minus."""
        return value > 0 and self.also_negative(value) and not self.only_negative(value)

    def mentions(self, kind: str, value: Any) -> bool:
        """Whether a value ``find`` did not place may still be printed: a small number, or a text
        whose words are on several lines. True for the types that have no check."""
        text = _normal(str(value))
        if kind in _NUMBER_TYPES and not isinstance(value, bool):
            small = set(_numbers(text))
            return not small or not small.isdisjoint(self._small)
        return kind not in _TEXT_TYPES or self._words.issuperset(_words(text))

    def _containing(self, text: str) -> list[Line]:
        compact = _compact(text)
        if len(compact) < 2:
            return []
        # The same characters, however spaced or punctuated, and not part of a longer word.
        whole = re.compile(
            r"(?<![0-9a-z])" + r"[\W_]*".join(map(re.escape, compact)) + r"(?![0-9a-z])"
        )
        return [
            line
            for printed, packed, line in self._texts
            if compact in packed and whole.search(printed)
        ]

    def _first_letter_lost(self, code: str) -> list[Line]:
        """The OCR lines that print a long ``code`` without the first of its leading letters."""
        compact = _compact(code)
        if not compact[:2].isalpha() or sum(map(str.isdigit, compact)) < LONG_CODE_DIGITS:
            return []
        return [line for line in self._containing(compact[1:]) if line.source == "ocr"]


def _doubts(
    schema: list[SchemaField],
    values: dict[str, Any],
    lines: list[Line],
    printed: _Printed,
    checks: dict[str, ValueCheck],
    legible: Set[int] = frozenset(),
) -> dict[str, ValueCheck]:
    """What the rest of the document says against a value, or against having none."""
    found: dict[str, ValueCheck] = {}
    every = [
        cell for leaf, field, _ in leaves(schema) for cell in cells(field, values.get(leaf), leaf)
    ]
    visible_lines = [line for line in lines if line.source == "ocr" or line.page not in legible]
    currencies = {str(value).strip().upper() for _, kind, value in every if kind == "currency"}
    for key, kind, value in every:
        if kind == "currency" and currency.contradicted(
            str(value), (line.text for line in visible_lines)
        ):
            found[key] = ValueCheck(status="mismatch")
        elif (
            kind in _DATE_TYPES
            and key in checks
            and checks[key].status == "confirmed"
            and printed.swapped(value, currencies)
        ):
            found[key] = checks[key].model_copy(
                update={"status": "not_checked", "reason": "day_month"}
            )
    held = {_compact(_normal(str(value))) for _, _, value in every}
    for leaf, field, _ in leaves(schema):
        if scalar_type(field.template_type) == "iban" and is_empty(values.get(leaf)):
            accounts = [line for line in lines if _accounts(line.text) - held]
            if accounts:
                found[leaf] = _located(accounts).model_copy(
                    update={"status": "mismatch", "reason": "missing"}
                )
    return found


def _unsigned(
    schema: list[SchemaField],
    values: dict[str, Any],
    printed: _Printed,
    checks: dict[str, ValueCheck],
) -> dict[str, ValueCheck]:
    """The columns of a credit note whose every number is printed with and without a minus."""
    columns: dict[str, list[tuple[str, Any]]] = defaultdict(list)
    for leaf, field, _ in leaves(schema):
        for key, kind, value in cells(field, values.get(leaf), leaf):
            if _column(key) and kind in _NUMBER_TYPES and key in checks:
                columns[_column(key)].append((key, value))
    return {
        key: checks[key].model_copy(update={"status": "not_checked", "reason": "sign"})
        for found in columns.values()
        if all(printed.either_sign(value) for _, value in found)
        for key, _ in found
    }


def _accounts(text: str) -> set[str]:
    """The valid IBANs and RIBs printed in ``text``, as ``_compact`` writes them."""
    found: set[str] = set()
    for match in _ACCOUNT.finditer(text.upper()):
        groups = match.group().split(" ")
        # ``FR76 … 217 BIC …``: the number may end before the match does.
        starts = ("".join(groups[:end]) for end in range(len(groups), 0, -1))
        found.update(islice((start.casefold() for start in starts if _is_account(start)), 1))
    return found


def _repeated(field: SchemaField, rows: Any, key: str, printed: _Printed) -> Iterator[str]:
    """The keys of the rows that come back more often than they are printed."""
    if not isinstance(rows, list):
        return
    equal: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(rows):
        equal[repr(row)].append(index)
    for places in equal.values():
        if len(places) == 1:
            continue
        found = [
            printed.find(kind, value) for _, kind, value in cells(field, [rows[places[0]]], key)
        ]
        times = [_times_printed(lines) for lines, conclusive in found if lines and conclusive]
        for index in places[min(times, default=len(places)) :]:
            for name, _, _ in cells(field, [rows[index]], key):
                yield name.replace(f"{key}[0]", f"{key}[{index}]", 1)


def _times_printed(lines: list[Line]) -> int:
    """On how many lines, by the source that has most: both can have read the same ones."""
    return max(Counter(line.source for line in lines).values())


def _everywhere(number: Decimal) -> bool:
    """A small whole number is printed all over a page: finding it proves nothing."""
    return number < SMALLEST_WHOLE_NUMBER and number == int(number)


def _normal(text: str) -> str:
    """Lower case without accents, Latin digits and separators, plain spaces."""
    text = unicodedata.normalize("NFKD", text.translate(_CHARACTERS).casefold())
    text = "".join(
        str(unicodedata.digit(char)) if char.isdecimal() else char
        for char in text
        if not unicodedata.combining(char)
    )
    return " ".join(text.translate(_CHARACTERS).split())


def _words(text: str) -> list[str]:
    return [word for word in re.split(r"[\W_]+", text) if len(word) > 1]


def _compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


def _is_code(text: str) -> bool:
    """An identifier rather than a name or an address: at least half of it is digits."""
    compact = _compact(text)
    return len(compact) >= 3 and sum(char.isdigit() for char in compact) * 2 >= len(compact)


def _numbers(text: str) -> Iterator[Decimal]:
    """Every number printed in ``text``, without its sign."""
    return (number for number, _ in _signed_numbers(text))


def _is_negative(value: Any) -> bool:
    if isinstance(value, str):
        return any(negative for _, negative in _signed_numbers(_normal(value)))
    return Decimal(str(value)) < 0


def _amount(value: Any) -> Decimal:
    number = Decimal(str(value))
    return abs(number) if number.is_finite() else number


def _is_account(text: str) -> bool:
    """An IBAN, or a Moroccan RIB (24 digits), with valid check digits.

    Not ``stdnum.iban``'s own check: it refuses the countries outside the SWIFT registry, Morocco
    among them. ISO 13616 gives every IBAN the same form and the same ISO 7064 check digits.
    """
    number = iban.compact(text)
    if re.fullmatch(r"\d{24}", number):
        return int(number) % 97 == 0
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", number):
        return False
    return bool(mod_97_10.is_valid(number[4:] + number[:4]))


def _signed_numbers(text: str, *, credit_note: bool = False) -> Iterator[tuple[Decimal, bool]]:
    """Every number printed in ``text`` and whether it has a minus; both readings of ``1.234``."""
    for match in _NUMBER.finditer(text):
        separator, percent = match.groups()
        negative = _has_minus(text, match) or bool(
            credit_note and _CREDIT_AFTER.match(text, match.end())
        )
        digits = match.group().removesuffix(percent or "")
        whole, mark, decimals = digits, "", ""
        if separator is not None:
            last = max(digits.rfind("."), digits.rfind(","))
            if last > digits.rfind(separator):
                whole, mark, decimals = digits[:last], ".", digits[last + 1 :]
            elif separator in ".," and digits.count(separator) == 1:
                yield Decimal(digits.replace(",", ".")), negative
            whole = whole.replace(separator, "")
        else:
            whole = whole.replace(",", ".")
        number = Decimal(f"{whole}{mark}{decimals}")
        yield number, negative
        if percent:
            # ``Remise -10 %`` is a discount of 10: its sign is how it is written, not its value.
            yield number, not negative
            yield from ((number / 100, sign) for sign in (True, False))


def _has_minus(text: str, match: re.Match[str]) -> bool:
    before, after = text[: match.start()], text[match.end() :]
    if _MINUS_BEFORE.search(before) or _MINUS_AFTER.match(after):
        return True
    if not re.search(r"[.,]\d\d?$", match.group()):
        return False
    return bool(
        _SPACED_MINUS_BEFORE.search(before)
        or (_BRACKET_BEFORE.search(before) and _BRACKET_AFTER.match(after))
    )


def _dates(text: str) -> Iterator[date]:
    """Every date printed in ``text``: day first and month first when both are possible."""
    yield from _sure_dates(text)
    for readings in _numeric_dates(text):
        yield from readings.values()


def _sure_dates(text: str) -> Iterator[date]:
    """The dates of ``text`` that read one way only: ``2026-11-05``, ``5 nov. 2026``, ``25/11/26``."""
    for match in _DATE_NUMERIC.finditer(text):
        first, middle, last = match.groups()
        if len(first) == 4:
            yield from _day(first, middle, last)
    for readings in _numeric_dates(text):
        if len(set(readings.values())) == 1:
            yield from readings.values()
    for match in _DATE_WORDS.finditer(text):
        day, word, year = match.groups()[:3] if match[1] else (match[5], match[4], match[6])
        if month := _MONTHS.get(word):
            yield from _day(year, month, day)


def _numeric_dates(text: str) -> Iterator[dict[_Order, date]]:
    """The readings of each ``05/11/2026``: one when a figure is above 12, else two."""
    for match in _DATE_NUMERIC.finditer(text):
        first, middle, last = match.groups()
        if len(first) <= 2 and len(last) in (2, 4):
            year = last if len(last) == 4 else f"20{last}"
            orders: dict[_Order, Iterator[date]] = {
                "day_first": _day(year, middle, first),
                "month_first": _day(year, first, middle),
            }
            yield {order: day for order, days in orders.items() for day in days}


def _day(year: str, month: str | int, day: str) -> Iterator[date]:
    try:
        yield date(int(year), int(month), int(day))
    except ValueError:
        return
