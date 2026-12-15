"""Environment settings for the ``repody-idp`` Hatchet worker (``IDP_*``)."""

from functools import lru_cache
from typing import Self

from pydantic import NonNegativeInt, PositiveFloat, PositiveInt, SecretStr, model_validator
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
    # Four dense pages of a table took up to 255 s on an L4, and a request can wait for a cold GPU.
    inference_timeout_seconds: PositiveFloat = 600.0
    inference_concurrency: PositiveInt = 2
    inference_context_tokens: PositiveInt | None = None
    max_output_tokens: PositiveInt = 16384
    # Pages of a document with a table sent in one request; a longer one is read in parts.
    pages_per_call: PositiveInt = 4

    # Quality & safety bounds
    max_upload_bytes: PositiveInt = 25 * 1024 * 1024
    max_pages_per_document: PositiveInt = 99
    # The check of each value against the printed text. OCR reads ``ocr_threads`` pages at a
    # time for the whole worker. Past these bounds, what it did not read is not checked by it.
    ocr_threads: PositiveInt = 2
    ocr_max_pages: PositiveInt = 20
    ocr_timeout_seconds: PositiveFloat = 600.0  # for one document, from when the model starts

    # Hatchet worker
    worker_concurrency: PositiveInt = 4
    runs_in_progress_per_client: PositiveInt = 4
    runs_per_minute_per_client: NonNegativeInt = 0
    run_timeout_minutes: PositiveInt = 12
    queue_timeout_minutes: PositiveInt = 60

    @model_validator(mode="after")
    def _a_run_holds_one_call(self) -> Self:
        longest = max(self.inference_timeout_seconds, self.ocr_timeout_seconds)
        if longest >= self.run_timeout_minutes * 60:
            raise ValueError(
                "IDP_INFERENCE_TIMEOUT_SECONDS and IDP_OCR_TIMEOUT_SECONDS must be below "
                "IDP_RUN_TIMEOUT_MINUTES."
            )
        return self


@lru_cache
def get_settings() -> IdpWorkerSettings:
    """Return cached IDP worker settings."""
    return IdpWorkerSettings()
