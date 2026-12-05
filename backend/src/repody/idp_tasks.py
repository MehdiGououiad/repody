"""Hatchet policy shared by direct runs and Core-triggered IDP extraction."""

from datetime import timedelta

from hatchet_sdk import (
    ConcurrencyExpression,
    ConcurrencyLimitStrategy,
    Context,
    DesiredWorkerLabel,
    Hatchet,
    RateLimit,
    RateLimitDuration,
)
from hatchet_sdk.exceptions import NonRetryableException
from hatchet_sdk.runnables.workflow import Standalone
from repody_common.contracts import (
    IDP_CAPPED_EXTRACT_TASK,
    IDP_EXTRACT_DOCUMENT_TASK,
    IdpCappedExtractDocumentInput,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)

from repody.app.errors import AppError
from repody.app.extract_document import extract_source_document
from repody.infra.queue import QUEUE_TIMEOUT
from repody.settings import Settings

# All payload shapes must yield the same key for the same account. Inputs already queued by an
# older API lack account_id and use the existing caller grouping.
_IDP_GROUP = (
    "has(input.case) && input.case != null ? "
    "(has(input.case.account_id) && input.case.account_id != null && input.case.account_id != '' "
    "? 'repody-idp:account:' + input.case.account_id : 'repody-idp:core') : "
    "(has(input.account_id) && input.account_id != null && input.account_id != '' "
    "? 'repody-idp:account:' + input.account_id : "
    "(has(input.client_key) ? 'repody-idp:caller:' + input.client_key : 'repody-idp:core'))"
)
NON_RETRYABLE_STATUSES = frozenset({402, 403, 404, 409, 413, 422})


def idp_concurrency(settings: Settings) -> list[ConcurrencyExpression]:
    return [
        ConcurrencyExpression(
            expression=_IDP_GROUP,
            max_runs=settings.runs_in_progress_per_client,
            limit_strategy=ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN,
            name="repody-idp-per-client",
            is_tenant_scoped=True,
        )
    ]


def idp_rate_limits(settings: Settings) -> list[RateLimit] | None:
    if not settings.runs_per_minute_per_client:
        return None
    return [
        RateLimit(
            dynamic_key=_IDP_GROUP,
            units=1,
            limit=settings.runs_per_minute_per_client,
            duration=RateLimitDuration.MINUTE,
        )
    ]


def _build_extract_task[T: IdpExtractDocumentInput](
    hatchet_client: Hatchet, settings: Settings, name: str, validator: type[T]
) -> Standalone[T, IdpExtractDocumentOutput]:
    @hatchet_client.task(
        name=name,
        input_validator=validator,
        execution_timeout=timedelta(minutes=settings.run_timeout_minutes),
        schedule_timeout=QUEUE_TIMEOUT,
        retries=3,
        backoff_factor=3.0,
        backoff_max_seconds=60,
        desired_worker_labels=[DesiredWorkerLabel(key="pool", value="idp", required=True)],
        concurrency=idp_concurrency(settings),
        rate_limits=idp_rate_limits(settings),
    )
    async def extract_document(input: T, _ctx: Context) -> IdpExtractDocumentOutput:
        try:
            return await extract_source_document(input)
        except AppError as exc:
            if exc.status_code in NON_RETRYABLE_STATUSES:
                raise NonRetryableException(exc.detail) from exc
            raise

    return extract_document


def build_extract_document_tasks(
    client: Hatchet, settings: Settings
) -> tuple[
    Standalone[IdpExtractDocumentInput, IdpExtractDocumentOutput],
    Standalone[IdpCappedExtractDocumentInput, IdpExtractDocumentOutput],
]:
    """Keep the original task available during the staged worker upgrade."""
    return (
        _build_extract_task(client, settings, IDP_EXTRACT_DOCUMENT_TASK, IdpExtractDocumentInput),
        _build_extract_task(
            client, settings, IDP_CAPPED_EXTRACT_TASK, IdpCappedExtractDocumentInput
        ),
    )
