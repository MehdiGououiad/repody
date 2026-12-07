"""Environment settings for the ``repody-idp`` Hatchet worker (``AUDIT_*``)."""

from functools import lru_cache
from typing import Literal

from pydantic import NonNegativeInt, PositiveFloat, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class IdpWorkerSettings(BaseSettings):
    """Configuration for stateless IDP extraction workers (ADR 014, ADR 015)."""

    model_config = SettingsConfigDict(
        env_prefix="AUDIT_",
        env_file=".env",
        extra="ignore",
    )

    deployment_environment: str = "development"
    log_json: bool = False
    debug: bool = False

    # Object storage (SeaweedFS / S3)
    s3_endpoint_url: str = "http://localhost:8333"
    s3_region: str = "us-east-1"
    s3_access_key: str = "repody"
    s3_secret_key: SecretStr = SecretStr("")
    s3_bucket: str = "audit-documents"
    s3_source_buckets: str = ""

    # Inference (OpenAI-compatible vLLM on Modal or local llama-server)
    inference_base_url: str = "http://localhost:8081/v1"
    inference_api_key: SecretStr = SecretStr("")
    inference_model: str = "nuextract3-q8_0"
    inference_timeout_seconds: PositiveFloat = 180.0
    inference_concurrency: PositiveInt = 2
    inference_context_tokens: PositiveInt | None = None
    max_output_tokens: PositiveInt = 16384

    # Quality & safety bounds
    second_read: Literal["off", "images", "all"] = "images"
    max_upload_bytes: PositiveInt = 25 * 1024 * 1024
    max_pages_per_document: PositiveInt = 99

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
