"""Core's public intake, decisions, and retention."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert

from repody_common.ids import new_id
from repody_core.infra.models import AccessRequest, AccessRequestWindow
from repody_core.infra.repos.credits import CreditsRepoMixin
from repody_core.schemas.access import AccessRequestInput, AccessRequestView, AccessStatus
from repody_core.schemas.credits import CreditGrantRequest
from repody_core.schemas.errors import ConflictError, NotFoundError


class AccessRepoMixin(CreditsRepoMixin):
    async def submit_access_request(
        self, body: AccessRequestInput, *, network_key: str, hourly_limit: int
    ) -> int | None:
        now = datetime.now(UTC)
        start = now.replace(minute=0, second=0, microsecond=0)
        limit = await self._session.scalar(
            insert(AccessRequestWindow)
            .values(network_key=network_key, started_at=start, accepted=1)
            .on_conflict_do_update(
                index_elements=[AccessRequestWindow.network_key, AccessRequestWindow.started_at],
                set_={"accepted": AccessRequestWindow.accepted + 1},
                where=AccessRequestWindow.accepted < hourly_limit,
            )
            .returning(AccessRequestWindow.accepted)
        )
        if limit is None:
            return int((start + timedelta(hours=1) - now).total_seconds()) + 1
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
                index_where=text("status = 'new'"),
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
        return None

    async def list_access_requests(
        self, *, status: AccessStatus | None, limit: int, offset: int
    ) -> list[AccessRequestView]:
        stmt = select(AccessRequest).order_by(AccessRequest.created_at.desc(), AccessRequest.id)
        if status is not None:
            stmt = stmt.where(AccessRequest.status == status)
        rows = await self._session.scalars(stmt.limit(limit).offset(offset))
        return [AccessRequestView.model_validate(row) for row in rows]

    async def _pending_access_request(self, request_id: str) -> AccessRequest:
        row = await self._session.get(
            AccessRequest, request_id, with_for_update=True, populate_existing=True
        )
        if row is None:
            raise NotFoundError("Access request not found.")
        if row.status != "new":
            raise ConflictError(f"The access request is already {row.status}.")
        return row

    async def lock_access_request(self, request_id: str) -> AccessRequestView:
        return AccessRequestView.model_validate(await self._pending_access_request(request_id))

    async def approve_access_request(
        self,
        request_id: str,
        *,
        account_id: str,
        actor_sub: str,
        user_id: str,
        credits: int,
        invited: bool,
    ) -> AccessRequestView:
        row = await self._pending_access_request(request_id)
        row.status, row.account_id = "approved", account_id
        row.decided_by, row.decided_at = actor_sub, datetime.now(UTC)
        if credits:
            await self._grant_credits(
                CreditGrantRequest(
                    account_id=account_id, amount=credits, note=f"Access request {request_id}"
                ),
                request_key=f"access-request:{request_id}",
                actor_sub=actor_sub,
            )
        await self._append_audit(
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
        await self._append_audit(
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
