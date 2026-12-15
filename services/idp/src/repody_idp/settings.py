"""Environment settings for the ``repody-idp`` Hatchet worker (``IDP_*``)."""

from functools import lru_cache

from pydantic import NonNegativeInt, PositiveFloat, PositiveInt, SecretStr
from pydantic_settings import SettingsConfigDict

from repody_common.storage import S3Settings


class IdpWorkerSettings(S3Settings):
    """Configuration for stateless IDP extraction workers (ADR 002)."""

    model_config = SettingsConfigDict(
        env_prefix="IDP_",
        env_file=".env",
        extra="ignore",
    )

    deployment_environment: str = "development"
    log_json: bool = False
    debug: bool = False

    # Inference (OpenAI-compatible vLLM on Modal or local llama-server)
    inference_base_url: str = "http://localhost:8081/v1"
    inference_api_key: SecretStr = SecretStr("")
    inference_model: str = "nuextract3-q8_0"
    inference_timeout_seconds: PositiveFloat = 180.0
    inference_concurrency: PositiveInt = 2
    inference_context_tokens: PositiveInt | None = None
    max_output_tokens: PositiveInt = 16384
    # Pages of a document with a table sent in one request; a longer one is read in parts.
    pages_per_call: PositiveInt = 4

    # Quality & safety bounds
    max_upload_bytes: PositiveInt = 25 * 1024 * 1024
    max_pages_per_document: PositiveInt = 99
    # The check of each value against the printed text. OCR reads the pages that have none, one page
    # at a time for the whole worker. Past these bounds the values are reported as not checked.
    ocr_threads: PositiveInt = 2
    ocr_max_pages: PositiveInt = 20
    check_wait_seconds: PositiveFloat = 100.0  # after the model has answered

    # Hatchet worker
    worker_concurrency: PositiveInt = 4
    runs_in_progress_per_client: PositiveInt = 2
    runs_per_minute_per_client: NonNegativeInt = 0
    run_timeout_minutes: PositiveInt = 5
    queue_timeout_minutes: PositiveInt = 60


@lru_cache
def get_settings() -> IdpWorkerSettings:
    """Return cached IDP worker settings."""
    return IdpWorkerSettings()
