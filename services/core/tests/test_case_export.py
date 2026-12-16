"""The Excel workbook of a case list: its sheets, its columns and who may take it."""

from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, create_autospec

from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

from repody_core.api.deps import get_store, optional_user
from repody_core.app.case_export import CaseSelection, write_case_export
from repody_core.app.ports import CoreStore
from repody_core.infra.auth import CoreUser
from repody_core.main import create_app
from repody_core.schemas.cases import CaseValues

CREATED = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)


def _case(number: int, extracted: dict[str, Any] | None) -> CaseValues:
    return CaseValues(
        id=f"case-{number}",
        account_id="client-a",
        external_ref=f"REF-{number}",
        status="approved",
        created_at=CREATED,
        extracted=extracted,
    )


async def test_a_row_for_each_document_and_a_sheet_for_each_list(tmp_path: Path) -> None:
    store = create_autospec(CoreStore, instance=True)
    store.case_values = AsyncMock(
        side_effect=lambda **page: (
            []
            if page["after"]
            else [
                _case(
                    1,
                    {
                        "invoice": {
                            "supplier": {"name": "=SUM(1)", "iban": "FR7630006000011234567890189"},
                            "total": 1234.5,
                            "tags": ["a", "b"],
                            "history": [{"label": "Paper", "amount": 2}, {"label": "Ink"}],
                        },
                        "order": {"total": 10, "number": "0042"},
                    },
                ),
                _case(2, None),
            ]
        )
    )
    path = tmp_path / "cases.xlsx"

    assert await write_case_export(store, CaseSelection("client-a"), path, language="en") == 2

    book = load_workbook(path)
    assert book.sheetnames == ["Cases", "history 2"]  # Excel refuses a sheet named "History"
    created = CREATED.replace(tzinfo=None)
    assert list(book["Cases"].iter_rows(values_only=True)) == [
        (
            "Reference",
            "Case ID",
            "Status",
            "Created",
            "Document",
            "supplier.name",
            "supplier.iban",
            "total",
            "tags",
            "number",
        ),
        (
            "REF-1",
            "case-1",
            "Approved",
            created,
            "invoice",
            "=SUM(1)",
            "FR7630006000011234567890189",
            1234.5,
            "a, b",
            None,
        ),
        ("REF-1", "case-1", "Approved", created, "order", None, None, 10, None, "0042"),
        ("REF-2", "case-2", "Approved", created, None, None, None, None, None, None),
    ]
    assert book["Cases"]["F2"].data_type == "s"  # a text, never a formula
    assert list(book["history 2"].iter_rows(values_only=True)) == [
        ("Reference", "Case ID", "Document", "Line", "label", "amount"),
        ("REF-1", "case-1", "invoice", 1, "Paper", 2),
        ("REF-1", "case-1", "invoice", 2, "Ink", None),
    ]


async def test_the_export_holds_the_callers_own_cases_and_is_audited(core_store: Any) -> None:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        def sign_in(role: str, account: str) -> None:
            user = CoreUser(subject=role, roles=frozenset({role}), client=account)
            app.dependency_overrides[optional_user] = lambda: user

        for account in ("client-a", "client-b"):
            sign_in("operator", account)
            created = await client.post("/v1/cases", json={"external_ref": account})
            assert created.status_code == 201

        sign_in("viewer", "client-a")
        answer = await client.get("/v1/cases/export", params={"status": "open", "language": "fr"})
        assert answer.status_code == 200
        assert "attachment" in answer.headers["content-disposition"]
        sheet = load_workbook(BytesIO(answer.content))["Dossiers"]
        assert [row[0] for row in sheet.iter_rows(values_only=True)] == ["Référence", "client-a"]

        sign_in("admin", "client-a")
        events = (await client.get("/v1/audit-events")).json()
        assert [event["action"] for event in events].count("case.exported") == 1

        sign_in("guest", "client-a")
        assert (await client.get("/v1/cases/export")).status_code == 403
