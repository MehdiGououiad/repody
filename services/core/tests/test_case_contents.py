from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.ids import new_id
from repody_core.domain.case_contents import (
    correct_case_contents,
    read_case_contents,
    search_terms,
)
from repody_core.domain.errors import NotFoundError
from repody_core.infra.models import Case
from repody_core.infra.repository import SqlCoreStore
from repody_core.schemas.cases import ArtifactCreate, CreateCaseRequest

EXTRACTED = {
    "invoice_1": {
        "supplier": "Société  Générale",
        "note": None,
        "total": 1234.5,
        "iban": "FR76 3000 4000 0312 3456 7890 143",
        "lines": [{"label": "Café en grains", "amount": 12}],
        "date": "2026-11-03",
    }
}


def _finds(query: str) -> bool:
    text = read_case_contents(EXTRACTED).search_text
    return any(term in text for term in search_terms(query))


def test_the_headline_is_the_first_filled_values_of_the_template() -> None:
    headline = read_case_contents(EXTRACTED).headline
    assert [(item.field, item.value) for item in headline] == [
        ("supplier", "Société Générale"),
        ("total", "1234.5"),
        ("iban", "FR76 3000 4000 0312 3456 7890 143"),
    ]


def test_a_search_finds_values_however_they_are_typed() -> None:
    for query in (
        "societe generale",
        "SOCIÉTÉ",
        "1234.50",
        "1 234,50",
        "FR7630004000",
        "fr76 3000 4000",
        "café",
        "2026-11",
    ):
        assert _finds(query), query
    assert not _finds("bnp")


def test_a_correction_changes_the_value_and_keeps_the_fields() -> None:
    headline = read_case_contents(EXTRACTED).headline
    changed = {**EXTRACTED["invoice_1"], "supplier": "BNP", "total": None, "added": 1}
    corrected = {"invoice_1": dict(sorted(changed.items()))}  # as JSONB gives it back
    contents = correct_case_contents(headline, EXTRACTED, corrected)
    assert [(item.field, item.value) for item in contents.headline] == [
        ("supplier", "BNP"),
        ("iban", "FR76 3000 4000 0312 3456 7890 143"),
    ]
    assert [*contents.extracted["invoice_1"]] == [*EXTRACTED["invoice_1"], "added"]
    assert "bnp" in contents.search_text
    assert "societe" not in contents.search_text


def test_two_readings_of_a_document_have_one_key_and_other_documents_another() -> None:
    def keys(name: str, **changes: Any) -> list[str]:
        return read_case_contents({name: {**EXTRACTED["invoice_1"], **changes}}).document_keys

    key = keys("invoice_1")
    assert len(key) == 1
    # A table can be read with one line less; a name with other spaces or accents.
    assert (
        keys("invoice_2", lines=[], supplier="SOCIETE GENERALE", iban="FR763000400003123456") != key
    )
    assert keys("invoice_2", lines=[], supplier="SOCIETE GENERALE") == key
    assert keys("invoice_1", date="2026-12-03") != key
    assert keys("receipt_1") != key
    assert keys("invoice_1", date=None) == []  # three values say too little


async def test_a_case_shows_the_others_with_the_same_document(
    core_store: SqlCoreStore, db_session: AsyncSession
) -> None:
    async def case(sha: str, key: str, account: str = "client-a") -> str:
        file = ArtifactCreate(
            storage_key=f"cases/{sha}.pdf",
            sha256=sha * 64,
            mime_type="application/pdf",
            byte_size=1,
        )
        made = await core_store.create_case(
            case_id=new_id("case"),
            actor_sub="maker",
            request=CreateCaseRequest(account_id=account, artifacts=[file]),
        )
        await db_session.execute(
            update(Case).where(Case.id == made.id).values(document_keys=[key] if key else [])
        )
        await db_session.commit()
        return made.id

    first = await case("a", "one")
    same_file = await case("a", "")
    same_values = await case("b", "one")
    await case("c", "")
    elsewhere = await case("a", "one", account="client-b")

    async def similar(case_id: str, account: str | None = "client-a") -> list[tuple[str, bool]]:
        found = await core_store.similar_cases(case_id, account=account, limit=5)
        return [(item.id, item.same_file) for item in found]

    assert await similar(first) == [(same_values, False), (same_file, True)]
    assert await similar(first, None) == [(same_values, False), (same_file, True)]
    assert await similar(elsewhere, "client-b") == []
    with pytest.raises(NotFoundError):
        await similar(elsewhere)
