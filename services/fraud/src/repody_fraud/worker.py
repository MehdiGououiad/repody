"""Hatchet workers for the shared Fraud Shield pool."""

from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import Any

from hatchet_sdk import Context, DesiredWorkerLabel, Hatchet
from hatchet_sdk.runnables.workflow import BaseWorkflow, Standalone

from repody_common.contracts import (
    FraudPostVerifyInput,
    FraudPostVerifyOutput,
    FraudPreCheckInput,
    FraudPreCheckOutput,
)
from repody_fraud.api.deps import (
    get_genai_detector,
    get_tampering_detector,
    init_model_detectors,
    reset_model_detectors,
)
from repody_fraud.app.service import FraudService
from repody_fraud.infra import db
from repody_fraud.infra.explainer import build_explainer
from repody_fraud.infra.model_registry import reset_model_registry
from repody_fraud.infra.queue import FRAUD_POST_VERIFY_TASK, FRAUD_PRE_CHECK_TASK, hatchet
from repody_fraud.infra.repository import SqlFraudStore
from repody_fraud.infra.storage import get_s3_storage
from repody_fraud.settings import get_settings


def _build_worker_service(session: Any) -> FraudService:
    settings = get_settings()
    return FraudService(
        store=SqlFraudStore(session),
        storage=get_s3_storage(),
        tampering_detector=get_tampering_detector(),
        genai_detector=get_genai_detector(),
        explainer=build_explainer(),
        trust_store_pem_path=settings.trust_store_pem_path,
        enable_ocr_diff=settings.enable_ocr_diff,
    )


def build_pre_check_workflow(
    client: Hatchet,
) -> Standalone[FraudPreCheckInput, FraudPreCheckOutput]:
    """Register ``fraud.pre_check`` for the CPU worker."""

    @client.task(
        name=FRAUD_PRE_CHECK_TASK,
        input_validator=FraudPreCheckInput,
        execution_timeout=timedelta(minutes=5),
        retries=2,
        desired_worker_labels=[
            DesiredWorkerLabel(key="pool", value="fraud", required=True),
            DesiredWorkerLabel(key="accelerator", value="cpu", required=True),
        ],
    )
    async def pre_check(input: FraudPreCheckInput, _ctx: Context) -> FraudPreCheckOutput:
        async with db.get_session_factory()() as session:
            service = _build_worker_service(session)
            return await service.run_pre_check(input)

    return pre_check


def build_post_verify_workflow(
    client: Hatchet,
) -> Standalone[FraudPostVerifyInput, FraudPostVerifyOutput]:
    """Register ``fraud.post_verify`` with a preference for GPU workers."""

    @client.task(
        name=FRAUD_POST_VERIFY_TASK,
        input_validator=FraudPostVerifyInput,
        execution_timeout=timedelta(minutes=10),
        retries=2,
        desired_worker_labels=[
            DesiredWorkerLabel(key="pool", value="fraud", required=True),
            DesiredWorkerLabel(key="accelerator", value="gpu", required=False, weight=100),
        ],
    )
    async def post_verify(input: FraudPostVerifyInput, _ctx: Context) -> FraudPostVerifyOutput:
        async with db.get_session_factory()() as session:
            service = _build_worker_service(session)
            return await service.run_post_verify(input)

    return post_verify


async def lifespan() -> AsyncGenerator[None]:
    """Initialize configured models and release worker resources at shutdown."""
    if get_settings().model_manifest_path:
        init_model_detectors()
    try:
        yield
    finally:
        reset_model_detectors()
        reset_model_registry()
        await db.get_engine().dispose()


def main() -> None:
    """Start the configured Fraud Shield Hatchet worker."""
    settings = get_settings()
    client = hatchet()
    pool = settings.worker_pool.strip().lower()

    post_verify = build_post_verify_workflow(client)
    if pool == "fraud-gpu":
        workflows: list[BaseWorkflow[Any]] = [post_verify]
        accelerator = "gpu"
        name = "repody-fraud-gpu-worker"
    else:
        workflows = [build_pre_check_workflow(client), post_verify]
        accelerator = "cpu"
        name = "repody-fraud-cpu-worker" if pool == "fraud-cpu" else "repody-fraud-worker"

    worker = client.worker(
        name,
        slots=settings.worker_concurrency,
        labels={"pool": "fraud", "accelerator": accelerator},
        workflows=workflows,
        lifespan=lifespan,
    )
    worker.start()


if __name__ == "__main__":
    main()
