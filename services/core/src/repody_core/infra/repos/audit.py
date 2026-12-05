"""Hash-chained regulatory audit ledger and platform counts repository mixin."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.ids import new_id
from repody_core.infra.models import ApprovalTask, AuditEvent, Case
from repody_core.schemas.audit import AuditEventResponse, PlatformCounts
from repody_core.schemas.hashing import GENESIS_HASH, compute_event_hash
from repody_core.schemas.tenants import MemberAuditAction


class AuditRepoMixin:
    _session: AsyncSession

    async def _lock_audit_chain(self) -> None:
        """Serialize hash-chain appends on PostgreSQL so concurrent writers cannot fork."""
        bind = self._session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('repody_core_audit_events'))")
            )

    async def _append_audit(
        self,
        *,
        actor_sub: str,
        account_id: str | None,
        module: str,
        action: str,
        resource_id: str,
        detail: dict[str, Any],
    ) -> AuditEvent:
        await self._lock_audit_chain()
        prev_hash = (
            await self._session.scalar(
                select(AuditEvent.event_hash).order_by(AuditEvent.seq.desc()).limit(1)
            )
        ) or GENESIS_HASH
        event_id = new_id("evt")
        now = datetime.now(UTC)
        event_hash = compute_event_hash(
            prev_hash,
            event_id=event_id,
            actor_sub=actor_sub,
            account_id=account_id,
            module=module,
            action=action,
            resource_id=resource_id,
            detail=detail,
            created_at_iso=now.isoformat(),
        )
        row = AuditEvent(
            id=event_id,
            actor_sub=actor_sub,
            account_id=account_id,
            module=module,
            action=action,
            resource_id=resource_id,
            detail=detail,
            prev_hash=prev_hash,
            event_hash=event_hash,
            created_at=now,
        )
        self._session.add(row)
        return row

    async def audit_tenant_provisioning(
        self, *, actor_sub: str, account_id: str, group_id: str, created: bool
    ) -> None:
        await self._append_audit(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="tenant.provisioned",
            resource_id=group_id,
            detail={"created": created},
        )
        await self._session.commit()

    async def lock_tenant_member(self, user_id: str) -> None:
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"repody_core_tenant_member:{user_id}"},
        )

    async def audit_tenant_member_change(
        self,
        *,
        actor_sub: str,
        account_id: str,
        user_id: str,
        action: MemberAuditAction,
        detail: dict[str, str | bool],
    ) -> None:
        await self._append_audit(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action=action,
            resource_id=user_id,
            detail=detail,
        )
        await self._session.commit()

    async def list_audit_events(
        self,
        *,
        account_id: str | None = None,
        case_id: str | None = None,
        after_seq: int = 0,
        limit: int = 200,
        administrative: bool = False,
    ) -> list[AuditEventResponse]:
        stmt = select(AuditEvent).limit(limit)
        if administrative:
            stmt = stmt.where(
                or_(
                    AuditEvent.action.startswith("tenant."),
                    AuditEvent.action.startswith("access."),
                    AuditEvent.action == "credits.granted",
                )
            ).order_by(AuditEvent.seq.desc())
        else:
            stmt = stmt.order_by(AuditEvent.seq.asc())
        if after_seq > 0:
            stmt = stmt.where(AuditEvent.seq > after_seq)
        if account_id is not None:
            stmt = stmt.where(AuditEvent.account_id == account_id)
        if case_id is not None:
            stmt = stmt.where(
                or_(
                    AuditEvent.resource_id == case_id,
                    AuditEvent.detail["case_id"].astext == case_id,
                )
            )
        rows = list(await self._session.scalars(stmt))
        return [
            AuditEventResponse(
                seq=row.seq,
                id=row.id,
                actor_sub=row.actor_sub,
                account_id=row.account_id,
                module=row.module,
                action=row.action,
                resource_id=row.resource_id,
                detail=row.detail,
                prev_hash=row.prev_hash,
                event_hash=row.event_hash,
                created_at=row.created_at,
            )
            for row in rows
        ]

    async def get_platform_counts(self, *, account: str | None) -> PlatformCounts:
        cases_stmt = select(func.count(Case.id))
        approvals_stmt = select(ApprovalTask.status, func.count(ApprovalTask.id)).group_by(
            ApprovalTask.status
        )
        audit_stmt = select(func.count(AuditEvent.id))

        if account is not None:
            cases_stmt = cases_stmt.where(Case.account_id == account)
            approvals_stmt = approvals_stmt.join(Case, Case.id == ApprovalTask.case_id).where(
                Case.account_id == account
            )
            audit_stmt = audit_stmt.where(AuditEvent.account_id == account)

        total_cases = int((await self._session.scalar(cases_stmt)) or 0)
        approval_rows = (await self._session.execute(approvals_stmt)).all()
        by_status: dict[str, int] = {str(status): int(cnt) for status, cnt in approval_rows}
        audit_events_total = int((await self._session.scalar(audit_stmt)) or 0)

        return PlatformCounts(
            total_cases=total_cases,
            pending_maker=by_status.get("waiting_maker", 0),
            waiting_checker=by_status.get("waiting_checker", 0),
            approved=by_status.get("approved", 0),
            rejected=by_status.get("rejected", 0),
            returned_to_maker=by_status.get("returned_to_maker", 0),
            audit_events_total=audit_events_total,
        )
