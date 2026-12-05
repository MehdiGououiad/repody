"""Transactional grants and account totals over Core's append-only ledger."""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from repody_common.ids import new_id
from repody_core.infra.models import CreditEntry
from repody_core.infra.repos.audit import AuditRepoMixin
from repody_core.schemas.credits import AccountUsage, CreditGrant, CreditGrantRequest
from repody_core.schemas.errors import ConflictError


class CreditsRepoMixin(AuditRepoMixin):
    async def grant_credits(
        self, grant: CreditGrantRequest, *, request_key: str, actor_sub: str
    ) -> CreditGrant:
        stmt = (
            insert(CreditEntry)
            .values(
                id=new_id("cr"),
                account_id=grant.account_id,
                kind="grant",
                amount=grant.amount,
                note=grant.note,
                request_key=request_key,
                actor_sub=actor_sub,
                created_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(
                index_elements=[CreditEntry.account_id, CreditEntry.request_key]
            )
            .returning(CreditEntry)
        )
        row = await self._session.scalar(stmt)
        if row is None:
            existing = await self._session.scalar(
                select(CreditEntry).where(
                    CreditEntry.account_id == grant.account_id,
                    CreditEntry.request_key == request_key,
                )
            )
            if (
                existing is None
                or existing.amount != grant.amount
                or existing.note != grant.note
                or existing.actor_sub != actor_sub
            ):
                raise ConflictError("That idempotency key already belongs to another grant.")
            return CreditGrant.model_validate(existing)

        await self._append_audit(
            actor_sub=actor_sub,
            account_id=grant.account_id,
            module="core",
            action="credits.granted",
            resource_id=row.id,
            detail={"amount": grant.amount, "note": grant.note},
        )
        await self._session.commit()
        return CreditGrant.model_validate(row)

    async def list_credit_usage(
        self, *, account_id: str | None, include_all: bool, limit: int, offset: int
    ) -> list[AccountUsage]:
        entry = CreditEntry
        extraction = entry.kind == "extraction"
        query = (
            select(
                entry.account_id,
                func.sum(entry.amount),
                func.coalesce(func.sum(entry.amount).filter(entry.kind == "grant"), 0),
                func.coalesce(-func.sum(entry.amount).filter(extraction), 0),
                func.count().filter(extraction),
            )
            .group_by(entry.account_id)
            .order_by(entry.account_id)
            .limit(limit)
            .offset(offset)
        )
        if not include_all:
            query = query.where(entry.account_id == account_id)
        rows = await self._session.execute(query)
        accounts = [
            AccountUsage(
                account_id=account,
                balance=balance,
                credits_granted=granted,
                pages_charged=pages,
                extraction_stages=stages,
            )
            for account, balance, granted, pages, stages in rows
        ]
        if not accounts and not include_all and offset == 0:
            return [AccountUsage(account_id=account_id)]
        return accounts
