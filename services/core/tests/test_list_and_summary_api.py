"""Contract, pagination, filtering, RBAC, and SQL compilation tests for Core list/summary APIs."""

from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.entitlements import EntitlementState
from repody_core.api.deps import (
    get_dispatcher,
    get_entitlement_provider,
    get_publisher,
    get_store,
    optional_user,
)
from repody_core.infra.auth import CoreUser
from repody_core.infra.repository import SqlCoreStore
from repody_core.main import create_app


class _UnconfiguredEntitlements:
    def current(self) -> EntitlementState:
        return EntitlementState(status="unconfigured", warning="No license configured.")


def _build_app(
    core_store: Any,
    core_gateway: Any,
    entitlements: Any,
    user_override: CoreUser | str | None = "default",
) -> Any:
    app = create_app()
    app.dependency_overrides[get_store] = lambda: core_store
    app.dependency_overrides[get_publisher] = lambda: core_gateway
    app.dependency_overrides[get_dispatcher] = lambda: core_gateway
    app.dependency_overrides[get_entitlement_provider] = lambda: entitlements
    if user_override != "default":
        app.dependency_overrides[optional_user] = lambda: user_override
    return app


async def test_empty_db_list_and_summary_endpoints(
    core_store: Any,
    core_gateway: Any,
    entitlement_factory: Any,
) -> None:
    app = _build_app(core_store, core_gateway, entitlement_factory(("idp", "fraud")))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        cases_res = await client.get("/v1/cases")
        assert cases_res.status_code == 200
        assert cases_res.json() == {"items": [], "total": 0}

        approvals_res = await client.get("/v1/approvals")
        assert approvals_res.status_code == 200
        assert approvals_res.json() == {"items": [], "total": 0}

        summary_res = await client.get("/v1/platform/summary")
        assert summary_res.status_code == 200
        assert summary_res.json() == {
            "total_cases": 0,
            "pending_maker": 0,
            "waiting_checker": 0,
            "approved": 0,
            "rejected": 0,
            "resolved_cases": 0,
            "audit_events_total": 0,
            "license_status": "active",
        }

        events_res = await client.get("/v1/audit-events", params={"case_id": "case-missing"})
        assert events_res.status_code == 200
        assert events_res.json() == []

    # Unconfigured license status propagates through /v1/platform/summary.
    app_unconfigured = _build_app(core_store, core_gateway, _UnconfiguredEntitlements())
    async with AsyncClient(
        transport=ASGITransport(app=app_unconfigured), base_url="http://test"
    ) as client:
        summary_res = await client.get("/v1/platform/summary")
        assert summary_res.status_code == 200
        assert summary_res.json()["license_status"] == "unconfigured"


