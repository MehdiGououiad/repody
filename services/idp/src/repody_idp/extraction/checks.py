"""Check each extracted value against the text printed on the document.

Pure comparison, no I/O. Only values a reader can look up are checked: amounts, dates, IBANs and
codes such as an invoice number. A value that fits nothing printed is a ``mismatch``. Names are
located when found, and left out when not: their spelling varies too much to call one wrong. Other
types, and whole numbers under 100 (printed all over a page), have no check.

A number is compared whole. ``418,90`` is not found in ``1 418,90``: dropping the leading thousands
is the misreading this check exists for.

OCR slips that leave every digit right do not count against a value: a space after the decimal mark
(``1 418, 90``), a label run into a code (``SIRET42074353689602``), a lost first letter.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import date
from decimal import Decimal
from typing import Any

from repody_common.contracts import CheckStatus, ValueCheck
from repody_common.document_templates import SchemaField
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
    schema: list[SchemaField], values: dict[str, Any], lines: Iterable[Line], *, complete: bool
) -> dict[str, ValueCheck]:
    """One check per value that can be looked up, by its key (``total``, ``lines[0].total``).

    ``complete``: every page sent to the model was read. Otherwise, or when fewer than half of the
    values are found (a script the OCR cannot read, a font that decodes to the wrong characters),
    the printed text proves nothing against a value: it is ``not_checked``.
    """
    printed = _Printed(lines)
    checks: dict[str, ValueCheck] = {}
    missed: list[str] = []
    found_count = 0
    for leaf, field, _ in leaves(schema):
        for key, kind, value in cells(field, values.get(leaf), leaf):
            found, conclusive = printed.find(kind, value)
            if found:
                checks[key] = _located(found)
                found_count += conclusive
            elif conclusive:
                missed.append(key)
    readable = complete and found_count >= len(missed)
    status: CheckStatus = "mismatch" if readable else "not_checked"
    return checks | {key: ValueCheck(status=status) for key in missed}


def _located(found: list[Line]) -> ValueCheck:
    """Where the value is printed. Printed twice, its page or box would be a guess."""
    pages = {line.page for line in found}
    sources = {line.source for line in found}
    return ValueCheck(
        status="confirmed",
        source="pdf_text" if "pdf_text" in sources else "ocr",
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

    def __init__(self, lines: Iterable[Line]) -> None:
        self._numbers: dict[Decimal, list[Line]] = defaultdict(list)
        self._dates: dict[date, list[Line]] = defaultdict(list)
        self._texts: list[tuple[str, str, Line]] = []
        for line in lines:
            text = _normal(line.text)
            for number in {*_numbers(text), *_numbers(_SPACED_DECIMALS.sub(r"\1", text))}:
                self._numbers[number].append(line)
            for day in set(_dates(text)):
                self._dates[day].append(line)
            if line.source == "ocr":
                text = _normal(_LABEL_END.sub(" ", line.text))
            self._texts.append((text, _compact(text), line))

    def find(self, kind: str, value: Any) -> tuple[list[Line], bool]:
        """The lines that print ``value``, and whether finding none counts against it."""
        text = _normal(str(value))
        if kind in _NUMBER_TYPES and not isinstance(value, bool):
            wanted = {*_numbers(text)} if isinstance(value, str) else {abs(Decimal(str(value)))}
            wanted = {number for number in wanted if number.is_finite()}
            if not wanted or all(n < SMALLEST_WHOLE_NUMBER and n == int(n) for n in wanted):
                return [], False
            return [line for number in wanted for line in self._numbers.get(number, ())], True
        if kind in _DATE_TYPES:
            days = {*_dates(text[:10])}
            return [line for day in days for line in self._dates.get(day, ())], bool(days)
        if kind in _TEXT_TYPES:
            is_code = kind == "iban" or _is_code(text)
            found = self._containing(text)
            if not found and is_code:
                found = self._first_letter_lost(text)
            return found, is_code
        return [], False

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


def _normal(text: str) -> str:
    """Lower case without accents, Latin digits and separators, plain spaces."""
    text = unicodedata.normalize("NFKD", text.translate(_CHARACTERS).casefold())
    text = "".join(
        str(unicodedata.digit(char)) if char.isdecimal() else char
        for char in text
        if not unicodedata.combining(char)
    )
    return " ".join(text.translate(_CHARACTERS).split())


def _compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


def _is_code(text: str) -> bool:
    """An identifier rather than a name or an address: at least half of it is digits."""
    compact = _compact(text)
    return len(compact) >= 3 and sum(char.isdigit() for char in compact) * 2 >= len(compact)


def _numbers(text: str) -> Iterator[Decimal]:
    """Every number printed in ``text``; both readings of one like ``1.234``."""
    for match in _NUMBER.finditer(text):
        separator, percent = match.groups()
        digits = match.group().removesuffix(percent or "")
        whole, mark, decimals = digits, "", ""
        if separator is not None:
            last = max(digits.rfind("."), digits.rfind(","))
            if last > digits.rfind(separator):
                whole, mark, decimals = digits[:last], ".", digits[last + 1 :]
            elif separator in ".," and digits.count(separator) == 1:
                yield Decimal(digits.replace(",", "."))
            whole = whole.replace(separator, "")
        else:
            whole = whole.replace(",", ".")
        number = Decimal(f"{whole}{mark}{decimals}")
        yield number
        if percent:
            yield number / 100


def _dates(text: str) -> Iterator[date]:
    """Every date printed in ``text``: day first and month first when both are possible."""
    for match in _DATE_NUMERIC.finditer(text):
        first, middle, last = match.groups()
        if len(first) == 4:
            yield from _day(first, middle, last)
        elif len(first) <= 2 and len(last) in (2, 4):
            year = last if len(last) == 4 else f"20{last}"
            yield from _day(year, middle, first)
            yield from _day(year, first, middle)
    for match in _DATE_WORDS.finditer(text):
        day, word, year = match.groups()[:3] if match[1] else (match[5], match[4], match[6])
        if month := _MONTHS.get(word):
            yield from _day(year, month, day)


def _day(year: str, month: str | int, day: str) -> Iterator[date]:
    try:
        yield date(int(year), int(month), int(day))
    except ValueError:
        return
