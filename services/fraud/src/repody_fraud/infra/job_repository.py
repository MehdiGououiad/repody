"""Persistent standalone scan state and atomic job transitions."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.ids import new_id
from repody_fraud.infra.models import FraudAnalysis, FraudJob, FraudScanAttempt
from repody_fraud.schemas.jobs import (
    ACTIVE_JOB_STATES,
    EVIDENCE_CLEANUP_DELAY,
    JOB_TIMEOUT_MINUTES,
    UPLOAD_TIMEOUT_MINUTES,
)

_ACTIVE = FraudJob.status.in_(ACTIVE_JOB_STATES)


def _upload_expired(now: datetime) -> ColumnElement[bool]:
    return ~FraudJob.upload_finished & (
        FraudJob.created_at < now - timedelta(minutes=UPLOAD_TIMEOUT_MINUTES)
    )


class ScanAttemptLostError(Exception):
    """The job was cancelled, expired, or claimed by a newer attempt."""


class SqlFraudJobStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def by_key(self, tenant_key: str, key: str) -> FraudJob | None:
        return await self._session.scalar(
            select(FraudJob).where(
                FraudJob.tenant_key == tenant_key, FraudJob.idempotency_key == key
            )
        )

    async def create(
        self,
        *,
        job_id: str,
        account_id: str | None,
        tenant_key: str,
        key: str | None,
        digest: str,
        input_data: dict[str, Any],
    ) -> FraudJob | None:
        job = await self._session.scalar(
            insert(FraudJob)
            .values(
                id=job_id,
                account_id=account_id,
                tenant_key=tenant_key,
                idempotency_key=key,
                input_digest=digest,
                input_data=input_data,
                status="queued",
            )
            .on_conflict_do_nothing(index_elements=[FraudJob.tenant_key, FraudJob.idempotency_key])
            .returning(FraudJob)
        )
        await self._session.commit()
        return job

    async def get(self, job_id: str, account_id: str | None) -> FraudJob | None:
        return await self._session.scalar(
            select(FraudJob)
            .where(FraudJob.id == job_id, FraudJob.account_id == account_id)
            .execution_options(populate_existing=True)
        )

    async def finish_upload(self, job_id: str, *, failed: bool = False) -> None:
        await self._session.execute(
            update(FraudJob).where(FraudJob.id == job_id).values(upload_finished=True)
        )
        if failed:
            await self._session.execute(
                update(FraudJob)
                .where(FraudJob.id == job_id, _ACTIVE)
                .values(status="failed", error="The scan upload could not be stored.")
            )
        await self._session.commit()

    async def record_dispatch(self, job_id: str, run_id: str) -> None:
        await self._session.execute(
            update(FraudJob)
            .where(FraudJob.id == job_id, _ACTIVE, FraudJob.hatchet_run_id.is_(None))
            .values(hatchet_run_id=run_id)
        )
        await self._session.commit()

    async def claim(self, job_id: str, run_id: str) -> FraudJob | None:
        attempt_id = new_id("frd")
        job = await self._session.scalar(
            update(FraudJob)
            .where(FraudJob.id == job_id, _ACTIVE, FraudJob.upload_finished)
            .values(status="running", attempt_id=attempt_id, hatchet_run_id=run_id)
            .returning(FraudJob)
        )
        if job is not None:
            self._session.add(
                FraudScanAttempt(
                    id=attempt_id,
                    job_id=job_id,
                    cleanup_after=datetime.now(UTC) + EVIDENCE_CLEANUP_DELAY,
                )
            )
        await self._session.commit()
        return job

    async def publish(self, job_id: str, analysis_id: str) -> None:
        """Fence the attempt inside the transaction that inserts the report."""
        published = await self._session.scalar(
            update(FraudJob)
            .where(
                FraudJob.id == job_id,
                FraudJob.status == "running",
                FraudJob.attempt_id == analysis_id,
            )
            .values(status="completed", analysis_id=analysis_id)
            .returning(FraudJob.id)
        )
        if published is None:
            raise ScanAttemptLostError
        await self._session.execute(
            delete(FraudScanAttempt).where(FraudScanAttempt.id == analysis_id)
        )

    async def abandoned_attempts(self) -> list[str]:
        """Only consider attempts that can no longer publish a report."""
        published_report = select(FraudAnalysis.id).where(FraudAnalysis.id == FraudScanAttempt.id)
        attempt_is_inactive = or_(
            ~_ACTIVE, FraudJob.attempt_id.is_distinct_from(FraudScanAttempt.id)
        )
        return list(
            await self._session.scalars(
                select(FraudScanAttempt.id)
                .join(FraudJob, FraudJob.id == FraudScanAttempt.job_id)
                .where(
                    FraudScanAttempt.cleanup_after <= datetime.now(UTC),
                    attempt_is_inactive,
                    ~published_report.exists(),
                )
                .order_by(FraudScanAttempt.cleanup_after, FraudScanAttempt.id)
                .limit(10)
            )
        )

    async def finish_evidence_cleanup(self, attempt_id: str, *, complete: bool) -> None:
        if complete:
            statement = delete(FraudScanAttempt).where(FraudScanAttempt.id == attempt_id)
            await self._session.execute(statement)
        else:
            await self._session.execute(
                update(FraudScanAttempt)
                .where(FraudScanAttempt.id == attempt_id)
                .values(cleanup_after=datetime.now(UTC) + timedelta(minutes=2))
            )
        await self._session.commit()

    async def fail(self, job_id: str, run_id: str, detail: str) -> None:
        await self._session.execute(
            update(FraudJob)
            .where(
                FraudJob.id == job_id,
                _ACTIVE,
                (FraudJob.hatchet_run_id == run_id) | FraudJob.hatchet_run_id.is_(None),
            )
            .values(status="failed", error=detail)
        )
        await self._session.commit()

    async def cancel(self, job_id: str, account_id: str | None) -> FraudJob | None:
        job = await self._session.scalar(
            update(FraudJob)
            .where(FraudJob.id == job_id, FraudJob.account_id == account_id, _ACTIVE)
            .values(status="cancelled")
            .returning(FraudJob)
        )
        await self._session.commit()
        return job or await self.get(job_id, account_id)

    async def expire(self) -> None:
        now = datetime.now(UTC)
        cutoff = now - timedelta(minutes=JOB_TIMEOUT_MINUTES)
        await self._session.execute(
            update(FraudJob)
            .where(_ACTIVE, or_(FraudJob.created_at < cutoff, _upload_expired(now)))
            .values(status="failed", error="The scan expired before it could finish.")
        )
        await self._session.commit()

    async def pending_dispatch(self) -> list[FraudJob]:
        return list(
            await self._session.scalars(
                select(FraudJob)
                .where(
                    FraudJob.status == "queued",
                    FraudJob.upload_finished,
                    FraudJob.hatchet_run_id.is_(None),
                )
                .order_by(FraudJob.created_at)
                .limit(10)
            )
        )

    async def pending_cleanup(self) -> list[FraudJob]:
        return list(
            await self._session.scalars(
                select(FraudJob)
                .where(
                    ~_ACTIVE,
                    FraudJob.input_data.is_not(None),
                    or_(FraudJob.upload_finished, _upload_expired(datetime.now(UTC))),
                )
                .order_by(FraudJob.created_at)
                .limit(20)
            )
        )

    async def clear_input(self, job_id: str) -> None:
        await self._session.execute(
            update(FraudJob).where(FraudJob.id == job_id, ~_ACTIVE).values(input_data=None)
        )
        await self._session.commit()
