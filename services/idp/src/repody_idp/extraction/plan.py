"""What a document is, and which requests read it: decided once, before any model call.

One answer can only hold so many rows. Past ``IDP_PAGES_PER_CALL`` pages, or when an answer is cut
off, each table is read in page ranges, and the other fields in one request over every page. A bill
of several pages also gets one short request per page, to notice several invoices in one file.

A plan holds no text of the document: the worker passes it between Hatchet tasks.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import ConfigDict, Field

from repody_common.document_templates import DocumentDef, SchemaField
from repody_common.models import ApiModel
from repody_idp.extraction.nuextract import BILLS

# "page": no field of the document, but which invoice one page belongs to.
CallFields = Literal["all", "tables", "others", "page"]


class Call(ApiModel):
    """One model request: some of the fields, read on the pages ``start`` to ``stop`` (from 0)."""

    model_config = ConfigDict(frozen=True)

    fields: CallFields
    start: int = Field(ge=0)
    stop: int = Field(ge=1)

    @property
    def pages(self) -> range:
        return range(self.start, self.stop)

    @property
    def key(self) -> str:
        return f"{self.fields}-{self.start}-{self.stop}"


class Plan(ApiModel):
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    mime: str
    pages: int
    pages_sent: int
    page_pixels: list[int]  # of each page sent, as the model gets it
    text_pages: list[int]  # (from 0) with visible text of their own
    # (from 0) the degrees, counter-clockwise, that put a page upright; the others are
    turns: dict[int, int]
    calls: list[Call]  # the first round; ``in_rounds`` adds the others

    @property
    def pictures(self) -> list[int]:
        """The pages (from 0) without visible text of their own."""
        return [page for page in range(self.pages_sent) if page not in set(self.text_pages)]


def tables(doc: DocumentDef) -> list[SchemaField]:
    return [field for field in doc.schema_fields if field.template_type == "object-array"]


def asked(doc: DocumentDef, call: Call) -> list[SchemaField]:
    """The fields ``call`` reads."""
    if call.fields == "all":
        return doc.schema_fields
    wanted = call.fields == "tables"
    return [
        field for field in doc.schema_fields if (field.template_type == "object-array") is wanted
    ]


def first_calls(doc: DocumentDef, pages: int, pages_per_call: int) -> list[Call]:
    """One request, or page ranges for the tables of a long document; then the pages of a bill."""
    each: list[Call] = []
    if pages > 1 and doc.schema_fields and doc.expected_kind in BILLS:
        each = [Call(fields="page", start=at, stop=at + 1) for at in range(pages)]
    if not tables(doc) or pages <= pages_per_call:
        return [Call(fields="all", start=0, stop=pages), *each]
    starts = range(0, pages, pages_per_call)
    parts = [Call(fields="tables", start=at, stop=min(at + pages_per_call, pages)) for at in starts]
    return [*parts, *_others(doc, pages), *each]


def halves(doc: DocumentDef, call: Call) -> list[Call]:
    """The calls that read again what ``call`` was cut off on; none when it cannot be split."""
    if call.fields in ("others", "page") or not tables(doc) or len(call.pages) == 1:
        return []
    middle = call.start + len(call.pages) // 2
    parts = [
        Call(fields="tables", start=call.start, stop=middle),
        Call(fields="tables", start=middle, stop=call.stop),
    ]
    return parts if call.fields == "tables" else [*parts, *_others(doc, call.stop)]


def _others(doc: DocumentDef, pages: int) -> list[Call]:
    """The fields outside the tables can be on any page."""
    call = Call(fields="others", start=0, stop=pages)
    return [call] if asked(doc, call) else []


async def in_rounds(
    doc: DocumentDef, plan: Plan, read: Callable[[list[Call]], Awaitable[list[bool]]]
) -> list[Call]:
    """The calls whose answers together are the document's. ``read`` says which were cut off.

    Only what ``read`` returns decides the next round, so a replayed run asks for the same calls.
    """
    calls, done = plan.calls, list[Call]()
    while calls:
        again: list[Call] = []
        for call, cut_off in zip(calls, await read(calls), strict=True):
            parts = halves(doc, call) if cut_off else []
            again += parts
            if not parts:
                done.append(call)
        calls = again
    return done
