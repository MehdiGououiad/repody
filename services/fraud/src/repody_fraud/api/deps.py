"""FastAPI dependency injection and singleton ONNX detector wiring for ``repody_fraud``."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from repody_fraud.app.ports import (
    ArtifactStorage,
    FraudStore,
    GenAiDetector,
    VisualTamperingDetector,
)
from repody_fraud.app.service import FraudService
from repody_fraud.detectors.genai_detector import OnnxGenAiDetector
from repody_fraud.detectors.visual_onnx import OnnxTamperingDetector
from repody_fraud.infra import db
from repody_fraud.infra.auth import DEV_USER, FraudUser, InvalidTokenError, user_from_token
from repody_fraud.infra.explainer import build_explainer
from repody_fraud.infra.model_registry import AirGapModelRegistry, get_model_registry
from repody_fraud.infra.repository import SqlFraudStore
from repody_fraud.infra.storage import get_s3_storage
from repody_fraud.settings import get_settings

bearer = HTTPBearer(auto_error=False, description="Keycloak access token")

_DETECTOR_LOCK = threading.Lock()
_CACHED_TAMPERING: VisualTamperingDetector | None = None
_CACHED_GENAI: GenAiDetector | None = None
_DETECTORS_INITIALIZED = False


def _build_tampering_detector(registry: AirGapModelRegistry) -> VisualTamperingDetector:
    tampering_pair = registry.get_session_for_task("tampering")
    if tampering_pair is None:
        return OnnxTamperingDetector(get_settings().neural_model_path)
    t_spec, t_session = tampering_pair
    return OnnxTamperingDetector(
        model_path=t_spec.file_path,
        tile_size=t_spec.tile_size,
        tile_stride=t_spec.tile_stride,
        threshold=t_spec.threshold,
        session=t_session,
        model_name=t_spec.model_id,
    )


def _build_genai_detector(registry: AirGapModelRegistry) -> GenAiDetector | None:
    genai_specs = registry.list_specs(task="genai")
    kyc_pair = registry.get_session_for_task("kyc_pad")
    if not genai_specs and kyc_pair is None:
        return None

    kwargs: dict[str, object] = {}
    if genai_specs:
        primary = genai_specs[0]
        kwargs.update(
            model_path=primary.file_path,
            input_size=primary.input_size,
            threshold=primary.threshold,
            session=registry.get_session(primary.model_id),
            model_name=primary.model_id,
        )
    if len(genai_specs) >= 2:
        secondary = genai_specs[1]
        kwargs.update(
            secondary_session=registry.get_session(secondary.model_id),
            secondary_input_size=secondary.input_size,
            secondary_model_name=secondary.model_id,
        )
    if kyc_pair is not None:
        kyc_spec, kyc_session = kyc_pair
        kwargs.update(
            kyc_pad_model_path=kyc_spec.file_path,
            kyc_pad_session=kyc_session,
            kyc_pad_input_size=kyc_spec.input_size,
            kyc_pad_threshold=kyc_spec.threshold,
        )
    return OnnxGenAiDetector(**kwargs)  # type: ignore[arg-type]


def _build_detectors_from_registry(
    registry: AirGapModelRegistry,
) -> tuple[VisualTamperingDetector, GenAiDetector | None]:
    return _build_tampering_detector(registry), _build_genai_detector(registry)


def init_model_detectors() -> tuple[VisualTamperingDetector, GenAiDetector | None]:
    """Initialize and cache singleton ONNX detectors once per process."""
    global _CACHED_TAMPERING, _CACHED_GENAI, _DETECTORS_INITIALIZED
    with _DETECTOR_LOCK:
        if _DETECTORS_INITIALIZED and _CACHED_TAMPERING is not None:
            return _CACHED_TAMPERING, _CACHED_GENAI

        settings = get_settings()
        if settings.model_manifest_path:
            registry = get_model_registry(settings.model_manifest_path)
            _CACHED_TAMPERING, _CACHED_GENAI = _build_detectors_from_registry(registry)
        else:
            _CACHED_TAMPERING = OnnxTamperingDetector(settings.neural_model_path)
            _CACHED_GENAI = None

        _DETECTORS_INITIALIZED = True
        return _CACHED_TAMPERING, _CACHED_GENAI


def reset_model_detectors() -> None:
    """Clear cached singleton ONNX detectors (used during shutdown and tests)."""
    global _CACHED_TAMPERING, _CACHED_GENAI, _DETECTORS_INITIALIZED
    with _DETECTOR_LOCK:
        _CACHED_TAMPERING = None
        _CACHED_GENAI = None
        _DETECTORS_INITIALIZED = False


def get_tampering_detector() -> VisualTamperingDetector:
    """Return cached singleton ``VisualTamperingDetector``."""
    tampering, _ = init_model_detectors()
    return tampering


def get_genai_detector() -> GenAiDetector | None:
    """Return cached singleton ``GenAiDetector`` if configured in the air-gap manifest."""
    _, genai = init_model_detectors()
    return genai


TamperingDetectorDep = Annotated[VisualTamperingDetector, Depends(get_tampering_detector)]
GenAiDetectorDep = Annotated[GenAiDetector | None, Depends(get_genai_detector)]


async def get_session() -> AsyncIterator[AsyncSession]:
    """Yield an async database session."""
    async with db.get_session_factory()() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_store(session: SessionDep) -> FraudStore:
    """Return configured ``FraudStore`` implementation."""
    return SqlFraudStore(session)


StoreDep = Annotated[FraudStore, Depends(get_store)]


def get_storage() -> ArtifactStorage:
    """Return configured ``ArtifactStorage`` implementation."""
    return get_s3_storage()


StorageDep = Annotated[ArtifactStorage, Depends(get_storage)]


def get_service(
    store: StoreDep,
    storage: StorageDep,
    tampering_detector: TamperingDetectorDep,
    genai_detector: GenAiDetectorDep,
) -> FraudService:
    """Build ``FraudService`` wired with Postgres, S3, singleton ONNX detectors, and explainer."""
    settings = get_settings()
    return FraudService(
        store=store,
        storage=storage,
        tampering_detector=tampering_detector,
        genai_detector=genai_detector,
        explainer=build_explainer(),
        trust_store_pem_path=settings.trust_store_pem_path,
        enable_ocr_diff=settings.enable_ocr_diff,
    )


ServiceDep = Annotated[FraudService, Depends(get_service)]


def optional_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    x_dev_user: Annotated[str | None, Header()] = None,
) -> FraudUser | None:
    """Resolve the caller; ``X-Dev-User`` is honored only when OIDC is disabled."""
    settings = get_settings()
    if not settings.oidc_enabled:
        if x_dev_user and x_dev_user.strip():
            return FraudUser(subject=x_dev_user.strip(), roles=DEV_USER.roles)
        return DEV_USER
    if credentials is None:
        return None
    try:
        return user_from_token(credentials.credentials)
    except InvalidTokenError:
        return None


OptionalUser = Annotated[FraudUser | None, Depends(optional_user)]


def require(permission: str):
    """Enforce RBAC permission on a Fraud Shield route."""

    def dependency(user: OptionalUser) -> FraudUser:
        if user is None:
            raise HTTPException(401, "Sign in to continue.")
        if not user.can(permission):
            raise HTTPException(403, f"Missing permission {permission}.")
        return user

    return Depends(dependency)
