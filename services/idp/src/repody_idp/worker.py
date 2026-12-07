"""Hatchet worker for the stateless IDP extraction pool (``pool=idp``, ADR 014, ADR 015)."""

from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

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
from hatchet_sdk.runnables.workflow import BaseWorkflow, Standalone

from repody_common.contracts import (
    IdpCappedExtractDocumentInput,
    IdpExtractDocumentInput,
    IdpExtractDocumentOutput,
)
from repody_common.observability import setup_observability
from repody_common.storage import (
    ObjectAccessDeniedError,
    ObjectBucketNotAllowedError,
    ObjectNotFoundError,
    ObjectTooLargeError,
)
from repody_idp.app.extract_document import extract_source_document
from repody_idp.extraction import client as inference_client
from repody_idp.extraction.errors import ModelRequestError, PermanentExtractionError
from repody_idp.infra.queue import IDP_CAPPED_EXTRACT_TASK, IDP_EXTRACT_DOCUMENT_TASK, hatchet
from repody_idp.infra.storage import get_s3_storage
from repody_idp.settings import IdpWorkerSettings, get_settings

_IDP_POOL = [DesiredWorkerLabel(key="pool", value="idp", required=True)]
_IDP_GROUP = (
    "has(input.account_id) && input.account_id != null && input.account_id != '' "
    "? 'repody-idp:account:' + input.account_id : 'repody-idp:core'"
)
_PERMANENT_STORAGE_ERRORS = (
    ObjectNotFoundError,
    ObjectAccessDeniedError,
    ObjectTooLargeError,
    ObjectBucketNotAllowedError,
)


def _idp_concurrency(settings: IdpWorkerSettings) -> list[ConcurrencyExpression]:
    return [
        ConcurrencyExpression(
            expression=_IDP_GROUP,
            max_runs=settings.runs_in_progress_per_client,
            limit_strategy=ConcurrencyLimitStrategy.GROUP_ROUND_ROBIN,
            name="repody-idp-per-client",
            is_tenant_scoped=True,
        )
    ]


def _idp_rate_limits(settings: IdpWorkerSettings) -> list[RateLimit] | None:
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


async def _run_extraction(input: IdpExtractDocumentInput) -> IdpExtractDocumentOutput:
    try:
        return await extract_source_document(input, storage=get_s3_storage())
    except PermanentExtractionError as exc:
        raise NonRetryableException(exc.detail) from exc
    except _PERMANENT_STORAGE_ERRORS as exc:
        raise NonRetryableException(str(exc)) from exc
    except ModelRequestError as exc:
        if exc.non_retryable:
            raise NonRetryableException(exc.detail) from exc
        raise


def build_idp_workflows(
    hatchet_client: Hatchet, settings: IdpWorkerSettings
) -> tuple[
    Standalone[IdpExtractDocumentInput, IdpExtractDocumentOutput],
    Standalone[IdpCappedExtractDocumentInput, IdpExtractDocumentOutput],
]:
    """Register ``idp.extract_document.v1`` and credit-capped ``idp.extract_document.v2``."""
    common_options: dict[str, Any] = {
        "execution_timeout": timedelta(minutes=settings.run_timeout_minutes),
        "schedule_timeout": timedelta(minutes=settings.queue_timeout_minutes),
        "retries": 3,
        "backoff_factor": 3.0,
        "backoff_max_seconds": 60,
        "desired_worker_labels": _IDP_POOL,
        "concurrency": _idp_concurrency(settings),
        "rate_limits": _idp_rate_limits(settings),
    }

    @hatchet_client.task(
        name=IDP_EXTRACT_DOCUMENT_TASK,
        input_validator=IdpExtractDocumentInput,
        **common_options,
    )
    async def extract_document(
        input: IdpExtractDocumentInput, _ctx: Context
    ) -> IdpExtractDocumentOutput:
        return await _run_extraction(input)

    @hatchet_client.task(
        name=IDP_CAPPED_EXTRACT_TASK,
        input_validator=IdpCappedExtractDocumentInput,
        **common_options,
    )
    async def extract_capped_document(
        input: IdpCappedExtractDocumentInput, _ctx: Context
    ) -> IdpExtractDocumentOutput:
        return await _run_extraction(input)

    return extract_document, extract_capped_document


async def lifespan() -> AsyncGenerator[None]:
    """Ensure the IDP report bucket exists on startup and close HTTP pools on shutdown."""
    await get_s3_storage().ensure_bucket()
    try:
        yield
    finally:
        await inference_client.close()


def main() -> None:
    """Start the stateless ``pool=idp`` Hatchet worker."""
    settings = get_settings()
    setup_observability(
        settings.deployment_environment,
        log_json=settings.log_json,
        debug=settings.debug,
        quiet_health_paths=(),
    )
    hatchet_client = hatchet()
    workflows: list[BaseWorkflow[Any]] = list(build_idp_workflows(hatchet_client, settings))
    worker = hatchet_client.worker(
        "repody-idp-worker",
        slots=settings.worker_concurrency,
        labels={"pool": "idp"},
        workflows=workflows,
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
