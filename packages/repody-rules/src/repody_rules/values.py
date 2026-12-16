"""Extracted values as rules read them, and the normalisers that make two spellings equal.

A value is read by its field's declared type: a JSON number for ``number``, ISO 8601 text for
dates, ``true``/``false`` for ``boolean``. Numbers are ``Decimal`` (a float through its
shortest text, so ``0.1`` is ``0.1``). Text in a number or date field counts as missing, unless
the definition has a locale: then it is parsed (``1.250,00`` in ``de-DE``), and text that does
not parse is an error, never a pass.
"""

import re
import unicodedata
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo

from babel import Locale, UnknownLocaleError
from babel.numbers import get_group_symbol, parse_decimal
from pydantic import JsonValue
from stdnum import bic, ean, iban, isin, lei
from stdnum.eu import vat
from stdnum.iso7064 import mod_97_10
from stdnum.util import get_cc_module

from repody_rules.model import DateUnit, Normaliser
from repody_rules.schema import NUMBER_TYPES, TEMPORAL_TYPES

# Exact decimal arithmetic; an invalid operation, a division by zero or an overflow raises.
DECIMAL = Context(prec=28, traps=[InvalidOperation, DivisionByZero, Overflow])
Temporal = date | datetime | time
APOSTROPHE = chr(0x2019)  # a Swiss thousands separator, as typeset
MISSING_VALUE = "rules.missing_value"
OVERFLOW = "rules.overflow"


# A rule outcome, not a fault: no Error suffix.
class Missing(Exception):  # noqa: N818
    """Nothing to check: the rule is skipped (``key`` says why)."""

    def __init__(self, key: str, **params: JsonValue) -> None:
        super().__init__(key)
        self.key, self.params = key, params


class Invalid(Missing):
    """The value cannot be checked (unparseable, mistyped): the rule is an error."""


def is_empty(value: object) -> bool:
    return value is None or value in ("", [], {})


