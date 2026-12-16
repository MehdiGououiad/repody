"""A list of cases as an Excel workbook: a row for each document, a sheet for each of its lists."""

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

from xlsxwriter.format import Format
from xlsxwriter.workbook import Workbook
from xlsxwriter.worksheet import Worksheet

from repody_core.app.ports import CoreStore
from repody_core.schemas.cases import CaseStatus, CaseValues

type ExportLanguage = Literal["en", "fr"]

BATCH = 500
MAX_CELL_CHARS = 32_767  # Excel's own limit
_TITLES: dict[ExportLanguage, dict[str, str]] = {
    "en": {
        "cases": "Cases",
        "reference": "Reference",
        "case": "Case ID",
        "client": "Client",
        "status": "Status",
        "created": "Created",
        "document": "Document",
        "line": "Line",
        "open": "Ready to run",
        "in_progress": "In progress",
        "waiting_maker": "To review",
        "waiting_checker": "To approve",
        "approved": "Approved",
        "rejected": "Rejected",
        "failed": "Failed",
        "completed": "Completed",
    },
    "fr": {
        "cases": "Dossiers",
        "reference": "Référence",
        "case": "ID du dossier",
        "client": "Client",
        "status": "Statut",
        "created": "Créé le",
        "document": "Document",
        "line": "Ligne",
        "open": "Prêt à lancer",
        "in_progress": "En cours",
        "waiting_maker": "À vérifier",
        "waiting_checker": "À approuver",
        "approved": "Approuvé",
        "rejected": "Rejeté",
        "failed": "Échec",
        "completed": "Terminé",
    },
}


@dataclass(frozen=True)
class CaseSelection:
    """The cases of a list, as ``GET /cases`` filters them."""

    account: str | None
    statuses: Sequence[CaseStatus] = ()
    q: str | None = None


@dataclass
class _Columns:
    """Each field's column, in the order the documents name them."""

    fields: dict[str, None] = field(default_factory=dict[str, None])
    lists: dict[str, dict[str, None]] = field(default_factory=dict[str, dict[str, None]])


async def write_case_export(
    store: CoreStore, selection: CaseSelection, path: Path, *, language: ExportLanguage
) -> int:
    """Write the workbook to ``path`` and return its number of cases.

    The cases are read twice, a batch at a time, so that memory does not grow with the list: first
    to know the columns, then to write the rows.
    """
    columns = _Columns()
    async for batch in _batches(store, selection):
        for case in batch:
            _collect(columns, case)
    titles = _TITLES[language]
    # A value that starts with "=" or "http" stays the text it is.
    workbook = Workbook(
        str(path),
        {
            "constant_memory": True,
            "strings_to_formulas": False,
            "strings_to_urls": False,
            "strings_to_numbers": False,
            "remove_timezone": True,
            "nan_inf_to_errors": True,
        },
    )
    writer = _Writer(workbook, titles, columns, show_client=selection.account is None)
    count = 0
    async for batch in _batches(store, selection):
        await asyncio.to_thread(writer.write, batch)
        count += len(batch)
    await asyncio.to_thread(workbook.close)
    return count


async def _batches(
    store: CoreStore, selection: CaseSelection
) -> AsyncIterator[Sequence[CaseValues]]:
    after: tuple[datetime, str] | None = None
    while batch := await store.case_values(
        account=selection.account,
        statuses=selection.statuses,
        q=selection.q,
        after=after,
        limit=BATCH,
    ):
        yield batch
        after = (batch[-1].created_at, batch[-1].id)


def _collect(columns: _Columns, case: CaseValues) -> None:
    for _, values in _documents(case):
        for name, value in _flat(values):
            if rows := _rows(value):
                titles = columns.lists.setdefault(name, {})
                for row in rows:
                    titles.update(dict.fromkeys(title for title, _ in row))
            else:
                columns.fields[name] = None


