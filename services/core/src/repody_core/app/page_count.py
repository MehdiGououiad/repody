"""Count the pages of an uploaded document, to hold only the credits it can use, and cut it."""

import io

import structlog
from pypdf import PdfReader, PdfWriter
from pypdf.errors import FileNotDecryptedError

from repody_core.domain.errors import CoreError

log = structlog.get_logger(__name__)
# Bound the work a damaged or hostile PDF can ask for; pypdf's defaults allow two million entries.
_MAX_XREF_ENTRIES = 200_000


def count_pages(data: bytes, mime_type: str, name: str = "source") -> int | None:
    """The number of pages, or None for a damaged PDF. A PDF locked by a password is refused."""
    if mime_type != "application/pdf":
        return 1
    try:
        return _reader(data).get_num_pages() or None
    except FileNotDecryptedError as exc:
        raise CoreError(
            422, "The PDF requires a password to open.", code="file_locked", params={"name": name}
        ) from exc
    except Exception as exc:  # noqa: BLE001 - IDP reads the file itself and reports what is wrong
        log.info("page_count_unknown", reason=type(exc).__name__)
        return None


def cut_pdf_parts(data: bytes, starts: list[int]) -> list[tuple[int, int, bytes]]:
    """Return ``(first_page, last_page, pdf_bytes)`` for each 1-based start in ``starts``."""
    reader = _reader(data)
    stops = [*(start - 1 for start in starts[1:]), reader.get_num_pages()]
    parts: list[tuple[int, int, bytes]] = []
    for start, stop in zip(starts, stops, strict=True):
        with PdfWriter() as writer, io.BytesIO() as out:
            writer.append(reader, pages=(start - 1, stop), import_outline=False)
            writer.write(out)
            parts.append((start, stop, out.getvalue()))
    return parts


def cut_pdf(data: bytes, starts: list[int]) -> list[bytes]:
    """One PDF for the pages from each of ``starts`` (from 1) to the next one."""
    return [part for _, _, part in cut_pdf_parts(data, starts)]


def _reader(data: bytes) -> PdfReader:
    return PdfReader(
        io.BytesIO(data),
        xref_stream_maximum_entries=_MAX_XREF_ENTRIES,
        xref_rebuild_maximum_entries=_MAX_XREF_ENTRIES,
    )
