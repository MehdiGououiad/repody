"""Tests for RFC 8785 canonical hashing, SHA-256 audit chain verification, and security guards."""

from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_core.app.approvals import verify_stored_audit_chain
from repody_core.domain.hashing import (
    GENESIS_HASH,
    AuditChainItem,
    canonical_sha256,
    compute_event_hash,
    verify_audit_chain,
)
from repody_core.infra.auth import CoreUser
from repody_core.settings import CoreSettings


def _make_item(
    prev_hash: str,
    *,
    event_id: str,
    action: str,
    detail: dict[str, object],
) -> AuditChainItem:
    created_at_iso = "2026-11-27T16:00:00+00:00"
    event_hash = compute_event_hash(
        prev_hash,
        event_id=event_id,
        actor_sub="maker-1",
        account_id="client-bank-a",
        module="core",
        action=action,
        resource_id="case-1",
        detail=dict(detail),
        created_at_iso=created_at_iso,
    )
    return AuditChainItem(
        id=event_id,
        actor_sub="maker-1",
        account_id="client-bank-a",
        module="core",
        action=action,
        resource_id="case-1",
        detail=dict(detail),
        created_at_iso=created_at_iso,
        prev_hash=prev_hash,
        event_hash=event_hash,
    )


def test_rfc8785_canonical_sha256_is_key_order_independent() -> None:
    a = {"b": 2, "a": {"z": True, "m": [1, 2, 3]}}
    b = {"a": {"m": [1, 2, 3], "z": True}, "b": 2}
    assert canonical_sha256(a) == canonical_sha256(b)


def test_audit_chain_detects_tampering_and_missing_links() -> None:
    e1 = _make_item(GENESIS_HASH, event_id="evt-1", action="case.created", detail={"x": 1})
    e2 = _make_item(e1.event_hash, event_id="evt-2", action="approval.created", detail={"x": 2})
    e3 = _make_item(e2.event_hash, event_id="evt-3", action="approval.approved", detail={"x": 3})

    assert verify_audit_chain([e1, e2, e3]) == (True, 3, None)

    tampered_e2 = AuditChainItem(
        id=e2.id,
        actor_sub=e2.actor_sub,
        account_id=e2.account_id,
        module=e2.module,
        action=e2.action,
        resource_id=e2.resource_id,
        detail={"x": 999},
        created_at_iso=e2.created_at_iso,
        prev_hash=e2.prev_hash,
        event_hash=e2.event_hash,
    )
    assert verify_audit_chain([e1, tampered_e2, e3]) == (False, 1, "evt-2")

    # Deleting link 2 breaks link 3's prev_hash pointer.
    assert verify_audit_chain([e1, e3]) == (False, 1, "evt-3")


async def test_stored_audit_chain_verifies_across_multiple_batches(
    core_store: Any, db_session: AsyncSession, owner_session: AsyncSession
) -> None:
    """Audit chain verification must paginate past a single batch and catch later tampering."""
    from repody_core.schemas.cases import CreateCaseRequest

    for i in range(5):
        await core_store.create_case(
            case_id=f"case-batch-{i}",
            actor_sub="maker-1",
            request=CreateCaseRequest(
                account_id="client-bank-a",
                external_ref=f"BATCH-{i}",
                input_payload={"index": i},
            ),
        )

    valid_res = await verify_stored_audit_chain(core_store, batch_size=2)
    assert valid_res.valid is True
    assert valid_res.checked_count == 5
    assert valid_res.first_broken_id is None

    # The append-only trigger must block direct UPDATE/DELETE mutations.
    fourth_id = await db_session.scalar(
        text("SELECT id FROM audit_events ORDER BY seq OFFSET 3 LIMIT 1")
    )
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError, match="audit_events is append-only"):
        await db_session.execute(
            text("""UPDATE audit_events SET detail = '{"tampered": true}' WHERE id = :id"""),
            {"id": fourth_id},
        )
    await db_session.rollback()

    with pytest.raises(DBAPIError, match="audit_events is append-only"):
        await db_session.execute(
            text("DELETE FROM audit_events WHERE id = :id"),
            {"id": fourth_id},
        )
    await db_session.rollback()

    # Even if the table owner bypasses the trigger and tampers with a row, verification catches it.
    await owner_session.execute(
        text("ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_append_only")
    )
    try:
        await owner_session.execute(
            text("""UPDATE audit_events SET detail = '{"tampered": true}' WHERE id = :id"""),
            {"id": fourth_id},
        )
        await owner_session.commit()
    finally:
        await owner_session.execute(
            text("ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_append_only")
        )
        await owner_session.commit()

    broken_res = await verify_stored_audit_chain(core_store, batch_size=2)
    assert broken_res.valid is False
    assert broken_res.checked_count == 3
    assert broken_res.first_broken_id == fourth_id


def test_core_settings_requires_oidc_in_production_and_staging() -> None:
    for env in ("production", "staging"):
        with pytest.raises(ValidationError, match="REPODY_CORE_OIDC_ENABLED"):
            CoreSettings(deployment_environment=env, oidc_enabled=False)

        with pytest.raises(ValidationError, match="REPODY_CORE_OIDC_ISSUER"):
            CoreSettings(
                deployment_environment=env,
                oidc_enabled=True,
                oidc_issuer=None,
                oidc_audience="repody-api",
            )

        with pytest.raises(ValidationError, match="REPODY_CORE_OIDC_AUDIENCE"):
            CoreSettings(
                deployment_environment=env,
                oidc_enabled=True,
                oidc_issuer="https://auth.example.com/realms/repody",
                oidc_audience=None,
            )

        valid = CoreSettings(
            deployment_environment=env,
            oidc_enabled=True,
            oidc_issuer="https://auth.example.com/realms/repody",
            oidc_audience="repody-api",
        )
        assert valid.oidc_enabled is True


async def test_a_tenant_verifies_only_its_own_audit_chain(core_store: Any) -> None:
    """Every role that reads the audit trail may verify it; RLS keeps it to the caller's account."""
    from repody_core.infra.uow import SqlUnitOfWork
    from repody_core.schemas.cases import CreateCaseRequest

    for role in ("viewer", "operator", "checker", "admin"):
        assert CoreUser(subject="u", roles=frozenset({role}), client="bank-a").can("audit:verify")
    for account, count in (("client-bank-a", 2), ("client-bank-b", 3)):
        for i in range(count):
            await core_store.create_case(
                case_id=f"case-{account}-{i}",
                actor_sub="maker-1",
                request=CreateCaseRequest(account_id=account),
            )

    async with SqlUnitOfWork(tenant_id="client-bank-a") as tenant_store:
        own = await verify_stored_audit_chain(tenant_store)
    assert (own.valid, own.checked_count) == (True, 2)
    everything = await verify_stored_audit_chain(core_store)
    assert (everything.valid, everything.checked_count) == (True, 5)
