"""Postgres workflow drafts and published snapshots."""

from datetime import UTC, datetime

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repody_common.ids import new_id
from repody_core.domain.errors import ConflictError, NotFoundError
from repody_core.infra.models import Workflow, WorkflowVersion
from repody_core.infra.repos.audit import AuditRepo
from repody_core.schemas.workflows import (
    UpdateWorkflowDraft,
    WorkflowDefinition,
    WorkflowDraft,
    WorkflowResponse,
    WorkflowSummary,
    WorkflowVersionResponse,
)


def _summary(row: Workflow, *, name: str | None = None) -> WorkflowSummary:
    return WorkflowSummary(
        id=row.id,
        account_id=row.account_id,
        name=name if name is not None else row.name,
        revision=row.revision,
        published_version=row.published_version,
        updated_at=row.updated_at,
    )


def _draft(row: Workflow) -> WorkflowResponse:
    return WorkflowResponse(
        **_summary(row).model_dump(), definition=WorkflowDefinition.model_validate(row.draft)
    )


def _version(row: WorkflowVersion, *, account: str | None) -> WorkflowVersionResponse:
    return WorkflowVersionResponse(
        workflow_id=row.workflow_id,
        account_id=account,
        version=row.version,
        source_revision=row.source_revision,
        name=row.name,
        published_at=row.published_at,
        definition=WorkflowDefinition.model_validate(row.definition),
    )


class WorkflowsRepo:
    def __init__(self, session: AsyncSession, audit: AuditRepo) -> None:
        self._session = session
        self._audit = audit

    async def _find_workflow(
        self,
        workflow_id: str,
        *,
        account: str | None,
        lock: bool = False,
        include_archived: bool = False,
    ) -> Workflow:
        query = select(Workflow).where(Workflow.id == workflow_id)
        if not include_archived:
            query = query.where(Workflow.archived_at.is_(None))
        if account is not None:
            query = query.where(Workflow.account_id == account)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        row = await self._session.scalar(query)
        if row is None:
            raise NotFoundError("Workflow was not found.")
        return row

    async def _record_workflow_change(self, row: Workflow, *, action: str, actor_sub: str) -> None:
        await self._audit.append(
            actor_sub=actor_sub,
            account_id=row.account_id,
            module="core",
            action=action,
            resource_id=row.id,
            detail={"revision": row.revision, "published_version": row.published_version},
        )

    async def create_workflow(
        self, draft: WorkflowDraft, *, account: str | None, actor_sub: str
    ) -> WorkflowResponse:
        now = datetime.now(UTC)
        row = Workflow(
            id=new_id("wf"),
            account_id=account,
            name=draft.name,
            draft=draft.definition.model_dump(mode="json"),
            revision=1,
            published_version=None,
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        await self._record_workflow_change(row, action="workflow.created", actor_sub=actor_sub)
        await self._session.commit()
        return _draft(row)

    async def get_workflow(self, workflow_id: str, *, account: str | None) -> WorkflowResponse:
        return _draft(await self._find_workflow(workflow_id, account=account))

    async def list_workflows(
        self,
        *,
        account: str | None,
        limit: int,
        offset: int,
        published_only: bool = False,
        for_new_case: bool = False,
    ) -> list[WorkflowSummary]:
        query = select(Workflow).where(Workflow.archived_at.is_(None)).limit(limit).offset(offset)
        if account is not None or for_new_case:
            query = query.where(Workflow.account_id == account)
        if published_only:
            latest = (
                query.join(
                    WorkflowVersion,
                    and_(
                        WorkflowVersion.workflow_id == Workflow.id,
                        WorkflowVersion.version == Workflow.published_version,
                    ),
                )
                .add_columns(WorkflowVersion.name)
                .order_by(WorkflowVersion.published_at.desc(), Workflow.id)
            )
            return [_summary(row, name=name) for row, name in await self._session.execute(latest)]
        drafts = query.order_by(Workflow.updated_at.desc(), Workflow.id)
        return [_summary(row) for row in await self._session.scalars(drafts)]

    async def archive_workflow(
        self, workflow_id: str, *, account: str | None, actor_sub: str
    ) -> None:
        row = await self._find_workflow(workflow_id, account=account, lock=True)
        row.archived_at = row.updated_at = datetime.now(UTC)
        await self._record_workflow_change(row, action="workflow.archived", actor_sub=actor_sub)
        await self._session.commit()

    async def update_workflow(
        self, workflow_id: str, draft: UpdateWorkflowDraft, *, account: str | None, actor_sub: str
    ) -> WorkflowResponse:
        row = await self._find_workflow(workflow_id, account=account, lock=True)
        if row.revision != draft.expected_revision:
            raise ConflictError("The draft changed. Reload before saving.", code="draft_changed")
        row.name = draft.name
        row.draft = draft.definition.model_dump(mode="json")
        row.revision += 1
        row.updated_at = datetime.now(UTC)
        await self._record_workflow_change(row, action="workflow.saved", actor_sub=actor_sub)
        await self._session.commit()
        return _draft(row)

    async def publish_workflow(
        self, workflow_id: str, *, expected_revision: int, account: str | None, actor_sub: str
    ) -> WorkflowVersionResponse:
        row = await self._find_workflow(workflow_id, account=account, lock=True)
        if row.revision != expected_revision:
            raise ConflictError(
                "The draft changed. Reload before publishing.", code="draft_changed"
            )
        if row.published_version is not None:
            latest = await self._session.get_one(WorkflowVersion, (row.id, row.published_version))
            if latest.source_revision == row.revision:
                await self._session.commit()
                return _version(latest, account=row.account_id)
        published = WorkflowVersion(
            workflow_id=row.id,
            version=(row.published_version or 0) + 1,
            source_revision=row.revision,
            name=row.name,
            definition=row.draft,
            published_at=datetime.now(UTC),
        )
        self._session.add(published)
        row.published_version = published.version
        row.updated_at = published.published_at
        await self._record_workflow_change(row, action="workflow.published", actor_sub=actor_sub)
        await self._session.commit()
        return _version(published, account=row.account_id)

    async def get_workflow_version(
        self,
        workflow_id: str,
        *,
        version: int | None,
        account: str | None,
        include_archived: bool = False,
    ) -> WorkflowVersionResponse:
        row = await self._find_workflow(
            workflow_id, account=account, include_archived=include_archived
        )
        chosen = version if version is not None else row.published_version
        if chosen is None:
            raise ConflictError(
                "Publish the workflow before using it in a pipeline.", code="workflow_not_published"
            )
        snapshot = await self._session.get(WorkflowVersion, (row.id, chosen))
        if snapshot is None:
            raise NotFoundError("Workflow version was not found.")
        return _version(snapshot, account=row.account_id)
