"""Cases and artifacts repository mixin."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from repody_common.ids import new_id
from repody_core.infra.models import ApprovalTask, Artifact, Case
from repody_core.infra.repos.audit import AuditRepo
from repody_core.schemas.approvals import ApprovalStatus
from repody_core.schemas.cases import (
    ArtifactResponse,
    CaseListResponse,
    CaseResponse,
    CaseStatus,
    CaseSummaryOut,
    CreateCaseRequest,
    FileReuse,
)


class CasesRepo:
    def __init__(self, session: AsyncSession, audit: AuditRepo) -> None:
        self._session = session
        self._audit = audit

    async def create_case(
        self,
        *,
        case_id: str,
        actor_sub: str,
        request: CreateCaseRequest,
        commit: bool = True,
        record_audit: bool = True,
    ) -> CaseResponse:
        now = datetime.now(UTC)
        case = Case(
            id=case_id,
            account_id=request.account_id,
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
                    created_at=now,
                )
                for pos, item in enumerate(request.artifacts)
            ],
        )
        self._session.add(case)
        if record_audit:
            await self._audit.append(
                actor_sub=actor_sub,
                account_id=request.account_id,
                module="core",
                action="case.created",
                resource_id=case_id,
                detail={"artifact_count": len(request.artifacts)},
            )
        if commit:
            await self._session.commit()
        else:
            await self._session.flush()
        return CaseResponse.model_validate(case)

    async def get_case(self, case_id: str, *, account: str | None) -> CaseResponse | None:
        stmt = select(Case).options(selectinload(Case.artifacts)).where(Case.id == case_id)
        if account is not None:
            stmt = stmt.where(Case.account_id == account)
        case = await self._session.scalar(stmt)
        return CaseResponse.model_validate(case) if case else None

    async def find_reused_source_files(
        self, case_id: str, *, account_id: str | None, max_cases: int = 10
    ) -> list[FileReuse]:
        """This case's source files that other cases of ``account_id`` hold too, newest first."""
        other_file = aliased(Artifact)
        other_case = aliased(Case)
        rows = await self._session.execute(
            select(Artifact.id, Artifact.storage_key, other_file.case_id)
            .join(
                other_file,
                and_(
                    other_file.sha256 == Artifact.sha256,
                    other_file.case_id != Artifact.case_id,
                    other_file.kind == "source_document",
                ),
            )
            .join(other_case, other_case.id == other_file.case_id)
            .where(
                Artifact.case_id == case_id,
                Artifact.kind == "source_document",
                # The analysed case's account, whoever reads it: never a match across tenants.
                other_case.account_id.is_not_distinct_from(account_id),
            )
            .order_by(Artifact.position, other_case.created_at.desc(), other_case.id)
        )
        reused: dict[str, FileReuse] = {}
        for artifact_id, storage_key, other_case_id in rows:
            item = reused.setdefault(
                artifact_id,
                FileReuse(
                    artifact_id=artifact_id,
                    filename=storage_key.rsplit("/", 1)[-1],
                    other_case_ids=[],
                ),
            )
            if other_case_id not in item.other_case_ids and len(item.other_case_ids) < max_cases:
                item.other_case_ids.append(other_case_id)
        return list(reused.values())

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
        status: CaseStatus | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> CaseListResponse:
        filters: list[Any] = []
        if account is not None:
            filters.append(Case.account_id == account)
        if status is not None:
            filters.append(Case.status == status)
        if q:
            filters.append(
                or_(
                    Case.external_ref.icontains(q, autoescape=True),
                    Case.id.icontains(q, autoescape=True),
                )
            )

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

        items = [
            CaseSummaryOut(
                id=case.id,
                account_id=case.account_id,
                external_ref=case.external_ref,
                status=case.status,
                created_by=case.created_by,
                created_at=case.created_at,
                updated_at=case.updated_at,
                artifact_count=artifact_counts.get(case.id, 0),
                approval_id=latest_approvals[case.id][0] if case.id in latest_approvals else None,
                approval_status=(
                    latest_approvals[case.id][1] if case.id in latest_approvals else None
                ),
            )
            for case in cases
        ]
        return CaseListResponse(items=items, total=total)
