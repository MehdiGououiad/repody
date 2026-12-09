"""FastAPI dependency ports for ``repody-core`` (wired by ``repody_core.bootstrap``)."""

from typing import Annotated

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from repody_common.ports import EntitlementProvider
from repody_core.app.ports import (
    CaseArtifactStorage,
    CoreStore,
    EventPublisher,
    HealthProbe,
    PipelineDispatcher,
    TokenVerifier,
)
from repody_core.domain.identity import DEV_USER, CoreUser, Permission
from repody_core.settings import get_settings

bearer = HTTPBearer(auto_error=False, description="Keycloak access token")


def get_token_verifier() -> TokenVerifier:
    """Abstract bearer token verifier stub wired in ``repody_core.bootstrap``."""
    raise RuntimeError("TokenVerifier dependency is not wired.")


def optional_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    verifier: Annotated[TokenVerifier, Depends(get_token_verifier)],
    x_dev_user: Annotated[str | None, Header(include_in_schema=False)] = None,
) -> CoreUser | None:
    """Resolve the caller; ``X-Dev-User`` is honored only when OIDC is disabled."""
    settings = get_settings()
    if not settings.oidc_enabled:
        if x_dev_user and x_dev_user.strip():
            return CoreUser(subject=x_dev_user.strip(), roles=DEV_USER.roles)
        return DEV_USER
    if credentials is None:
        return None
    return verifier.verify(credentials.credentials)


OptionalUser = Annotated[CoreUser | None, Depends(optional_user)]


def get_store() -> CoreStore:
    """Abstract ``CoreStore`` dependency stub wired in ``repody_core.bootstrap``."""
    raise RuntimeError("CoreStore dependency is not wired.")


StoreDep = Annotated[CoreStore, Depends(get_store)]


def get_public_store() -> CoreStore:
    """Abstract unauthenticated ``CoreStore`` stub for public routes (no token verification)."""
    raise RuntimeError("Public CoreStore dependency is not wired.")


PublicStoreDep = Annotated[CoreStore, Depends(get_public_store)]


def get_case_storage() -> CaseArtifactStorage:
    """Abstract ``CaseArtifactStorage`` dependency stub wired in ``repody_core.bootstrap``."""
    raise RuntimeError("CaseArtifactStorage dependency is not wired.")


StorageDep = Annotated[CaseArtifactStorage, Depends(get_case_storage)]


def get_publisher() -> EventPublisher:
    """Abstract ``EventPublisher`` dependency stub wired in ``repody_core.bootstrap``."""
    raise RuntimeError("EventPublisher dependency is not wired.")


PublisherDep = Annotated[EventPublisher, Depends(get_publisher)]


def get_dispatcher() -> PipelineDispatcher:
    """Abstract ``PipelineDispatcher`` dependency stub wired in ``repody_core.bootstrap``."""
    raise RuntimeError("PipelineDispatcher dependency is not wired.")


DispatcherDep = Annotated[PipelineDispatcher, Depends(get_dispatcher)]


def get_entitlement_provider() -> EntitlementProvider:
    """Abstract ``EntitlementProvider`` dependency stub wired in ``repody_core.bootstrap``."""
    raise RuntimeError("EntitlementProvider dependency is not wired.")


EntitlementDep = Annotated[EntitlementProvider, Depends(get_entitlement_provider)]


def get_health_probe() -> HealthProbe:
    """Abstract ``HealthProbe`` dependency stub wired in ``repody_core.bootstrap``."""
    raise RuntimeError("HealthProbe dependency is not wired.")


HealthProbeDep = Annotated[HealthProbe, Depends(get_health_probe)]


def require(permission: Permission):
    """Enforce an RBAC permission on the route."""

    def dependency(user: OptionalUser) -> CoreUser:
        if user is None:
            raise HTTPException(
                401,
                "Sign in to continue.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not user.can(permission):
            raise HTTPException(403, f"Missing permission {permission}.")
        return user

    return Depends(dependency)
