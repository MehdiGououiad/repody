"""Transactional grants and account totals over Core's append-only ledger."""

from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.ids import new_id
from repody_core.domain.errors import ConflictError, CoreError
from repody_core.infra.models import CreditEntry, CreditReservation, PipelineRun
from repody_core.infra.repos.audit import AuditRepo
from repody_core.schemas.credits import AccountUsage, CreditGrant, CreditGrantRequest


class CreditsRepo:
    def __init__(self, session: AsyncSession, audit: AuditRepo) -> None:
        self._session = session
        self._audit = audit

    async def available_credits(self, account_id: str) -> int:
        """Current ledger balance minus active holds (caller holds account admission lock)."""
        balance = (
            select(func.coalesce(func.sum(CreditEntry.amount), 0))
            .where(CreditEntry.account_id == account_id)
            .scalar_subquery()
        )
        held = (
            select(func.coalesce(func.sum(CreditReservation.amount), 0))
            .where(CreditReservation.account_id == account_id)
            .scalar_subquery()
        )
        available = await self._session.scalar(select(balance - held))
        return int(available or 0)

    async def reserve_credits(
        self, pipeline_id: str, account_id: str, holds: dict[int, int]
    ) -> None:
        # The caller holds the account admission lock. Ledger and holds share a snapshot.
        available = await self.available_credits(account_id)
        needed = sum(holds.values())
        if available < needed:
            raise CoreError(
                402,
                f"This pipeline needs {needed} credits. Available: {available}.",
                code="not_enough_credits",
                params={"needed": needed, "available": available},
            )
        self._session.add_all(
            CreditReservation(
                pipeline_id=pipeline_id, stage_index=stage, account_id=account_id, amount=amount
            )
            for stage, amount in holds.items()
        )

    async def begin_credit_stage(self, pipeline_id: str, stage_index: int) -> bool:
        run = await self._session.get(
            PipelineRun, pipeline_id, with_for_update=True, populate_existing=True
        )
        if run is None or run.finished_at is not None:
            return False
        hold = await self._session.get(CreditReservation, (pipeline_id, stage_index))
        if hold is None:
            raise ConflictError("The extraction stage does not have a credit reservation.")
        hold.started = True
        await self._session.commit()
        return True

    def _record_extraction_debit(self, run: PipelineRun, stage_index: int, pages: int) -> None:
        if pages > 0:
            self._session.add(
                CreditEntry(
                    id=new_id("cr"),
                    account_id=run.account_id,
                    kind="extraction",
                    amount=-pages,
                    pipeline_id=run.id,
                    stage_index=stage_index,
                    actor_sub="system:pipeline",
                    note="",
                    created_at=datetime.now(UTC),
                )
            )

    async def settle_credit_stage(self, run: PipelineRun, stage_index: int, pages: int) -> None:
        hold = await self._session.get(CreditReservation, (run.id, stage_index))
        if hold is not None:
            if not hold.started or pages > hold.amount:
                raise ConflictError(
                    "Extraction usage does not match the stage's credit reservation."
                )
            await self._session.delete(hold)
        self._record_extraction_debit(run, stage_index, pages)

    async def finish_credit_reservations(self, run: PipelineRun) -> None:
        # A start authorizes work but proves no usage. Only a validated stage receipt
        # can debit the ledger. The terminal transition holds the pipeline row lock.
        await self._session.execute(
            delete(CreditReservation).where(CreditReservation.pipeline_id == run.id)
        )

    async def grant_credits(
        self, grant: CreditGrantRequest, *, request_key: str, actor_sub: str
    ) -> CreditGrant:
        receipt = await self.grant_credits_uncommitted(
            grant, request_key=request_key, actor_sub=actor_sub
        )
        await self._session.commit()
        return receipt

    async def grant_credits_uncommitted(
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

        await self._audit.append(
            actor_sub=actor_sub,
            account_id=grant.account_id,
            module="core",
            action="credits.granted",
            resource_id=row.id,
            detail={"amount": grant.amount, "note": grant.note},
        )
        return CreditGrant.model_validate(row)

    async def list_credit_usage(
        self, *, account_id: str | None, include_all: bool, limit: int, offset: int
    ) -> list[AccountUsage]:
        entry = CreditEntry
        extraction = entry.kind == "extraction"
        holds = (
            select(func.coalesce(func.sum(CreditReservation.amount), 0))
            .where(CreditReservation.account_id == entry.account_id)
            .correlate(entry)
            .scalar_subquery()
        )
        query = (
            select(
                entry.account_id,
                func.sum(entry.amount),
                holds,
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
                held=held,
                available=balance - held,
                credits_granted=granted,
                pages_charged=pages,
                extraction_stages=stages,
            )
            for account, balance, held, granted, pages, stages in rows
        ]
        if not accounts and not include_all and offset == 0:
            return [AccountUsage(account_id=account_id)]
        return accounts
