"""Environment settings for the ``repody-fraud`` Hatchet worker (``FRAUD_*``)."""

from functools import lru_cache

from pydantic import PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class FraudSettings(BaseSettings):
    """Configuration for Fraud Shield CPU Hatchet workers (ADR 014)."""

    model_config = SettingsConfigDict(
        env_prefix="FRAUD_",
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
    s3_bucket: str = "fraud-artifacts"
    s3_source_buckets: str = ""

    # Hatchet worker
    worker_concurrency: PositiveInt = 4
    max_runs_per_account: PositiveInt = 4

    # Limits: single source file size, and the pages previewed and compared
    max_upload_bytes: PositiveInt = 25 * 1024 * 1024
    max_pages: PositiveInt = 10

    # Each document is parsed in a child process with these limits (Linux; app/sandbox.py).
    # sandbox_memory_mb caps virtual address space (RLIMIT_AS) high enough for jemalloc + PDFium;
    # sandbox_rss_mb enforces true resident memory via /proc/{pid}/statm polling.
    sandbox_memory_mb: PositiveInt = 4096
    sandbox_rss_mb: PositiveInt = 768
    sandbox_cpu_seconds: PositiveInt = 60
    sandbox_ipc_max_mb: PositiveInt = 16

    # Optional on-prem PEM/DER trust store for PDF signature CA validation
    trust_store_pem_path: str | None = None


@lru_cache
def get_settings() -> FraudSettings:
    """Return cached Fraud Shield settings."""
    return FraudSettings()
