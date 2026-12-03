"""Environment settings for the ``repody-fraud`` Hatchet worker (``FRAUD_*``)."""

from functools import lru_cache

from pydantic import NonNegativeInt, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class FraudSettings(BaseSettings):
    """Configuration for Fraud Shield CPU Hatchet workers (ADR 014)."""

    model_config = SettingsConfigDict(
        env_prefix="FRAUD_",
        env_file=".env",
        extra="ignore",
    )

    deployment_environment: str = "development"
    database_url: SecretStr = SecretStr("postgresql+asyncpg://localhost:5432/repody_fraud")
    db_pool_size: PositiveInt = 10
    db_max_overflow: NonNegativeInt = 4

    # Object storage (SeaweedFS / S3)
    s3_endpoint_url: str = "http://localhost:8333"
    s3_region: str = "us-east-1"
    s3_access_key: str = "repody"
    s3_secret_key: SecretStr = SecretStr("")
    s3_bucket: str = "fraud-artifacts"
    s3_source_buckets: str = ""

    # Hatchet worker
    worker_concurrency: PositiveInt = 4

    # Limits: the case's source files in total, and the pages previewed and compared
    max_upload_bytes: PositiveInt = 25 * 1024 * 1024
    max_pages: PositiveInt = 10

    # Optional on-prem PEM/DER trust store for PDF signature CA validation
    trust_store_pem_path: str | None = None


@lru_cache
def get_settings() -> FraudSettings:
    """Return cached Fraud Shield settings."""
    return FraudSettings()
