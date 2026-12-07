"""Environment settings for ``repody-core`` (``REPODY_CORE_*``)."""

from functools import lru_cache
from typing import Annotated, Self, get_args

from pydantic import (
    AnyHttpUrl,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from repody_common.entitlements import ModuleId
from repody_common.keycloak import Tenancy


class CoreSettings(BaseSettings):
    """Configuration for the core API and durable Hatchet orchestrator."""

    model_config = SettingsConfigDict(
        env_prefix="REPODY_CORE_",
        env_file=".env",
        extra="ignore",
    )

    deployment_environment: str = "development"
    log_json: bool = False
    debug: bool = False
    # No credentials in the default: every deployment sets REPODY_CORE_DATABASE_URL.
    database_url: SecretStr = SecretStr("postgresql+asyncpg://localhost:5432/repody_core")
    db_pool_size: PositiveInt = 10
    db_max_overflow: NonNegativeInt = 4
    health_timeout_seconds: PositiveFloat = 2.0
    s3_endpoint_url: str = "http://localhost:8333"
    s3_region: str = "us-east-1"
    s3_bucket: str = "audit-documents"
    s3_source_buckets: str = ""
    s3_access_key: str = "repody"
    s3_secret_key: SecretStr = SecretStr("")

    # Auth (Keycloak OIDC)
    oidc_enabled: bool = False
    # "shared" (the default, fails closed): several client companies; anyone but a platform
    # admin needs exactly one client-* group or gets no permission. "single": one client per
    # installation, so a user without a group is not a missing tenant.
    tenancy: Tenancy = "shared"

    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    keycloak_internal_issuer: str | None = None
    keycloak_admin_client_id: str = "repody-admin"
    keycloak_admin_client_secret: SecretStr | None = None
    access_requests_enabled: bool = False
    access_request_origin: AnyHttpUrl = Field(
        default_factory=lambda: AnyHttpUrl("https://repody.com")
    )
    access_request_turnstile_secret: SecretStr | None = None
    access_request_turnstile_action: str | None = None
    access_requests_per_hour: PositiveInt = 5
    access_request_retention_days: PositiveInt = 90
    access_request_trust_cf_ip: bool = False

    # Offline Ed25519 license
    license_token: SecretStr | None = None
    license_public_key_pem: str | None = None
    enabled_modules: Annotated[tuple[ModuleId, ...] | None, NoDecode] = None

    @field_validator("enabled_modules", mode="before")
    @classmethod
    def parse_enabled_modules(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        module_ids = set(get_args(ModuleId))
        selected = [part.strip().lower() for part in value.split(",") if part.strip()]
        unknown = [module for module in selected if module not in module_ids]
        if unknown:
            raise ValueError(
                f"Unknown module(s) in REPODY_CORE_ENABLED_MODULES: {', '.join(unknown)}."
            )
        return tuple(dict.fromkeys(selected))

    # Hatchet orchestration
    hatchet_enabled: bool = False
    credits_enforced: bool = False
    credit_page_limit: Annotated[int, Field(ge=1, le=200)] = 20
    fraud_scans_per_hour: NonNegativeInt = 120
    worker_concurrency: PositiveInt = 8
    max_concurrent_pipelines_per_account: PositiveInt = 4
    approval_sla_hours: PositiveFloat = 72

    @model_validator(mode="after")
    def _validate_runtime_security(self) -> Self:
        if self.oidc_enabled and not self.oidc_issuer:
            raise ValueError("REPODY_CORE_OIDC_ISSUER is required when OIDC is enabled.")
        if self.deployment_environment.strip().lower() not in ("development", "local", "test"):
            if not self.oidc_enabled:
                raise ValueError(
                    "REPODY_CORE_OIDC_ENABLED must be true outside development/local/test."
                )
            if not self.oidc_audience:
                raise ValueError(
                    "REPODY_CORE_OIDC_AUDIENCE is required outside development/local/test."
                )
            if self.access_requests_enabled and (
                self.access_request_turnstile_secret is None
                or not self.access_request_turnstile_secret.get_secret_value()
            ):
                raise ValueError("Public access requests require a Turnstile secret.")
        if self.access_request_origin.path not in (None, "/") or any(
            (
                self.access_request_origin.query,
                self.access_request_origin.fragment,
                self.access_request_origin.username,
                self.access_request_origin.password,
            )
        ):
            raise ValueError("REPODY_CORE_ACCESS_REQUEST_ORIGIN must be an origin.")
        return self


@lru_cache
def get_settings() -> CoreSettings:
    """Return cached settings."""
    return CoreSettings()
