"""Check each extracted value against the text printed on the document.

Pure comparison, no I/O. Only values a reader can look up are checked: amounts, dates, IBANs and
codes such as an invoice number. A value that fits nothing printed is a ``mismatch``.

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

OCR slips that leave every digit right do not count against a value: a space after the decimal mark
(``1 418, 90``), a label run into a code (``SIRET42074353689602``), a lost first letter.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Set
from datetime import date
from decimal import Decimal
from typing import Any

from repody_common.contracts import CheckSource, CheckStatus, ValueCheck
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
    schema: list[SchemaField],
    values: dict[str, Any],
    lines: Iterable[Line],
    *,
    complete: bool,
    ocr_pages: Set[int] = frozenset(),
) -> dict[str, ValueCheck]:
    """One check per value that can be looked up, by its key (``total``, ``lines[0].total``).

    ``complete``: every page sent to the model was read. Otherwise, or when fewer than half of the
    values are found (a script the OCR cannot read, a font that decodes to the wrong characters),
    the printed text proves nothing against a value: it is ``not_checked``.

    ``ocr_pages`` (from 1): the pages OCR has read, whether or not it found text there.
    """
    printed = _Printed(lines)
    checks: dict[str, ValueCheck] = {}
    missed: list[str] = []
    unseen: list[str] = []  # found, but not shown on the page, or not that often
    legible = {page for page in ocr_pages if printed.legible(page)}
    found_count = 0
    for leaf, field, _ in leaves(schema):
        if complete and field.children:
            unseen += _repeated(field, values.get(leaf), leaf, printed)
        for key, kind, value in cells(field, values.get(leaf), leaf):
            found, conclusive = printed.find(kind, value)
            if found:
                checks[key] = _located(found)
                found_count += conclusive
                unseen += [key] if conclusive and _hidden(found, legible) else []
            elif conclusive:
                missed.append(key)
            elif not printed.mentions(kind, value):
                checks[key] = ValueCheck(status="not_checked")
    readable = complete and found_count >= len(missed)
    status: CheckStatus = "mismatch" if readable else "not_checked"
    checks |= {key: ValueCheck(status=status) for key in missed}
    return checks | {key: ValueCheck(status="mismatch") for key in unseen if key in checks}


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

    def __init__(self, lines: Iterable[Line]) -> None:
        self._numbers: dict[Decimal, list[Line]] = defaultdict(list)
        self._dates: dict[date, list[Line]] = defaultdict(list)
        self._texts: list[tuple[str, str, Line]] = []
        self._words: set[str] = set()
        self._small: set[Decimal] = set()
        amounts: dict[tuple[CheckSource, int], set[Decimal]] = defaultdict(set)
        for line in lines:
            text = _normal(line.text)
            for number in {*_numbers(text), *_numbers(_SPACED_DECIMALS.sub(r"\1", text))}:
                self._numbers[number].append(line)
                if not _everywhere(number):
                    amounts[line.source, line.page].add(number)
            # The 10 of ``12/10/2023`` is a month, not a number somebody wrote.
            self._small.update(filter(_everywhere, _numbers(_DATE_NUMERIC.sub(" ", text))))
            self._words.update(_words(text))
            for day in set(_dates(text)):
                self._dates[day].append(line)
            if line.source == "ocr":
                text = _normal(_LABEL_END.sub(" ", line.text))
            self._texts.append((text, _compact(text), line))

        self._amounts = {place: len(found) for place, found in amounts.items()}

    def legible(self, page: int) -> bool:
        """Whether OCR can read this page's figures: it finds half as many as the PDF's own text.

        It cannot read Eastern Arabic digits. How many it finds, not which: they may all differ.
        """
        return 2 * self._amounts.get(("ocr", page), 0) >= self._amounts.get(("pdf_text", page), 0)

    def find(self, kind: str, value: Any) -> tuple[list[Line], bool]:
        """The lines that print ``value``, and whether finding none counts against it."""
        text = _normal(str(value))
        if kind in _NUMBER_TYPES and not isinstance(value, bool):
            wanted = {*_numbers(text)} if isinstance(value, str) else {abs(Decimal(str(value)))}
            wanted = {number for number in wanted if number.is_finite()}
            if not wanted or all(map(_everywhere, wanted)):
                return [], False
            return [line for number in wanted for line in self._numbers.get(number, ())], True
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