def number(value: object) -> Decimal | None:
    """A JSON number (or Decimal) as a Decimal; None for a boolean, NaN, an infinity or anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    result = value if isinstance(value, Decimal) else Decimal(str(value))
    return result if result.is_finite() else None


def decimal(text: str) -> Decimal:
    """Text typed in a rule (``0.20``, ``1e3``) as a finite Decimal, or ValueError."""
    try:
        result = Decimal(text.strip())
    except InvalidOperation:
        raise ValueError(f"{text!r} is not a number") from None
    if not result.is_finite() or abs(result.adjusted()) > DECIMAL.Emax:
        raise ValueError(f"{text!r} is not a number")
    return result


def temporal_literal(text: str) -> date | datetime:
    """ISO 8601 date or date-time literal. Raises ValueError."""
    cleaned = text.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return datetime.fromisoformat(cleaned)


_ISO: dict[str, Callable[[str], Temporal]] = {
    "date": date.fromisoformat,
    "date-time": datetime.fromisoformat,
    "time": time.fromisoformat,
}


def literal(text: str, template_type: str | None) -> Any:
    """What the user typed, read as ``template_type``. Raises ValueError."""
    text = text.strip()
    if template_type in NUMBER_TYPES:
        return decimal(text)
    if template_type == "boolean":
        if text.lower() not in ("true", "false"):
            raise ValueError(f"{text!r} is not true or false")
        return text.lower() == "true"
    if template_type in _ISO:
        return _ISO[template_type](text)
    return text


def _as_type(value: object, template_type: str) -> Any:
    """An extracted JSON value as its type, or None when it does not have it."""
    if template_type in NUMBER_TYPES:
        return number(value)
    if template_type == "boolean":
        return value if isinstance(value, bool) else None
    if template_type not in TEMPORAL_TYPES:
        return value
    if not isinstance(value, str):
        return None
    try:
        return _ISO[template_type](value.strip())
    except ValueError:
        return None


def zone(name: str | None) -> tzinfo:
    """The IANA zone (``Europe/Paris``); UTC when unset. Raises ValueError or KeyError."""
    return UTC if not name or name.upper() == "UTC" else ZoneInfo(name)


def locale_name(name: str) -> str:
    """``de-DE`` as Babel spells it, ``de_DE``. Raises ValueError for an unknown locale."""
    try:
        return str(Locale.parse(name.replace("-", "_")))
    except (UnknownLocaleError, TypeError) as exc:
        raise ValueError(f"Unknown locale {name!r}.") from exc


_CURRENCY_SYM = r"[€$£¥₹₩₪₫₺₽]|kr\.|Rs\.|zł|Kč|kn|лв\.|lei|Ft"
_LEADING_CURRENCY = re.compile(rf"^(?:{_CURRENCY_SYM}|[A-Z]{{3}}(?=\s|$|[\d+-]))\s*")
_TRAILING_CURRENCY = re.compile(rf"\s*(?:{_CURRENCY_SYM}|(?<=[\s\d])[A-Z]{{3}})$")
_NUMERIC_CORE = re.compile(r"^[\d.,'\s]+$")


def _strip_amount_decorations(text: str) -> str:
    """Normalize signs, accounting parentheses, and edge currency tokens without hiding garbage text."""
    cleaned = text.replace(APOSTROPHE, "'").replace("\u2212", "-").replace("\u2013", "-").strip()
    parens_neg = cleaned.startswith("(") and cleaned.endswith(")")
    if parens_neg:
        cleaned = cleaned[1:-1].strip()
    cleaned = _LEADING_CURRENCY.sub("", _TRAILING_CURRENCY.sub("", cleaned)).strip()
    sign = ""
    if cleaned.startswith(("+", "-")):
        if parens_neg:
            raise ValueError(f"{text!r} is not an amount")
        sign, cleaned = cleaned[0], cleaned[1:].strip()
        cleaned = _LEADING_CURRENCY.sub("", _TRAILING_CURRENCY.sub("", cleaned)).strip()
    elif parens_neg:
        sign = "-"
    if not _NUMERIC_CORE.fullmatch(cleaned) or not re.search(r"\d", cleaned):
        raise ValueError(f"{text!r} is not an amount")
    return f"{sign}{cleaned}"


@dataclass(frozen=True, slots=True)
class Reader:
    """Reads extracted values with the definition's locale and time zone."""

    locale: str | None = None
    tz: tzinfo = UTC

    def read(self, value: object, template_type: str, name: str) -> Any:
        """The value as its type. Raises Missing when it is empty or (no locale) mistyped,
        Invalid when it is text that does not parse."""
        if is_empty(value):
            raise Missing(MISSING_VALUE, field=name)
        if isinstance(value, str) and self.locale and template_type in NUMBER_TYPES | {"date"}:
            try:
                return self.amount(value) if template_type in NUMBER_TYPES else self.date(value)
            except ValueError:
                raise Invalid("rules.unparseable", field=name, value=value) from None
        found = _as_type(value, template_type)
        if found is None:
            raise Missing(MISSING_VALUE, field=name)
        return found

    def amount(self, text: str) -> Decimal:
        """``1.250,00 €`` in ``de-DE`` is 1250.00. Ambiguous grouping is refused (Babel's
        strict mode), so ``1.250,00`` in ``en`` is an error, not 1.25."""
        locale = self.locale or "en"
        cleaned = _strip_amount_decorations(text)
        if cleaned.startswith("+"):
            cleaned = cleaned[1:]
        group = get_group_symbol(locale)
        if group.isspace():  # fr: a narrow no-break space; the document may have any space
            cleaned = re.sub(r"\s", group, cleaned)
        elif group in ("'", APOSTROPHE):  # de_CH / fr_CH / it_CH: apostrophe thousands separator
            cleaned = cleaned.replace("'", group)
        return parse_decimal(cleaned, locale=locale, strict=True)

    def date(self, text: str) -> date:
        """ISO 8601, else the locale's strict numeric order (``03/04/2024`` is 3 April in ``fr``,
        4 March in ``en-US``; day first when no locale is set). Never swaps day/month or guesses
        2-digit years from the wall clock."""
        text = text.strip()
        try:
            return as_date(datetime.fromisoformat(text), self.tz)
        except ValueError:
            pass
        match = re.fullmatch(r"(\d{1,4})[/.-](\d{1,2})[/.-](\d{1,4})", text)
        if match is None:
            raise ValueError(f"{text!r} is not a date")
        p1, p2, p3 = match.groups()
        # Unambiguous 4-digit year first (YYYY/MM/DD or YYYY.MM.DD)
        if len(p1) == 4 and len(p3) <= 2:
            year, month, day = int(p1), int(p2), int(p3)
        elif len(p3) == 4 and len(p1) <= 2:
            loc = (self.locale or "en_GB").replace("-", "_")
            if loc in {"en_US", "en_PH", "en_BZ", "en_FM", "en_PW"} or loc.startswith("en_US_"):
                month, day, year = int(p1), int(p2), int(p3)
            else:
                day, month, year = int(p1), int(p2), int(p3)
        else:
            raise ValueError(f"{text!r} is not a date")
        try:
            return date(year, month, day)
        except ValueError:
            raise ValueError(f"{text!r} is not a date") from None