async def test_cases_approvals_summary_and_case_audit_timeline(
    core_store: Any,
    db_session: AsyncSession,
    core_gateway: Any,
    entitlement_factory: Any,
) -> None:
    app = _build_app(core_store, core_gateway, entitlement_factory(("idp", "fraud")))
    base_time = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Case 1: open, no approval, with 1 attached artifact.
        c1 = (
            await client.post(
                "/v1/cases",
                headers={"X-Dev-User": "alice-maker"},
                json={
                    "external_ref": "WIRE-ALPHA-001",
                    "input_payload": {"amount": "100.00"},
                    "artifacts": [
                        {
                            "module": "core",
                            "kind": "source_document",
                            "storage_key": "cases/c1/invoice.pdf",
                            "sha256": "a" * 64,
                            "mime_type": "application/pdf",
                            "byte_size": 1024,
                        }
                    ],
                },
            )
        ).json()

        # Case 2: approval left in waiting_maker.
        c2 = (
            await client.post(
                "/v1/cases",
                headers={"X-Dev-User": "alice-maker"},
                json={"external_ref": "LOAN-BETA-002", "input_payload": {"amount": "200.00"}},
            )
        ).json()
        a2 = (
            await client.post(
                "/v1/approvals",
                headers={"X-Dev-User": "alice-maker"},
                json={
                    "case_id": c2["id"],
                    "stage_name": "maker_gate",
                    "payload_snapshot": {"amount": "200.00"},
                },
            )
        ).json()

        # Case 3: approval moved to waiting_checker with an audited override.
        c3 = (
            await client.post(
                "/v1/cases",
                headers={"X-Dev-User": "alice-maker"},
                json={"external_ref": "KYC-GAMMA-003", "input_payload": {"amount": "300.00"}},
            )
        ).json()
        a3 = (
            await client.post(
                "/v1/approvals",
                headers={"X-Dev-User": "alice-maker"},
                json={
                    "case_id": c3["id"],
                    "stage_name": "four_eyes_gate",
                    "payload_snapshot": {"amount": "300.00"},
                },
            )
        ).json()
        await client.post(
            f"/v1/approvals/{a3['id']}/make",
            headers={"X-Dev-User": "alice-maker"},
            json={
                "overrides": [
                    {
                        "field_path": "amount",
                        "after_value": "350.00",
                        "reason": "Corrected against statement.",
                    }
                ],
                "note": "Ready for checker.",
            },
        )

        # Case 4: two approvals — older returned_to_maker, newer approved.
        c4 = (
            await client.post(
                "/v1/cases",
                headers={"X-Dev-User": "alice-maker"},
                json={"external_ref": "WIRE-DELTA-004", "input_payload": {"amount": "400.00"}},
            )
        ).json()
        a4_old = (
            await client.post(
                "/v1/approvals",
                headers={"X-Dev-User": "alice-maker"},
                json={
                    "case_id": c4["id"],
                    "stage_name": "gate_v1",
                    "payload_snapshot": {"amount": "400.00"},
                },
            )
        ).json()
        await client.post(
            f"/v1/approvals/{a4_old['id']}/make",
            headers={"X-Dev-User": "alice-maker"},
            json={"overrides": [], "note": "First pass."},
        )
        await client.post(
            f"/v1/approvals/{a4_old['id']}/check",
            headers={"X-Dev-User": "bob-checker"},
            json={"decision": "returned_to_maker", "note": "Need updated docs."},
        )
        a4_new = (
            await client.post(
                "/v1/approvals",
                headers={"X-Dev-User": "alice-maker"},
                json={
                    "case_id": c4["id"],
                    "stage_name": "gate_v2",
                    "payload_snapshot": {"amount": "400.00"},
                },
            )
        ).json()
        await client.post(
            f"/v1/approvals/{a4_new['id']}/make",
            headers={"X-Dev-User": "alice-maker"},
            json={"overrides": [], "note": "Second pass."},
        )
        await client.post(
            f"/v1/approvals/{a4_new['id']}/check",
            headers={"X-Dev-User": "bob-checker"},
            json={"decision": "approved", "note": "Approved."},
        )

        # Case 5: rejected.
        c5 = (
            await client.post(
                "/v1/cases",
                headers={"X-Dev-User": "alice-maker"},
                json={"external_ref": "CLAIM-EPSILON-005", "input_payload": {"amount": "500.00"}},
            )
        ).json()
        a5 = (
            await client.post(
                "/v1/approvals",
                headers={"X-Dev-User": "alice-maker"},
                json={
                    "case_id": c5["id"],
                    "stage_name": "claim_gate",
                    "payload_snapshot": {"amount": "500.00"},
                },
            )
        ).json()
        await client.post(
            f"/v1/approvals/{a5['id']}/make",
            headers={"X-Dev-User": "alice-maker"},
            json={"overrides": [], "note": "Submitted."},
        )
        await client.post(
            f"/v1/approvals/{a5['id']}/check",
            headers={"X-Dev-User": "bob-checker"},
            json={"decision": "rejected", "note": "Suspected forgery."},
        )

        # Assign strictly ordered timestamps so newest-first sorting is deterministic.
        for idx, cid in enumerate((c1["id"], c2["id"], c3["id"], c4["id"], c5["id"])):
            await db_session.execute(
                text("UPDATE cases SET created_at = :ts WHERE id = :id"),
                {"ts": base_time + timedelta(minutes=idx), "id": cid},
            )
        for idx, aid in enumerate((a2["id"], a3["id"], a4_old["id"], a4_new["id"], a5["id"])):
            await db_session.execute(
                text("UPDATE approval_tasks SET created_at = :ts WHERE id = :id"),
                {"ts": base_time + timedelta(minutes=idx), "id": aid},
            )
        await db_session.commit()
        events_total = await db_session.scalar(text("SELECT count(*) FROM audit_events"))

        # 1) GET /v1/cases ordering, latest approval metadata, and artifact_count.
        all_cases = (await client.get("/v1/cases")).json()
        assert all_cases["total"] == 5
        assert [item["id"] for item in all_cases["items"]] == [
            c5["id"],
            c4["id"],
            c3["id"],
            c2["id"],
            c1["id"],
        ]
        by_id = {item["id"]: item for item in all_cases["items"]}
        assert by_id[c1["id"]]["artifact_count"] == 1
        assert by_id[c1["id"]]["approval_id"] is None
        assert by_id[c1["id"]]["approval_status"] is None
        assert by_id[c4["id"]]["approval_id"] == a4_new["id"]
        assert by_id[c4["id"]]["approval_status"] == "approved"
        assert by_id[c2["id"]]["approval_id"] == a2["id"]
        assert by_id[c2["id"]]["approval_status"] == "waiting_maker"

        # 2) GET /v1/cases filtering by status and case-insensitive q (external_ref & id).
        wire_cases = (await client.get("/v1/cases", params={"q": "wire"})).json()
        assert wire_cases["total"] == 2
        assert {item["id"] for item in wire_cases["items"]} == {c1["id"], c4["id"]}

        by_id_q = (await client.get("/v1/cases", params={"q": c3["id"][-8:].upper()})).json()
        assert by_id_q["total"] == 1
        assert by_id_q["items"][0]["id"] == c3["id"]

        waiting_checker_cases = (
            await client.get("/v1/cases", params={"status": "waiting_checker"})
        ).json()
        assert waiting_checker_cases["total"] == 1
        assert waiting_checker_cases["items"][0]["id"] == c3["id"]

        resolved = (
            await client.get("/v1/cases", params={"status": ["approved", "rejected"]})
        ).json()
        assert {item["id"] for item in resolved["items"]} == {c4["id"], c5["id"]}

        # Pagination + offset past end.
        page = (await client.get("/v1/cases", params={"limit": 2, "offset": 1})).json()
        assert page["total"] == 5
        assert [item["id"] for item in page["items"]] == [c4["id"], c3["id"]]
        empty_page = (await client.get("/v1/cases", params={"limit": 2, "offset": 50})).json()
        assert empty_page == {"items": [], "total": 5}

        # Validation bounds.
        assert (await client.get("/v1/cases", params={"limit": 0})).status_code == 422
        assert (await client.get("/v1/cases", params={"limit": 101})).status_code == 422
        assert (await client.get("/v1/cases", params={"offset": -1})).status_code == 422
        assert (await client.get("/v1/cases", params={"status": "bogus"})).status_code == 422

        # 3) GET /v1/approvals ordering, filtering, pagination.
        all_approvals = (await client.get("/v1/approvals")).json()
        assert all_approvals["total"] == 5
        assert [item["id"] for item in all_approvals["items"]] == [
            a5["id"],
            a4_new["id"],
            a4_old["id"],
            a3["id"],
            a2["id"],
        ]
        # Overrides preserved on list items.
        a3_item = next(item for item in all_approvals["items"] if item["id"] == a3["id"])
        assert len(a3_item["overrides"]) == 1
        assert a3_item["overrides"][0]["field_path"] == "amount"

        for query_status, expected_id in (
            ("waiting_maker", a2["id"]),
            ("waiting_checker", a3["id"]),
            ("returned_to_maker", a4_old["id"]),
            ("approved", a4_new["id"]),
            ("rejected", a5["id"]),
        ):
            filtered = (await client.get("/v1/approvals", params={"status": query_status})).json()
            assert filtered["total"] == 1
            assert filtered["items"][0]["id"] == expected_id

        apr_page = (await client.get("/v1/approvals", params={"limit": 2, "offset": 2})).json()
        assert apr_page["total"] == 5
        assert [item["id"] for item in apr_page["items"]] == [a4_old["id"], a3["id"]]
        assert (await client.get("/v1/approvals", params={"status": "invalid"})).status_code == 422

        # 4) GET /v1/platform/summary matches every single status count + audit events.
        summary = (await client.get("/v1/platform/summary")).json()
        assert summary == {
            "total_cases": 5,
            "pending_maker": 1,
            "waiting_checker": 1,
            "approved": 1,
            "rejected": 1,
            "resolved_cases": 2,
            "audit_events_total": events_total,
            "license_status": "active",
        }

        # 5) GET /v1/audit-events?case_id=... returns chronological timeline for one case only.
        c3_events = (await client.get("/v1/audit-events", params={"case_id": c3["id"]})).json()
        assert [ev["action"] for ev in c3_events] == [
            "case.created",
            "approval.created",
            "approval.maker_submitted",
        ]
        assert c3_events == sorted(c3_events, key=lambda ev: ev["seq"])
        all_events = (await client.get("/v1/audit-events")).json()
        assert len(all_events) == events_total
        assert len(all_events) > len(c3_events)


