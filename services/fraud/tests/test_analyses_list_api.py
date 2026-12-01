"""Contract, filtering, pagination, RBAC, and SQL compilation tests for Fraud list API."""

from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql
from tests.conftest import (
    InlineFraudJobs,
    make_clean_pdf,
    make_tampered_incremental_pdf,
    read_submitted_report,
)

from repody_common.contracts import ArtifactRef, FraudFinding
from repody_fraud.api.deps import get_jobs, get_service, get_storage, get_store, optional_user
from repody_fraud.infra.auth import FraudUser
from repody_fraud.infra.repository import SqlFraudStore
from repody_fraud.main import create_app


def _build_app(
    fraud_store: Any,
    fraud_storage: Any,
    user_override: FraudUser | str | None = "default",
) -> Any:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: fraud_store
    app.dependency_overrides[get_storage] = lambda: fraud_storage
    app.dependency_overrides[get_jobs] = lambda: InlineFraudJobs(
        get_service(fraud_store, fraud_storage)
    )
    if user_override != "default":
        app.dependency_overrides[optional_user] = lambda: user_override
    return app


async def test_empty_db_fraud_analyses_list(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    app = _build_app(fraud_store, fraud_storage)
    expected = {
        "items": [],
        "total": 0,
        "counts_by_severity": {
            "clean": 0,
            "low": 0,
            "medium": 0,
            "high": 0,
            "critical": 0,
        },
        "requires_four_eyes_count": 0,
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/v1/analyses")
        assert res.status_code == 200
        assert res.json() == expected

        alias_res = await client.get("/v1/fraud/analyses")
        assert alias_res.status_code == 200
        assert alias_res.json() == expected


async def test_list_analyses_filters_facets_pagination_and_source_filenames(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    app = _build_app(fraud_store, fraud_storage)
    base_time = datetime(2026, 11, 27, 14, 0, tzinfo=UTC)

    # Seed realistic analyses across severities directly + one via HTTP upload.
    sample_art = ArtifactRef(
        artifact_id="art-heat-1",
        module="fraud",
        kind="forensic_heatmap",
        storage_key="fraud/frd-high/heat.png",
        sha256="b" * 64,
        mime_type="image/png",
        byte_size=2048,
    )
    high_finding = FraudFinding(
        detector="pdf_structure",
        tier=1,
        code="SUSPICIOUS_EDITOR",
        severity="high",
        title="Suspicious PDF editor",
        detail="Photoshop detected.",
    )
    low_finding = FraudFinding(
        detector="cross_field",
        tier=2,
        code="MINOR_NOTE",
        severity="low",
        title="Minor discrepancy",
        detail="Minor rounding difference.",
    )

    await fraud_store.save_analysis(
        analysis_id="frd-clean-1",
        case_id="case-100",
        account_id="client-atlas",
        mode="pre_check",
        risk_score=0,
        severity="clean",
        short_circuit_recommended=False,
        requires_four_eyes=False,
        findings=[],
        generated_artifacts=[],
        source_filenames=["statement_jan.pdf"],
        explanation=None,
    )
    await fraud_store.save_analysis(
        analysis_id="frd-low-2",
        case_id="case-101",
        account_id="client-atlas",
        mode="post_verify",
        risk_score=15,
        severity="low",
        short_circuit_recommended=False,
        requires_four_eyes=False,
        findings=[low_finding],
        generated_artifacts=[],
        source_filenames=["receipt_feb.png"],
        explanation=None,
    )
    await fraud_store.save_analysis(
        analysis_id="frd-high-3",
        case_id="case-102",
        account_id="client-atlas",
        mode="standalone",
        risk_score=65,
        severity="high",
        short_circuit_recommended=False,
        requires_four_eyes=True,
        findings=[high_finding, low_finding],
        generated_artifacts=[sample_art],
        source_filenames=["invoice_march.pdf", "annex_march.pdf"],
        explanation=None,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Real upload via POST /v1/analyses captures source_filenames automatically.
        upload_res = await client.post(
            "/v1/analyses",
            files=[
                (
                    "files",
                    ("tampered_april.pdf", make_tampered_incremental_pdf(), "application/pdf"),
                )
            ],
        )
        uploaded = await read_submitted_report(client, upload_res)
        assert uploaded["source_filenames"] == ["tampered_april.pdf"]
        assert uploaded["severity"] == "critical"

        # Assign deterministic timestamps for newest-first check.
        ordered_ids = ["frd-clean-1", "frd-low-2", "frd-high-3", uploaded["id"]]
        for idx, aid in enumerate(ordered_ids):
            ts = base_time + timedelta(minutes=idx)
            fraud_store.analyses[aid] = fraud_store.analyses[aid].model_copy(
                update={"created_at": ts}
            )

        # Full list ordered newest first.
        full = (await client.get("/v1/analyses")).json()
        assert full["total"] == 4
        assert [item["id"] for item in full["items"]] == list(reversed(ordered_ids))
        assert full["counts_by_severity"] == {
            "clean": 1,
            "low": 1,
            "medium": 0,
            "high": 1,
            "critical": 1,
        }
        assert full["requires_four_eyes_count"] == 2

        high_summary = next(item for item in full["items"] if item["id"] == "frd-high-3")
        assert high_summary["source_filenames"] == ["invoice_march.pdf", "annex_march.pdf"]
        assert high_summary["risk_score"] == 65
        assert high_summary["severity"] == "high"
        assert high_summary["findings_count"] == 2
        assert high_summary["short_circuit_recommended"] is False
        assert high_summary["requires_four_eyes"] is True
        assert high_summary["artifact_count"] == 1

        # Severity filter keeps full facet counts while filtering items and total.
        only_high = (await client.get("/v1/analyses", params={"severity": "high"})).json()
        assert only_high["total"] == 1
        assert [item["id"] for item in only_high["items"]] == ["frd-high-3"]
        assert only_high["counts_by_severity"] == full["counts_by_severity"]
        assert only_high["requires_four_eyes_count"] == 2

        # Compatibility alias returns identical result.
        alias_high = (await client.get("/v1/fraud/analyses", params={"severity": "high"})).json()
        assert alias_high == only_high

        # Case-insensitive search across filename, case_id, and analysis id.
        by_file = (await client.get("/v1/analyses", params={"q": "MARCH"})).json()
        assert by_file["total"] == 1
        assert by_file["items"][0]["id"] == "frd-high-3"
        assert by_file["counts_by_severity"]["high"] == 1
        assert by_file["counts_by_severity"]["clean"] == 0

        by_case = (await client.get("/v1/analyses", params={"q": "case-101"})).json()
        assert by_case["total"] == 1
        assert by_case["items"][0]["id"] == "frd-low-2"

        by_id = (await client.get("/v1/analyses", params={"q": "clean-1"})).json()
        assert by_id["total"] == 1
        assert by_id["items"][0]["id"] == "frd-clean-1"

        # Pagination + validation bounds.
        page = (await client.get("/v1/analyses", params={"limit": 2, "offset": 1})).json()
        assert page["total"] == 4
        assert [item["id"] for item in page["items"]] == ["frd-high-3", "frd-low-2"]

        past_end = (await client.get("/v1/analyses", params={"limit": 2, "offset": 10})).json()
        assert past_end["total"] == 4
        assert past_end["items"] == []

        assert (await client.get("/v1/analyses", params={"severity": "unknown"})).status_code == 422
        assert (await client.get("/v1/analyses", params={"limit": 0})).status_code == 422
        assert (await client.get("/v1/analyses", params={"limit": 101})).status_code == 422
        assert (await client.get("/v1/analyses", params={"offset": -1})).status_code == 422


async def test_fraud_list_account_scoping_and_permissions(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    await fraud_store.save_analysis(
        analysis_id="frd-a",
        case_id="case-a",
        account_id="client-bank-a",
        mode="standalone",
        risk_score=0,
        severity="clean",
        short_circuit_recommended=False,
        requires_four_eyes=False,
        findings=[],
        generated_artifacts=[],
        source_filenames=["a.pdf"],
        explanation=None,
    )
    await fraud_store.save_analysis(
        analysis_id="frd-b",
        case_id="case-b",
        account_id="client-bank-b",
        mode="standalone",
        risk_score=90,
        severity="critical",
        short_circuit_recommended=True,
        requires_four_eyes=True,
        findings=[],
        generated_artifacts=[],
        source_filenames=["b.pdf"],
        explanation=None,
    )

    viewer_a = FraudUser(subject="viewer-a", roles=frozenset({"viewer"}), client="client-bank-a")
    viewer_app = _build_app(fraud_store, fraud_storage, user_override=viewer_a)
    async with AsyncClient(
        transport=ASGITransport(app=viewer_app), base_url="http://test"
    ) as client:
        res = await client.get("/v1/analyses")
        assert res.status_code == 200
        body = res.json()
        assert body["total"] == 1
        assert [item["id"] for item in body["items"]] == ["frd-a"]
        assert body["counts_by_severity"]["clean"] == 1
        assert body["counts_by_severity"]["critical"] == 0
        assert body["requires_four_eyes_count"] == 0

    anon_app = _build_app(fraud_store, fraud_storage, user_override=None)
    async with AsyncClient(transport=ASGITransport(app=anon_app), base_url="http://test") as client:
        assert (await client.get("/v1/analyses")).status_code == 401
        assert (await client.get("/v1/fraud/analyses")).status_code == 401

    no_role_app = _build_app(
        fraud_store,
        fraud_storage,
        user_override=FraudUser(subject="guest", roles=frozenset()),
    )
    async with AsyncClient(
        transport=ASGITransport(app=no_role_app), base_url="http://test"
    ) as client:
        assert (await client.get("/v1/analyses")).status_code == 403
        assert (await client.get("/v1/fraud/analyses")).status_code == 403


async def test_sql_fraud_store_list_queries_compile_for_postgresql() -> None:
    """Verify ``SqlFraudStore.list_analyses`` compiles cleanly against PostgreSQL dialect."""
    compiled: list[str] = []
    pg = postgresql.dialect()

    class _FakeFacetResult:
        def all(self) -> list[Any]:
            return [("high", 2, 1)]

    class _FakeEmptyResult:
        def all(self) -> list[Any]:
            return []

    class _FakeSession:
        def __init__(self) -> None:
            self._calls = 0

        async def execute(self, stmt: Any) -> Any:
            compiled.append(str(stmt.compile(dialect=pg)))
            self._calls += 1
            return _FakeFacetResult() if self._calls == 1 else _FakeEmptyResult()

        async def scalars(self, stmt: Any) -> list[Any]:
            compiled.append(str(stmt.compile(dialect=pg)))
            return []

    store = SqlFraudStore(_FakeSession())  # type: ignore[arg-type]
    res = await store.list_analyses(account="client-a", severity="high", q="invoice_100%")
    assert res.total == 2
    assert res.counts_by_severity["high"] == 2
    assert res.requires_four_eyes_count == 1
    assert len(compiled) == 2
    assert any("ILIKE" in sql for sql in compiled)
    assert any("GROUP BY" in sql for sql in compiled)


async def test_clean_pdf_standalone_upload_populates_list_summary(
    fraud_store: Any,
    fraud_storage: Any,
) -> None:
    app = _build_app(fraud_store, fraud_storage)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        up = await client.post(
            "/v1/analyses",
            files=[("files", ("clean_doc.pdf", make_clean_pdf(), "application/pdf"))],
        )
        created = await read_submitted_report(client, up)
        listed = (await client.get("/v1/analyses")).json()
        assert listed["total"] == 1
        item = listed["items"][0]
        assert item["id"] == created["id"]
        assert item["source_filenames"] == ["clean_doc.pdf"]
        assert item["severity"] == created["severity"]
        assert item["risk_score"] == created["risk_score"]
        assert item["findings_count"] == len(created["findings"])
        assert item["artifact_count"] == len(created["generated_artifacts"])
