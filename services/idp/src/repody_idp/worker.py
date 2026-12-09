"""Hatchet worker for the stateless IDP extraction pool (``pool=idp``, ADR 014, ADR 015)."""

from collections.abc import AsyncGenerator
from datetime import timedelta

import structlog
from hatchet_sdk import (
    ConcurrencyStrategy,
    Context,
    DesiredWorkerLabel,
    Hatchet,
    NonRetryableError,
    RateLimit,
    Standalone,
    WorkerLabel,
)

from repody_common.contracts import (
    IDP_EXTRACT_DOCUMENT_TASK,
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
from repody_idp.extraction.errors import (
    ModelRequestError,
    PermanentExtractionError,
    UnreadableDocumentError,
)
from repody_idp.infra.storage import get_s3_storage
from repody_idp.settings import IdpWorkerSettings, get_settings

log = structlog.get_logger(__name__)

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


def _idp_concurrency(settings: IdpWorkerSettings) -> list[ConcurrencyStrategy]:
    return [
        ConcurrencyStrategy(
            expression=_IDP_GROUP,
            max_runs=settings.runs_in_progress_per_client,
            strategy="GROUP_ROUND_ROBIN",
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
            duration="MINUTE",
        )
    ]


class DocumentRefusedError(NonRetryableError):
    """The document was refused before any page reached the model; Core charges nothing for it.

    Core recognises it by its type name, ``IDP_DOCUMENT_REFUSED_ERROR``.
    """


async def _run_extraction(input: IdpExtractDocumentInput) -> IdpExtractDocumentOutput:
    try:
        return await extract_source_document(input, storage=get_s3_storage())
    except UnreadableDocumentError as exc:
        raise DocumentRefusedError(exc.detail) from exc
    except PermanentExtractionError as exc:
        # Not the client's file (that is UnreadableDocumentError): ours to fix, so it goes to
        # Bugsink. Hatchet logs a non-retryable failure at info only.
        log.exception("extraction_failed_permanently", detail=exc.detail)
        raise NonRetryableError(exc.detail) from exc
    except _PERMANENT_STORAGE_ERRORS as exc:
        raise DocumentRefusedError(str(exc)) from exc
    except ModelRequestError as exc:
        if exc.non_retryable:
            # The model refused the request itself (a 4xx): a configuration or contract fault.
            log.exception("model_request_refused", detail=exc.detail)
            raise NonRetryableError(exc.detail) from exc
        raise


def build_idp_workflow(
    hatchet_client: Hatchet, settings: IdpWorkerSettings
) -> Standalone[IdpExtractDocumentInput, IdpExtractDocumentOutput]:
    """Register ``idp.extract_document.v1`` (one document; ``page_limit`` caps the pages read)."""

    @hatchet_client.task(
        name=IDP_EXTRACT_DOCUMENT_TASK,
        input_validator=IdpExtractDocumentInput,
        execution_timeout=timedelta(minutes=settings.run_timeout_minutes),
        schedule_timeout=timedelta(minutes=settings.queue_timeout_minutes),
        retries=3,
        backoff_factor=3.0,
        backoff_max=timedelta(seconds=60),
        desired_worker_labels=_IDP_POOL,
        concurrency=_idp_concurrency(settings),
        rate_limits=_idp_rate_limits(settings),
    )
    async def extract_document(
        input: IdpExtractDocumentInput, _ctx: Context
    ) -> IdpExtractDocumentOutput:
        return await _run_extraction(input)

    return extract_document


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
    client = Hatchet()
    worker = client.worker(
        "repody-idp-worker",
        slots=settings.worker_concurrency,
        labels=[WorkerLabel(key="pool", value="idp")],
        workflows=[build_idp_workflow(client, settings)],
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
