"""Count the pages of an uploaded document, to hold only the credits it can use."""

import io

import structlog
from pypdf import PdfReader

log = structlog.get_logger(__name__)
# Bound the work a damaged or hostile PDF can ask for; pypdf's defaults allow two million entries.
_MAX_XREF_ENTRIES = 200_000


def count_pages(data: bytes, mime_type: str) -> int | None:
    """The number of pages, or None when the PDF does not say (damaged, locked)."""
    if mime_type != "application/pdf":
        return 1
    try:
        reader = PdfReader(
            io.BytesIO(data),
            xref_stream_maximum_entries=_MAX_XREF_ENTRIES,
            xref_rebuild_maximum_entries=_MAX_XREF_ENTRIES,
        )
        return reader.get_num_pages() or None
    except Exception as exc:  # noqa: BLE001 - IDP reads the file itself and reports what is wrong
        log.info("page_count_unknown", reason=type(exc).__name__)
        return None
