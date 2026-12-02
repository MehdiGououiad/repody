"""Normalize timestamps used in PDF metadata comparisons."""

from datetime import UTC, datetime

from pikepdf.models.metadata import decode_pdf_date


def parse_iso_datetime(text: str) -> datetime | None:
    """Normalize ISO-8601 metadata, using UTC when the offset is absent."""
    date_string = text.strip()
    if date_string.endswith("z"):
        date_string = date_string[:-1] + "Z"
    try:
        parsed = datetime.fromisoformat(date_string)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def parse_pdf_datetime(text: str) -> datetime | None:
    """Parse PDF Info dates, including producers that write an ISO timestamp."""
    date_string = text.strip()
    if date_string.endswith("z"):
        date_string = date_string[:-1] + "Z"
    try:
        parsed = decode_pdf_date(date_string)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return parse_iso_datetime(date_string)
