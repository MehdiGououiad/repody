"""SQLAlchemy 2.1 async repository implementing ``CoreStore``."""

from sqlalchemy.ext.asyncio import AsyncSession

from repody_core.infra.repos.approvals import ApprovalsRepoMixin
from repody_core.infra.repos.cases import CasesRepoMixin
from repody_core.infra.repos.credits import CreditsRepoMixin
from repody_core.infra.repos.pipelines import PipelinesRepoMixin
from repody_core.infra.repos.workflows import WorkflowsRepoMixin


class SqlCoreStore(
    CasesRepoMixin, PipelinesRepoMixin, ApprovalsRepoMixin, WorkflowsRepoMixin, CreditsRepoMixin
):
    """Postgres-backed ``CoreStore`` composed from aggregate repository mixins."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