async def test_account_scoping_and_rbac_permissions(
    core_store: Any,
    core_gateway: Any,
    entitlement_factory: Any,
) -> None:
    entitlements = entitlement_factory(("idp", "fraud"))

    # Seed two tenants as platform admin.
    admin_app = _build_app(core_store, core_gateway, entitlements)
    async with AsyncClient(
        transport=ASGITransport(app=admin_app), base_url="http://test"
    ) as client:
        c_a = (
            await client.post(
                "/v1/cases",
                json={"account_id": "client-bank-a", "external_ref": "BANKA-1"},
            )
        ).json()
        c_b = (
            await client.post(
                "/v1/cases",
                json={"account_id": "client-bank-b", "external_ref": "BANKB-1"},
            )
        ).json()
        await client.post(
            "/v1/approvals",
            json={"case_id": c_a["id"], "stage_name": "gate", "payload_snapshot": {}},
        )
        await client.post(
            "/v1/approvals",
            json={"case_id": c_b["id"], "stage_name": "gate", "payload_snapshot": {}},
        )

    # Scoped viewer in client-bank-a sees ONLY client-bank-a data.
    viewer_a = CoreUser(subject="viewer-a", roles=frozenset({"viewer"}), client="client-bank-a")
    viewer_app = _build_app(core_store, core_gateway, entitlements, user_override=viewer_a)
    async with AsyncClient(
        transport=ASGITransport(app=viewer_app), base_url="http://test"
    ) as client:
        cases = (await client.get("/v1/cases")).json()
        assert cases["total"] == 1
        assert cases["items"][0]["id"] == c_a["id"]

        approvals = (await client.get("/v1/approvals")).json()
        assert approvals["total"] == 1
        assert approvals["items"][0]["case_id"] == c_a["id"]

        summary = (await client.get("/v1/platform/summary")).json()
        assert summary["total_cases"] == 1
        assert summary["pending_maker"] == 1
        assert summary["audit_events_total"] == 2

        # Cannot read bank-b case audit timeline.
        other_events = (await client.get("/v1/audit-events", params={"case_id": c_b["id"]})).json()
        assert other_events == []

    # Unauthenticated -> 401.
    anon_app = _build_app(core_store, core_gateway, entitlements, user_override=None)
    async with AsyncClient(transport=ASGITransport(app=anon_app), base_url="http://test") as client:
        for path in ("/v1/cases", "/v1/approvals", "/v1/platform/summary", "/v1/audit-events"):
            assert (await client.get(path)).status_code == 401

    # Authenticated user with no roles -> 403.
    no_role_user = CoreUser(subject="guest", roles=frozenset())
    forbidden_app = _build_app(core_store, core_gateway, entitlements, user_override=no_role_user)
    async with AsyncClient(
        transport=ASGITransport(app=forbidden_app), base_url="http://test"
    ) as client:
        for path in ("/v1/cases", "/v1/approvals", "/v1/platform/summary", "/v1/audit-events"):
            assert (await client.get(path)).status_code == 403


async def test_sql_core_store_queries_compile_for_postgresql() -> None:
    """Ensure every new SQLAlchemy query in ``SqlCoreStore`` compiles cleanly on Postgres."""
    compiled: list[str] = []
    pg = postgresql.dialect()

    class _FakeResult:
        def all(self) -> list[Any]:
            return []

    class _FakeSession:
        async def scalar(self, stmt: Any) -> Any:
            compiled.append(str(stmt.compile(dialect=pg)))
            return 0

        async def scalars(self, stmt: Any) -> list[Any]:
            compiled.append(str(stmt.compile(dialect=pg)))
            return []

        async def execute(self, stmt: Any) -> _FakeResult:
            compiled.append(str(stmt.compile(dialect=pg)))
            return _FakeResult()

    store = SqlCoreStore(_FakeSession())  # type: ignore[arg-type]
    await store.list_cases(account="client-a", statuses=("waiting_checker",), q="WIRE_100%")
    await store.list_approvals(account="client-a", status="waiting_maker")
    await store.get_platform_counts(account="client-a")
    await store.list_audit_events(account_id="client-a", case_id="case-123")

    assert len(compiled) >= 5
    assert any("ILIKE" in sql for sql in compiled)
    assert any("detail ->>" in sql for sql in compiled)
