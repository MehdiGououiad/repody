"""Hash-chained regulatory audit ledger and platform counts repository mixin."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.ids import new_id
from repody_core.domain.errors import ConflictError
from repody_core.domain.hashing import GENESIS_HASH, compute_event_hash
from repody_core.infra.models import ApprovalTask, AuditCheckpoint, AuditEvent, Case, TenantMemberOp
from repody_core.schemas.audit import AuditEventResponse, PlatformCounts
from repody_core.schemas.tenants import MemberAuditAction

PLATFORM_AUDIT_CHAIN_KEY = "__platform__"


class AuditRepo:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _lock_audit_chain(self, chain_key: str) -> None:
        """Serialize hash-chain appends per account (or platform) so concurrent writers never fork."""
        bind = self._session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"repody_core_audit_chain:{chain_key}"},
            )

    async def append(
        self,
        *,
        actor_sub: str,
        account_id: str | None,
        module: str,
        action: str,
        resource_id: str,
        detail: dict[str, Any],
    ) -> AuditEvent:
        chain_key = account_id or PLATFORM_AUDIT_CHAIN_KEY
        await self._lock_audit_chain(chain_key)
        prev = (
            await self._session.execute(
                select(AuditEvent.event_hash, AuditEvent.chain_seq)
                .where(AuditEvent.chain_key == chain_key)
                .order_by(AuditEvent.chain_seq.desc())
                .limit(1)
            )
        ).first()
        prev_hash = prev[0] if prev is not None else GENESIS_HASH
        next_chain_seq = (int(prev[1]) if prev is not None else 0) + 1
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
            chain_key=chain_key,
            chain_seq=next_chain_seq,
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
        await self.append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="tenant.provisioned",
            resource_id=group_id,
            detail={"created": created},
        )
        await self._session.commit()

    async def acquire_tenant_member_lease(self, user_id: str, *, lease_seconds: int = 30) -> str:
        """Acquire a short DB lease row and commit immediately so no lock is held during HTTP."""
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=lease_seconds)
        token = secrets.token_hex(16)
        claimed = await self._session.scalar(
            insert(TenantMemberOp)
            .values(user_id=user_id, expires_at=expires_at, lease_token=token)
            .on_conflict_do_update(
                index_elements=[TenantMemberOp.user_id],
                set_={"expires_at": expires_at, "lease_token": token},
                where=TenantMemberOp.expires_at < now,
            )
            .returning(TenantMemberOp.user_id)
        )
        await self._session.commit()
        if claimed is None:
            raise ConflictError("Another operation is already in progress for this member.")
        return token

    async def release_tenant_member_lease(
        self, user_id: str, *, lease_token: str | None = None
    ) -> None:
        if self._session.in_transaction():
            await self._session.rollback()
        stmt = delete(TenantMemberOp).where(TenantMemberOp.user_id == user_id)
        if lease_token is not None:
            stmt = stmt.where(TenantMemberOp.lease_token == lease_token)
        await self._session.execute(stmt)
        await self._session.commit()

    async def audit_tenant_member_change(
        self,
        *,
        actor_sub: str,
        account_id: str,
        user_id: str,
        action: MemberAuditAction,
        detail: dict[str, str | bool],
    ) -> None:
        await self.append(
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
                chain_key=row.chain_key,
                chain_seq=row.chain_seq,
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

    async def anchor_audit_checkpoints(self) -> list[dict[str, Any]]:
        """Write latest per-chain audit tips into ``audit_checkpoints`` for external anchoring."""
        max_event_seq = (
            select(
                AuditEvent.chain_key,
                func.max(AuditEvent.chain_seq).label("max_seq"),
            )
            .group_by(AuditEvent.chain_key)
            .subquery()
        )
        latest_checkpoints = (
            select(
                AuditCheckpoint.chain_key,
                func.max(AuditCheckpoint.up_to_seq).label("last_seq"),
            )
            .group_by(AuditCheckpoint.chain_key)
            .subquery()
        )
        rows = (
            await self._session.execute(
                select(
                    AuditEvent.chain_key,
                    AuditEvent.chain_seq,
                    AuditEvent.event_hash,
                )
                .join(
                    max_event_seq,
                    (AuditEvent.chain_key == max_event_seq.c.chain_key)
                    & (AuditEvent.chain_seq == max_event_seq.c.max_seq),
                )
                .outerjoin(
                    latest_checkpoints,
                    latest_checkpoints.c.chain_key == AuditEvent.chain_key,
                )
                .where(
                    or_(
                        latest_checkpoints.c.last_seq.is_(None),
                        AuditEvent.chain_seq > latest_checkpoints.c.last_seq,
                    )
                )
            )
        ).all()
        if not rows:
            return []
        now = datetime.now(UTC)
        anchored: list[dict[str, Any]] = []
        for chain_key, chain_seq, event_hash in rows:
            checkpoint_id = new_id("chk")
            inserted = await self._session.scalar(
                insert(AuditCheckpoint)
                .values(
                    id=checkpoint_id,
                    chain_key=str(chain_key),
                    up_to_seq=int(chain_seq),
                    tip_hash=str(event_hash),
                    created_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[AuditCheckpoint.chain_key, AuditCheckpoint.up_to_seq]
                )
                .returning(AuditCheckpoint.id)
            )
            if inserted is not None:
                anchored.append(
                    {
                        "checkpoint_id": str(inserted),
                        "chain_key": str(chain_key),
                        "up_to_seq": int(chain_seq),
                        "tip_hash": str(event_hash),
                        "anchored_at": now.isoformat(),
                    }
                )
        await self._session.commit()
        return anchored