# --- Dates ---


def aligned(a: Temporal, b: Temporal, tz: tzinfo) -> tuple[Temporal, Temporal]:
    """Two dates or times made comparable: a date-time without an offset is in ``tz``, and a
    date-time compared with a date is its day in ``tz``. Raises TypeError for a date and a
    time."""
    if isinstance(a, datetime) and isinstance(b, datetime):
        return local(a, tz), local(b, tz)
    if isinstance(a, date) and isinstance(b, date):
        return as_date(a, tz), as_date(b, tz)
    if isinstance(a, time) and isinstance(b, time):
        naive = a.tzinfo is None or b.tzinfo is None
        return (a.replace(tzinfo=None), b.replace(tzinfo=None)) if naive else (a, b)
    raise TypeError("a date is compared with a time")


def local(value: datetime, tz: tzinfo) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=tz)


def as_date(value: object, tz: tzinfo) -> date:
    if isinstance(value, datetime):
        return local(value, tz).astimezone(tz).date()
    if isinstance(value, date):
        return value
    raise TypeError("not a date")


def shift(value: object, days: int, months: int, years: int) -> date:
    """``value`` moved by whole years and months (the 31st becomes the month's last day), then
    days. Raises TypeError for a non-date, OverflowError past year 9999."""
    if not isinstance(value, date):
        raise TypeError("not a date")
    if total := years * 12 + months:
        year, month = divmod(value.month - 1 + total, 12)
        year += value.year
        if not 1 <= year <= 9999:
            raise OverflowError("date out of range")
        value = value.replace(
            year=year, month=month + 1, day=min(value.day, monthrange(year, month + 1)[1])
        )
    return value + timedelta(days=days)


def between(start: date, end: date, unit: DateUnit) -> int:
    """Whole units from ``start`` to ``end``; negative when ``end`` is earlier."""
    if end < start:
        return -between(end, start, unit)
    if unit == "days":
        return (end - start).days
    months = (end.year - start.year) * 12 + end.month - start.month - (end.day < start.day)
    return months if unit == "months" else months // 12


# --- Normalisers (text_equals) ---

HONORIFICS = frozenset(
    [
        "mr",
        "mrs",
        "ms",
        "miss",
        "mx",
        "dr",
        "prof",
        "sir",
        "madam",
        "dame",
        "m",
        "mme",
        "mlle",
        "me",
        "herr",
        "frau",
        "dott",
        "sr",
        "sra",
        "srta",
        "sig",
        "sigra",
        "don",
        "dona",
    ]
)


