"""Legacy backend shim delegating extraction to ``repody_idp.extraction.pipeline``."""

from collections.abc import Sequence
from typing import Any

from repody_idp.extraction import pipeline as _idp_pipeline
from repody_idp.extraction.errors import ModelRequestError as _IdpModelRequestError
from repody_idp.extraction.pipeline import (
    CHARS_PER_TOKEN as CHARS_PER_TOKEN,
)
from repody_idp.extraction.pipeline import (
    IMAGE_MAX_PIXELS as IMAGE_MAX_PIXELS,
)
from repody_idp.extraction.pipeline import (
    IMAGE_MIN_PIXELS as IMAGE_MIN_PIXELS,
)
from repody_idp.extraction.pipeline import (
    MAX_TEXT_CHARS as MAX_TEXT_CHARS,
)
from repody_idp.extraction.pipeline import (
    PAGES_IN_FLIGHT as PAGES_IN_FLIGHT,
)
from repody_idp.extraction.pipeline import (
    SECOND_READ_AREA as SECOND_READ_AREA,
)
from repody_idp.extraction.pipeline import (
    TOKEN_PIXELS as TOKEN_PIXELS,
)
from repody_idp.extraction.pipeline import (
    TRUNCATED as TRUNCATED,
)
from repody_idp.extraction.pipeline import (
    _Answer as _Answer,
)
from repody_idp.extraction.pipeline import (
    _PageBudget as _PageBudget,
)
from repody_idp.extraction.pipeline import (
    _pages_reached as _pages_reached,
)
from repody_idp.extraction.pipeline import (
    _with_pages as _with_pages,
)

from repody.extraction import client, render
from repody.extraction.fields import FieldValue
from repody.schemas.run import ExtractionMeta, SecondRead
from repody.schemas.workflow import DocumentDef
from repody.settings import get_settings


class ModelRequestError(Exception):
    """The model request failed; ``pages_sent`` is how many of its pages reached the server."""

    def __init__(self, pages_sent: int) -> None:
        super().__init__(f"The model request failed ({pages_sent} pages sent).")
        self.pages_sent = pages_sent


def _reads_twice(doc: DocumentDef, mime: str) -> bool:
    mode = get_settings().second_read
    return bool(doc.schema_fields) and (mode == "all" or (mode == "images" and mime != render.PDF))


def request_tokens(doc: DocumentDef, page_pixels: Sequence[int]) -> int:
    return _idp_pipeline.request_tokens(
        doc,  # pyright: ignore[reportArgumentType]
        page_pixels,
        settings=get_settings(),
    )


def _compare(
    doc: DocumentDef, fields: list[FieldValue], answer: _Answer
) -> tuple[SecondRead | None, dict[str, Any]]:
    return _idp_pipeline._compare(
        doc,  # pyright: ignore[reportArgumentType]
        fields,
        answer,
    )


async def extract(
    doc: DocumentDef, data: bytes, mime: str
) -> tuple[list[FieldValue], ExtractionMeta]:
    try:
        fields, meta = await _idp_pipeline.extract(
            doc,  # pyright: ignore[reportArgumentType]
            data,
            mime,
            chat_fn=client.chat,
            settings=get_settings(),
        )
    except _IdpModelRequestError as exc:
        raise ModelRequestError(exc.pages_sent) from exc
    return fields, ExtractionMeta.model_validate(meta.model_dump())
