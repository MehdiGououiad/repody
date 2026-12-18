"""Cases and artifacts repository mixin."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, and_, delete, func, or_, select, true, tuple_, update
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, undefer

from repody_common.ids import new_id
from repody_common.storage_keys import case_file_prefixes
from repody_core.domain.case_contents import HeadlineValue, search_terms
from repody_core.domain.errors import CommitUnconfirmedError, ConflictError, NotFoundError
from repody_core.domain.review_reasons import ReviewReason, waiting_reasons
from repody_core.domain.submission import SubmissionIdentity
from repody_core.infra.models import (
    ApprovalTask,
    Artifact,
    Case,
    CreditEntry,
    CreditReservation,
    DeletedCase,
    PipelineRun,
    PipelineStageResult,
)
from repody_core.infra.repos.audit import AuditRepo
from repody_core.schemas.approvals import ApprovalStatus
from repody_core.schemas.cases import (
    ArtifactCreate,
    ArtifactResponse,
    CaseListResponse,
    CaseResponse,
    CaseStatus,
    CaseSummaryOut,
    CaseValues,
    CreateCaseRequest,
    SimilarCase,
)


class CasesRepo:
    def __init__(self, session: AsyncSession, audit: AuditRepo) -> None:
        self._session = session
        self._audit = audit

    async def find_case_submission(
        self, *, account: str | None, actor_sub: str, submission: SubmissionIdentity
    ) -> CaseResponse | None:
        case = await self._session.scalar(
            select(Case)
            .options(selectinload(Case.artifacts))
            .where(
                Case.account_id == account,
                Case.created_by == actor_sub,
                Case.submission_key == submission.key,
            )
        )
        if case is None:
            return None
        submission.verify_retry(case.request_sha256)
        return CaseResponse.model_validate(case)

    async def create_case(
        self,
        *,
        case_id: str,
        actor_sub: str,
        request: CreateCaseRequest,
        submission: SubmissionIdentity | None = None,
        commit: bool = True,
        record_audit: bool = True,
    ) -> CaseResponse:
        now = datetime.now(UTC)
        case = Case(
            id=case_id,
            account_id=request.account_id,
            submission_key=submission.key if submission else None,
            request_sha256=submission.request_sha256 if submission else None,
            external_ref=request.external_ref,
            input_payload=request.input_payload,
            status="open",
            created_by=actor_sub,
            created_at=now,
            updated_at=now,
            artifacts=[
                Artifact(
                    id=new_id("art"),
                    case_id=case_id,
                    module=item.module,
                    kind=item.kind,
                    storage_key=item.storage_key,
                    bucket=item.bucket,
                    sha256=item.sha256,
                    mime_type=item.mime_type,
                    byte_size=item.byte_size,
                    position=pos,
                    source_artifact_id=item.source_artifact_id,
                    page=item.page,
                    page_count=item.page_count,
                    created_at=now,
                )
                for pos, item in enumerate(request.artifacts)
            ],
        )
        self._session.add(case)
        # Resolve concurrent submissions before taking the tenant audit lock.
        try:
            await self._session.flush()
        except IntegrityError:
            await self._session.rollback()
            if submission is not None:
                existing = await self.find_case_submission(
                    account=request.account_id, actor_sub=actor_sub, submission=submission
                )
                if existing is not None:
                    return existing
            raise
        if record_audit:
            await self._audit.append(
                actor_sub=actor_sub,
                account_id=request.account_id,
                module="core",
                action="case.created",
                resource_id=case_id,
                detail={"artifact_count": len(request.artifacts)},
            )
        response = CaseResponse.model_validate(case)
        if commit:
            await self._session.flush()
            try:
                await self._session.commit()
            except Exception as exc:
                raise CommitUnconfirmedError from exc
        return response

    async def get_case(self, case_id: str, *, account: str | None) -> CaseResponse | None:
        stmt = select(Case).options(selectinload(Case.artifacts)).where(Case.id == case_id)
        if account is not None:
            stmt = stmt.where(Case.account_id == account)
        case = await self._session.scalar(stmt)
        if case is None:
            return None
        response = CaseResponse.model_validate(case)
        if case.status in ("waiting_maker", "waiting_checker", "returned_to_maker"):
            response.waiting_for = (await self._waiting_for([case_id])).get(case_id, [])
        return response

    async def similar_cases(
        self, case_id: str, *, account: str | None, limit: int
    ) -> list[SimilarCase]:
        """Other cases of the same account with a file of this one, or a document that says the
        same, newest first."""
        this = select(Case).options(undefer(Case.document_keys)).where(Case.id == case_id)
        if account is not None:
            this = this.where(Case.account_id == account)
        case = await self._session.scalar(this)
        if case is None:
            raise NotFoundError(f"Case {case_id} was not found.")

        def documents(of_case: Any) -> Select[str]:
            return select(Artifact.sha256).where(
                Artifact.case_id == of_case,
                Artifact.kind == "source_document",
                Artifact.superseded_by.is_(None),
            )

        same_file = documents(Case.id).where(Artifact.sha256.in_(documents(case_id))).exists()
        rows = await self._session.execute(
            select(Case, same_file.label("same_file"))
            .where(
                Case.id != case_id,
                Case.account_id.is_not_distinct_from(case.account_id),
                or_(same_file, Case.document_keys.overlap(case.document_keys)),
            )
            .order_by(Case.created_at.desc(), Case.id.desc())
            .limit(limit)
        )
        return [
            SimilarCase(
                id=other.id,
                external_ref=other.external_ref,
                created_at=other.created_at,
                same_file=found,
            )
            for other, found in rows
        ]

    async def delete_case(self, case_id: str, *, account: str | None, actor_sub: str) -> None:
        """Delete a case with everything recorded on it. The audit trail and the credit ledger stay;
        ``deleted_cases`` holds what the worker still has to stop and remove."""
        # Runs before the case: the order every status write locks them in.
        runs = (
            await self._session.execute(
                select(PipelineRun.hatchet_run_id, PipelineRun.pending_cancellations)
                .where(PipelineRun.case_id == case_id)
                .where(PipelineRun.account_id == account if account is not None else true())
                .where(
                    or_(
                        PipelineRun.finished_at.is_(None),
                        PipelineRun.pending_cancellations.is_not(None),
                    )
                )
                .order_by(PipelineRun.id)
                .with_for_update()
            )
        ).all()
        started_holds = (
            await self._session.scalars(
                select(CreditReservation)
                .join(PipelineRun, PipelineRun.id == CreditReservation.pipeline_id)
                .where(PipelineRun.case_id == case_id, CreditReservation.started.is_(True))
                .order_by(CreditReservation.pipeline_id, CreditReservation.stage_index)
                .with_for_update(of=CreditReservation)
            )
        ).all()
        stmt = (
            select(Case)
            .options(selectinload(Case.artifacts))
            .where(Case.id == case_id)
            .with_for_update(of=Case)
            .execution_options(populate_existing=True)
        )
        if account is not None:
            stmt = stmt.where(Case.account_id == account)
        case = await self._session.scalar(stmt)
        if case is None:
            raise NotFoundError(f"Case {case_id} was not found.")
        now = datetime.now(UTC)
        # Settle started extraction holds before CASCADE deletes credit_reservations (CORE-03).
        for hold in started_holds:
            await self._session.execute(
                insert(CreditEntry)
                .values(
                    id=new_id("cr"),
                    account_id=hold.account_id,
                    kind="extraction",
                    amount=-hold.amount,
                    pipeline_id=hold.pipeline_id,
                    stage_index=hold.stage_index,
                    actor_sub=actor_sub,
                    note="Settled on case deletion during active extraction",
                    created_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[CreditEntry.pipeline_id, CreditEntry.stage_index]
                )
            )
        sources = [a for a in case.artifacts if a.kind == "source_document"]
        prefixes = case_file_prefixes(case_id, [a.id for a in sources])
        self._session.add(
            DeletedCase(
                case_id=case_id,
                account_id=case.account_id,
                file_prefixes=prefixes,
                # What a module stored before its files were grouped by document.
                other_files=[
                    {"bucket": a.bucket, "key": a.storage_key}
                    for a in case.artifacts
                    if a.source_artifact_id and not a.storage_key.startswith(tuple(prefixes))
                ],
                hatchet_run_ids=sorted(
                    {key for run_id, late in runs for key in (run_id, *(late or [])) if key}
                ),
                deleted_at=now,
            )
        )
        account_id, documents = case.account_id, [a.sha256 for a in sources]
        await self._session.execute(delete(Case).where(Case.id == case_id))
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=account_id,
            module="core",
            action="case.deleted",
            resource_id=case_id,
            detail={"document_sha256": documents},
        )
        await self._session.commit()

    async def claim_deleted_cases(self, limit: int) -> list[DeletedCase]:
        """The deleted cases to clean up, the longest waiting first."""
        rows = (
            await self._session.scalars(
                select(DeletedCase)
                .order_by(DeletedCase.last_attempt_at.asc().nulls_first(), DeletedCase.deleted_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for row in rows:
            row.last_attempt_at = datetime.now(UTC)
        await self._session.commit()
        return list(rows)

    async def record_runs_stopped(self, case_id: str) -> None:
        """Note when the last run of a deleted case was first seen to be over."""
        await self._session.execute(
            update(DeletedCase)
            .where(DeletedCase.case_id == case_id, DeletedCase.runs_stopped_at.is_(None))
            .values(runs_stopped_at=datetime.now(UTC))
        )
        await self._session.commit()

    async def finish_deleted_case(self, case_id: str, *, files: int) -> None:
        """Record that the files are gone, and forget the case."""
        row = await self._session.get(DeletedCase, case_id, with_for_update=True)
        if row is None:
            return
        await self._audit.append(
            actor_sub="system",
            account_id=row.account_id,
            module="core",
            action="case.files_deleted",
            resource_id=case_id,
            detail={"file_count": files},
        )
        await self._session.delete(row)
        await self._session.commit()

    async def change_documents(
        self,
        case_id: str,
        *,
        actor_sub: str,
        replacements: dict[str, ArtifactCreate],
        added: list[ArtifactCreate],
    ) -> tuple[dict[str, str], list[str]]:
        """Put a document in the place of each one named, and ``added`` after them all.

        Returns the new id of each one replaced and of each one added. The caller commits.
        """
        # The case before the audit trail: the order every status write locks them in.
        case = await self._session.scalar(select(Case).where(Case.id == case_id).with_for_update())
        if case is None:
            raise NotFoundError(f"Case {case_id} was not found.")
        replaced: dict[str, str] = {}
        for artifact in await self._session.scalars(
            select(Artifact)
            .where(Artifact.case_id == case_id, Artifact.id.in_(replacements))
            .execution_options(populate_existing=True)
        ):
            if artifact.superseded_by is not None:
                raise ConflictError("This document was already replaced.", code="newer_run")
            replaced[artifact.id] = artifact.superseded_by = self._add_document(
                case_id, replacements[artifact.id], position=artifact.position
            )
        last = await self._session.scalar(
            select(func.max(Artifact.position)).where(Artifact.case_id == case_id)
        )
        new = [
            self._add_document(case_id, item, position=position)
            for position, item in enumerate(added, start=0 if last is None else last + 1)
        ]
        await self._session.flush()
        self._session.expire(case, ["artifacts"])
        for action, items, detail in (
            ("case.documents_replaced", [*replacements.values()], {"replaced": sorted(replaced)}),
            ("case.documents_added", added, {"added": new}),
        ):
            if items:
                await self._audit.append(
                    actor_sub=actor_sub,
                    account_id=case.account_id,
                    module="core",
                    action=action,
                    resource_id=case_id,
                    detail={"document_sha256": [item.sha256 for item in items], **detail},
                )
        return replaced, new

    def _add_document(self, case_id: str, item: ArtifactCreate, *, position: int) -> str:
        document_id = new_id("art")
        self._session.add(
            Artifact(
                id=document_id,
                case_id=case_id,
                module=item.module,
                kind=item.kind,
                storage_key=item.storage_key,
                bucket=item.bucket,
                sha256=item.sha256,
                mime_type=item.mime_type,
                byte_size=item.byte_size,
                position=position,
                page_count=item.page_count,
                created_at=datetime.now(UTC),
            )
        )
        return document_id

    async def get_artifact(
        self,
        case_id: str,
        artifact_id: str,
        *,
        account: str | None,
    ) -> ArtifactResponse | None:
        stmt = select(Artifact).where(Artifact.id == artifact_id, Artifact.case_id == case_id)
        if account is not None:
            stmt = stmt.join(Case, Case.id == Artifact.case_id).where(Case.account_id == account)
        artifact = await self._session.scalar(stmt)
        return ArtifactResponse.model_validate(artifact) if artifact else None

    async def list_cases(
        self,
        *,
        account: str | None,
        statuses: Sequence[CaseStatus] = (),
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> CaseListResponse:
        filters = _case_filters(account, statuses, q)
        total = int((await self._session.scalar(select(func.count(Case.id)).where(*filters))) or 0)
        if total == 0:
            return CaseListResponse(items=[], total=0)

        cases = list(
            await self._session.scalars(
                select(Case)
                .where(*filters)
                .order_by(Case.created_at.desc(), Case.id.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        if not cases:
            return CaseListResponse(items=[], total=total)

        case_ids = [case.id for case in cases]
        art_rows = (
            await self._session.execute(
                select(Artifact.case_id, func.count(Artifact.id))
                .where(Artifact.case_id.in_(case_ids))
                .group_by(Artifact.case_id)
            )
        ).all()
        artifact_counts = {cid: int(cnt) for cid, cnt in art_rows}

        ranked = (
            select(
                ApprovalTask.case_id.label("case_id"),
                ApprovalTask.id.label("approval_id"),
                ApprovalTask.status.label("approval_status"),
                func.row_number()
                .over(
                    partition_by=ApprovalTask.case_id,
                    order_by=(ApprovalTask.created_at.desc(), ApprovalTask.id.desc()),
                )
                .label("rn"),
            )
            .where(ApprovalTask.case_id.in_(case_ids))
            .subquery()
        )
        latest_rows = (
            await self._session.execute(
                select(ranked.c.case_id, ranked.c.approval_id, ranked.c.approval_status).where(
                    ranked.c.rn == 1
                )
            )
        ).all()
        latest_approvals: dict[str, tuple[str, ApprovalStatus]] = {
            cid: (aid, astatus) for cid, aid, astatus in latest_rows
        }

        waiting = await self._waiting_for(
            [case.id for case in cases if case.status == "waiting_maker"]
        )

        items = [
            CaseSummaryOut(
                id=case.id,
                account_id=case.account_id,
                external_ref=case.external_ref,
                status=case.status,
                headline=[HeadlineValue.model_validate(item) for item in case.headline],
                created_by=case.created_by,
                created_at=case.created_at,
                updated_at=case.updated_at,
                artifact_count=artifact_counts.get(case.id, 0),
                approval_id=latest_approvals[case.id][0] if case.id in latest_approvals else None,
                approval_status=(
                    latest_approvals[case.id][1] if case.id in latest_approvals else None
                ),
                waiting_for=waiting.get(case.id, []),
            )
            for case in cases
        ]
        return CaseListResponse(items=items, total=total)

    async def _waiting_for(self, case_ids: Sequence[str]) -> dict[str, list[ReviewReason]]:
        """Why each of these cases waits: the steps of its run since a person last approved one."""
        if not case_ids:
            return {}
        runs = (
            select(PipelineRun.id, PipelineRun.case_id)
            .where(PipelineRun.case_id.in_(case_ids), PipelineRun.status == "waiting_approval")
            .ext(distinct_on(PipelineRun.case_id))
            .order_by(PipelineRun.case_id, PipelineRun.created_at.desc(), PipelineRun.id.desc())
            .subquery()
        )
        approved = (
            select(
                ApprovalTask.case_id, func.max(ApprovalTask.checker_decided_at).label("decided_at")
            )
            .where(ApprovalTask.case_id.in_(case_ids), ApprovalTask.status == "approved")
            .group_by(ApprovalTask.case_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(
                runs.c.case_id, PipelineStageResult.requires_four_eyes, PipelineStageResult.output
            )
            .select_from(runs)
            .outerjoin(approved, approved.c.case_id == runs.c.case_id)
            .outerjoin(
                PipelineStageResult,
                and_(
                    PipelineStageResult.pipeline_run_id == runs.c.id,
                    or_(
                        approved.c.decided_at.is_(None),
                        PipelineStageResult.created_at > approved.c.decided_at,
                    ),
                ),
            )
            .order_by(PipelineStageResult.stage_index)
        )
        stages: dict[str, list[tuple[bool, dict[str, Any]]]] = {}
        for case_id, asked, output in rows:
            stages.setdefault(case_id, []).append((bool(asked), output or {}))
        return {case_id: waiting_reasons(steps) for case_id, steps in stages.items()}

    async def case_values(
        self,
        *,
        account: str | None,
        statuses: Sequence[CaseStatus],
        q: str | None,
        after: tuple[datetime, str] | None,
        limit: int,
    ) -> list[CaseValues]:
        """The cases of a list with all their values, newest first, from below ``after``."""
        stmt = select(Case).options(undefer(Case.extracted))
        if after is not None:
            stmt = stmt.where(tuple_(Case.created_at, Case.id) < after)
        cases = await self._session.scalars(
            stmt.where(*_case_filters(account, statuses, q))
            .order_by(Case.created_at.desc(), Case.id.desc())
            .limit(limit)
        )
        return [CaseValues.model_validate(case) for case in cases]

    async def record_case_export(self, *, account: str | None, actor_sub: str, cases: int) -> None:
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=account,
            module="core",
            action="case.exported",
            resource_id=account or "all",
            detail={"cases": cases},
        )
        await self._session.commit()


def _case_filters(account: str | None, statuses: Sequence[CaseStatus], q: str | None) -> list[Any]:
    filters: list[Any] = []
    if account is not None:
        filters.append(Case.account_id == account)
    if statuses:
        filters.append(Case.status.in_(statuses))
    if q:
        filters.append(
            or_(
                Case.external_ref.icontains(q, autoescape=True),
                Case.id.icontains(q, autoescape=True),
                *(Case.search_text.contains(term, autoescape=True) for term in search_terms(q)),
            )
        )
    return filters