def _name(text: str) -> str:
    """Case, accents, punctuation, a leading honorific and word order ignored:
    ``Dr. José  García`` is ``garcia jose``."""
    plain = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in plain if not unicodedata.combining(c)).casefold()
    tokens = re.sub(r"[\W_]+", " ", plain).split()
    while tokens and tokens[0] in HONORIFICS:
        tokens = tokens[1:]
    return " ".join(sorted(tokens))


def _iban(raw: str) -> str:
    """python-stdnum knows the countries of the SWIFT registry. Morocco is not in it, but its banks
    print IBANs: ``MA``, the ISO 7064 check digits and the 24-digit RIB. Invoices often print the RIB
    alone (no IBAN is only digits): it is the same account as its IBAN."""
    number = iban.compact(raw)
    if number.isdecimal():
        rib = _validate_ma_rib(number)
        return f"MA{mod_97_10.calc_check_digits(f'{rib}MA')}{rib}"
    if not number.startswith("MA"):
        return iban.validate(number)
    mod_97_10.validate(number[4:] + number[:4])
    _validate_ma_rib(number[4:])
    return number


def _validate_ma_rib(raw: str) -> str:
    """Validate a 24-digit Moroccan RIB (Bank Al-Maghrib modulo-97 check key)."""
    digits = re.sub(r"[\s\-]+", "", raw.strip())
    if not (len(digits) == 24 and digits.isascii() and digits.isdecimal()):
        raise ValueError("Invalid Moroccan RIB: must be 24 digits.")
    expected_key = 97 - ((int(digits[:22]) * 100) % 97)
    if int(digits[22:]) != expected_key:
        raise ValueError("Invalid Moroccan RIB check key.")
    return digits


_GLOBAL_SCHEMES: dict[str, Any] = {"ean": ean, "isin": isin, "lei": lei}
_CUSTOM_SCHEMES: dict[str, Callable[[str], str]] = {"ma.rib": _validate_ma_rib}


@lru_cache(maxsize=256)
def id_validator(scheme: str) -> Callable[[str], str]:
    """``validate`` of a python-stdnum module named ``cc.name`` (``fr.siren``, ``ma.ice``) or custom scheme."""
    if scheme in _CUSTOM_SCHEMES:
        return _CUSTOM_SCHEMES[scheme]
    if scheme in _GLOBAL_SCHEMES:
        return _GLOBAL_SCHEMES[scheme].validate
    match = re.fullmatch(r"([a-z]{2})\.([a-z_]+)", scheme)
    if not match:
        raise ValueError(f"Unknown identifier scheme {scheme!r}.")
    try:
        module = get_cc_module(match[1], match[2])
    except ImportError:
        module = None
    validate: Callable[[str], str] | None = getattr(module, "validate", None)
    if validate is None:
        raise ValueError(f"Unknown identifier scheme {scheme!r}.")
    return validate


def text(value: str) -> str:
    """Case and runs of spaces ignored (``ACME  SARL`` is ``Acme SARL``)."""
    return " ".join(value.split()).casefold()


def normalise(value: object, normaliser: Normaliser, scheme: str, reader: Reader) -> object:
    """``value`` in the normaliser's canonical form. Raises ValueError when it is not one
    (an IBAN with a wrong checksum, text that is not an amount)."""
    if normaliser == "amount" and (found := number(value)) is not None:
        return found
    if normaliser == "date" and isinstance(value, date):
        return as_date(value, reader.tz)
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise ValueError(f"{value!r} is not text")
    raw = str(value)
    match normaliser:
        case "text":
            return text(raw)
        case "name":
            return _name(raw)
        case "amount":
            return reader.amount(raw)
        case "date":
            return reader.date(raw)
        case "iban":
            return _iban(raw)
        case "bic":
            return bic.validate(raw)
        case "vat":
            return vat.validate(raw)
        case "id":
            return id_validator(scheme)(raw)
