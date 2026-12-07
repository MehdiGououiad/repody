"""Unit tests for ``SqlUnitOfWork``, composed repository sub-aggregates, and pure domain rules."""

import pytest

from repody_core.domain.identity import CoreUser
from repody_core.domain.lifecycle import assert_approval_transition
from repody_core.infra.uow import SqlUnitOfWork
from repody_core.schemas.cases import CreateCaseRequest


async def test_sql_unit_of_work_binds_rls_and_rolls_back_on_error(database: None) -> None:
    async with SqlUnitOfWork(is_platform_admin=True) as store:
        await store.ping()
        created = await store.cases.create_case(
            case_id="case-uow-ok",
            actor_sub="uow-tester",
            request=CreateCaseRequest(account_id="client-uow"),
        )
        assert created.id == "case-uow-ok"

    async def _fail_inside_uow() -> None:
        async with SqlUnitOfWork(tenant_id="client-uow", is_platform_admin=False) as store:
            await store.cases.create_case(
                case_id="case-uow-rollback",
                actor_sub="uow-tester",
                request=CreateCaseRequest(account_id="client-uow"),
                commit=False,
            )
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        await _fail_inside_uow()

    async with SqlUnitOfWork(is_platform_admin=True) as store:
        assert await store.cases.get_case("case-uow-ok", account="client-uow") is not None
        assert await store.cases.get_case("case-uow-rollback", account=None) is None


def test_pure_domain_identity_and_lifecycle() -> None:
    admin = CoreUser(subject="plat-1", roles=frozenset({"platform_admin"}), client="client-a")
    assert admin.is_platform_admin is True
    assert admin.account is None
    assert admin.can("audit:verify") is True

    assert_approval_transition("waiting_maker", "waiting_checker")
    with pytest.raises(ValueError, match="Invalid approval transition"):
        assert_approval_transition("approved", "rejected")
