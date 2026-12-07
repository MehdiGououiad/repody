"""Core's public intake, decisions, and retention."""

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.ids import new_id
from repody_core.domain.errors import ConflictError, NotFoundError
from repody_core.infra.models import AccessRequest, AccessRequestWindow
from repody_core.infra.repos.audit import AuditRepo
from repody_core.infra.repos.credits import CreditsRepo
from repody_core.schemas.access import AccessRequestInput, AccessRequestView, AccessStatus
from repody_core.schemas.credits import CreditGrantRequest


class AccessRepo:
    def __init__(self, session: AsyncSession, audit: AuditRepo, credits: CreditsRepo) -> None:
        self._session = session
        self._audit = audit
        self._credits = credits

    async def consume_access_request_quota(
        self, *, network_key: str, hourly_limit: int
    ) -> int | None:
        """Atomically consume one hourly intake slot before external Turnstile verification."""
        now = datetime.now(UTC)
        start = now.replace(minute=0, second=0, microsecond=0)
        accepted = await self._session.scalar(
            insert(AccessRequestWindow)
            .values(network_key=network_key, started_at=start, accepted=1)
            .on_conflict_do_update(
                index_elements=[AccessRequestWindow.network_key, AccessRequestWindow.started_at],
                set_={"accepted": AccessRequestWindow.accepted + 1},
                where=AccessRequestWindow.accepted < hourly_limit,
            )
            .returning(AccessRequestWindow.accepted)
        )
        await self._session.commit()
        if accepted is None:
            return int((start + timedelta(hours=1) - now).total_seconds()) + 1
        return None

    async def record_access_request(self, body: AccessRequestInput) -> None:
        stmt = insert(AccessRequest).values(
            id=new_id("req"),
            name=body.name,
            email=body.email,
            company=body.company,
            sector=body.sector,
            message=body.message,
            locale=body.locale,
            status="new",
            note="",
        )
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=[AccessRequest.email],
                index_where=text("status IN ('new', 'provisioning')"),
                set_={
                    "message": func.left(
                        func.concat_ws(
                            "\n\n",
                            func.nullif(AccessRequest.message, ""),
                            func.nullif(stmt.excluded.message, ""),
                        ),
                        8000,
                    )
                },
            )
        )
        await self._session.commit()

    async def list_access_requests(
        self, *, status: AccessStatus | None, limit: int, offset: int
    ) -> list[AccessRequestView]:
        stmt = select(AccessRequest).order_by(AccessRequest.created_at.desc(), AccessRequest.id)
        if status is not None:
            stmt = stmt.where(AccessRequest.status == status)
        rows = await self._session.scalars(stmt.limit(limit).offset(offset))
        return [AccessRequestView.model_validate(row) for row in rows]

    async def _pending_access_request(
        self,
        request_id: str,
        *,
        allow_provisioning: bool = False,
        stale_before: datetime | None = None,
    ) -> AccessRequest:
        row = await self._session.get(
            AccessRequest, request_id, with_for_update=True, populate_existing=True
        )
        if row is None:
            raise NotFoundError("Access request not found.")
        if row.status == "new":
            return row
        if row.status == "provisioning":
            if allow_provisioning:
                return row
            if stale_before is not None and (
                row.provisioning_started_at is None or row.provisioning_started_at < stale_before
            ):
                return row
        raise ConflictError(f"The access request is already {row.status}.")

    async def claim_access_request_for_approval(
        self, request_id: str, *, lease_seconds: int = 120
    ) -> tuple[AccessRequestView, str]:
        """Transition ``new -> provisioning`` in a short DB txn so Keycloak HTTP holds no lock."""
        now = datetime.now(UTC)
        token = secrets.token_hex(16)
        row = await self._pending_access_request(
            request_id, stale_before=now - timedelta(seconds=lease_seconds)
        )
        row.status = "provisioning"
        row.provisioning_started_at = now
        row.lease_token = token
        await self._session.commit()
        return AccessRequestView.model_validate(row), token

    async def release_access_request_claim(
        self, request_id: str, *, lease_token: str | None = None
    ) -> None:
        if self._session.in_transaction():
            await self._session.rollback()
        row = await self._session.get(
            AccessRequest, request_id, with_for_update=True, populate_existing=True
        )
        if (
            row is not None
            and row.status == "provisioning"
            and (lease_token is None or row.lease_token == lease_token)
        ):
            row.status = "new"
            row.provisioning_started_at = None
            row.lease_token = None
        await self._session.commit()

    async def approve_access_request(
        self,
        request_id: str,
        *,
        account_id: str,
        actor_sub: str,
        user_id: str,
        credits: int,
        invited: bool,
        lease_token: str | None = None,
    ) -> AccessRequestView:
        row = await self._pending_access_request(request_id, allow_provisioning=True)
        if (
            lease_token is not None
            and row.status == "provisioning"
            and row.lease_token != lease_token
        ):
            raise ConflictError("The access request approval lease was superseded.")
        row.status, row.account_id = "approved", account_id
        row.provisioning_started_at = None
        row.lease_token = None
        row.decided_by, row.decided_at = actor_sub, datetime.now(UTC)
        if credits:
            await self._credits.grant_credits_uncommitted(
                CreditGrantRequest(
                    account_id=account_id, amount=credits, note=f"Access request {request_id}"
                ),
                request_key=f"access-request:{request_id}",
                actor_sub=actor_sub,
            )
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="access.approved",
            resource_id=request_id,
            detail={"user_id": user_id, "invited": invited},
        )
        await self._session.commit()
        return AccessRequestView.model_validate(row)

    async def decline_access_request(
        self, request_id: str, *, actor_sub: str, note: str
    ) -> AccessRequestView:
        row = await self._pending_access_request(request_id)
        row.status, row.note = "declined", note
        row.decided_by, row.decided_at = actor_sub, datetime.now(UTC)
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=None,
            module="core",
            action="access.declined",
            resource_id=request_id,
            detail={},
        )
        await self._session.commit()
        return AccessRequestView.model_validate(row)

    async def prune_access_requests(self, *, retention_days: int) -> None:
        now = datetime.now(UTC)
        await self._session.execute(
            delete(AccessRequestWindow).where(
                AccessRequestWindow.started_at < now - timedelta(days=1)
            )
        )
        await self._session.execute(
            delete(AccessRequest).where(
                AccessRequest.status == "declined",
                AccessRequest.decided_at < now - timedelta(days=retention_days),
            )
        )
        await self._session.commit()