def _documents(case: CaseValues) -> Iterator[tuple[str, dict[str, Any]]]:
    documents = [
        (name, cast(dict[str, Any], values))
        for name, values in (case.extracted or {}).items()
        if isinstance(values, dict)
    ]
    yield from documents or [("", {})]


def _flat(values: dict[str, Any], prefix: str = "") -> Iterator[tuple[str, Any]]:
    for name, value in values.items():
        if isinstance(value, dict):
            yield from _flat(cast(dict[str, Any], value), f"{prefix}{name}.")
        else:
            yield f"{prefix}{name}", value


def _rows(value: Any) -> list[list[tuple[str, Any]]]:
    """The items of a list of objects; none for a single value or a list of those."""
    if not isinstance(value, list):
        return []
    items = cast(list[Any], value)
    return [list(_flat(cast(dict[str, Any], item))) for item in items if isinstance(item, dict)]


class _Writer:
    def __init__(
        self, workbook: Workbook, titles: dict[str, str], columns: _Columns, *, show_client: bool
    ) -> None:
        self._titles = titles
        self._columns = columns
        self._show_client = show_client
        self._bold = workbook.add_format({"bold": True})
        self._date: Format = workbook.add_format({"num_format": "yyyy-mm-dd hh:mm"})
        client = [titles["client"]] if show_client else []
        about = [titles["reference"], titles["case"], *client]
        self._cases = _Sheet(
            workbook,
            titles["cases"],
            [*about, titles["status"], titles["created"], titles["document"], *columns.fields],
            self._bold,
        )
        self._lists = {
            name: _Sheet(
                workbook, name, [*about, titles["document"], titles["line"], *fields], self._bold
            )
            for name, fields in columns.lists.items()
        }

    def write(self, batch: Sequence[CaseValues]) -> None:
        for case in batch:
            client = [case.account_id] if self._show_client else []
            about = [case.external_ref or "", case.id, *client]
            for document, values in _documents(case):
                flat = dict(_flat(values))
                self._cases.add(
                    [
                        *about,
                        self._titles[case.status],
                        case.created_at,
                        document,
                        *(flat.get(name) for name in self._columns.fields),
                    ],
                    self._date,
                )
                for name, fields in self._columns.lists.items():
                    for line, row in enumerate(_rows(flat.get(name)), 1):
                        cells = dict(row)
                        self._lists[name].add(
                            [*about, document, line, *(cells.get(title) for title in fields)],
                            self._date,
                        )


class _Sheet:
    def __init__(self, workbook: Workbook, name: str, titles: list[str], bold: Format) -> None:
        self._sheet: Worksheet = workbook.add_worksheet(_sheet_name(workbook, name))
        self._sheet.freeze_panes(1, 1)
        self._sheet.set_column(0, len(titles) - 1, 18)
        self._sheet.write_row(0, 0, titles, bold)
        self._next = 1

    def add(self, values: list[Any], date: Format) -> None:
        for column, value in enumerate(values):
            if isinstance(value, datetime):
                self._sheet.write_datetime(self._next, column, value, date)
            elif isinstance(value, (bool, int, float)):
                self._sheet.write(self._next, column, value)
            elif value not in (None, "", []):
                self._sheet.write_string(self._next, column, _text(value)[:MAX_CELL_CHARS])
        self._next += 1


def _text(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(item) for item in cast(list[Any], value))
    return str(value)


def _sheet_name(workbook: Workbook, name: str) -> str:
    """``name`` within Excel's rules: 31 characters, none of ``[]:*?/\\``, used once."""
    clean = "".join("-" if char in "[]:*?/\\" else char for char in name).strip("'")[:28] or "-"
    # Excel keeps "History" for itself.
    used = {"history", *((sheet.get_name() or "").casefold() for sheet in workbook.worksheets())}
    candidate, number = clean, 2
    while candidate.casefold() in used:
        candidate, number = f"{clean} {number}", number + 1
    return candidate
