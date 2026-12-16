"""What the documents of a case say: the values its list row shows, and the text a search finds."""

import re
import unicodedata
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, cast

from pydantic import BaseModel

HEADLINE_VALUES = 3
HEADLINE_VALUE_CHARS = 120
SEARCH_TEXT_CHARS = 200_000
_AMOUNT = re.compile(r"-?\d+[.,]\d{1,2}")


class HeadlineValue(BaseModel):
    document: str
    field: str
    value: str | int | float  # a number stays one: each reader sees it in their own format


class CaseContents(BaseModel):
    extracted: dict[str, Any]  # each document's fields, in the order of its template
    headline: list[HeadlineValue]
    search_text: str


def read_case_contents(extracted: dict[str, Any]) -> CaseContents:
    """``extracted``: each document's fields, in the order of its template."""
    headline = [
        HeadlineValue(document=document, field=field, value=_shown(value))
        for document, fields in extracted.items()
        if isinstance(fields, dict)
        for field, value in cast(dict[str, Any], fields).items()
        if _is_filled(value)
    ]
    return CaseContents(
        extracted=extracted,
        headline=headline[:HEADLINE_VALUES],
        search_text=_search_text(extracted),
    )


def correct_case_contents(
    headline: list[HeadlineValue], before: dict[str, Any] | None, extracted: dict[str, Any]
) -> CaseContents:
    """The same fields, in the same order, with the values a person corrected."""
    extracted = _in_order_of(before, extracted)
    kept: list[HeadlineValue] = []
    for item in headline:
        fields = extracted.get(item.document)
        value = cast(dict[str, Any], fields).get(item.field) if isinstance(fields, dict) else None
        if _is_filled(value):
            kept.append(item.model_copy(update={"value": _shown(value)}))
    return CaseContents(extracted=extracted, headline=kept, search_text=_search_text(extracted))


def search_terms(query: str) -> set[str]:
    """The ways ``query`` may be stored: as typed, without its spaces (an IBAN, a number), and as
    the plain number of an amount (``1 234,50`` is stored ``1234.5``)."""
    text = _folded(query)
    compact = "".join(text.split())
    terms = {text, compact}
    if _AMOUNT.fullmatch(compact):
        terms.add(f"{Decimal(compact.replace(',', '.')).normalize():f}")
    return terms


def _in_order_of(before: Any, value: Any) -> Any:
    """``value`` with its fields where ``before`` had them: a review's JSONB loses their order."""
    if isinstance(value, dict):
        fields = cast(dict[str, Any], value)
        known = cast(dict[str, Any], before) if isinstance(before, dict) else {}
        names = [
            *(name for name in known if name in fields),
            *(n for n in fields if n not in known),
        ]
        return {name: _in_order_of(known.get(name), fields[name]) for name in names}
    if isinstance(value, list):
        items = cast(list[Any], value)
        others = cast(list[Any], before) if isinstance(before, list) else []
        return [
            _in_order_of(others[i] if i < len(others) else None, item)
            for i, item in enumerate(items)
        ]
    return value


def _is_filled(value: Any) -> bool:
    return isinstance(value, (str, int, float)) and not isinstance(value, bool) and value != ""


def _shown(value: Any) -> str | float:
    return " ".join(value.split())[:HEADLINE_VALUE_CHARS] if isinstance(value, str) else value


def _folded(text: str) -> str:
    """Without accents or case: ``Société`` is found by ``societe``."""
    decomposed = unicodedata.normalize("NFKD", text)
    return " ".join(
        "".join(char for char in decomposed if not unicodedata.combining(char)).casefold().split()
    )


def _search_text(extracted: dict[str, Any]) -> str:
    """One value a line, followed by itself without spaces when it has some."""
    lines: dict[str, None] = {}
    for value in _leaves(extracted):
        text = _folded(value)
        lines[text] = None
        lines["".join(text.split())] = None
    return "\n".join(lines)[:SEARCH_TEXT_CHARS]


def _leaves(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for item in cast(dict[str, Any], value).values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in cast(list[Any], value):
            yield from _leaves(item)
    elif _is_filled(value):
        yield str(value)
