"""Shared composition of Fraud adapters for HTTP and Hatchet."""

import threading

from repody_fraud.app.ports import (
    ArtifactStorage,
    FraudStore,
    GenAiDetector,
    VisualTamperingDetector,
)
from repody_fraud.app.service import FraudService
from repody_fraud.detectors.genai_detector import OnnxGenAiDetector
from repody_fraud.detectors.visual_onnx import OnnxTamperingDetector
from repody_fraud.infra.explainer import build_explainer
from repody_fraud.infra.model_registry import AirGapModelRegistry, get_model_registry
from repody_fraud.settings import get_settings

_DETECTOR_LOCK = threading.Lock()
_detectors: tuple[VisualTamperingDetector, GenAiDetector | None] | None = None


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


def init_model_detectors() -> tuple[VisualTamperingDetector, GenAiDetector | None]:
    """Initialize and cache the configured detectors once per process."""
    global _detectors
    with _DETECTOR_LOCK:
        if _detectors is None:
            settings = get_settings()
            if settings.model_manifest_path:
                registry = get_model_registry(settings.model_manifest_path)
                _detectors = _build_tampering_detector(registry), _build_genai_detector(registry)
            else:
                _detectors = OnnxTamperingDetector(settings.neural_model_path), None
        return _detectors


def reset_model_detectors() -> None:
    """Clear cached detectors at shutdown."""
    global _detectors
    with _DETECTOR_LOCK:
        _detectors = None


def build_service(*, store: FraudStore, storage: ArtifactStorage) -> FraudService:
    """Compose the Fraud use case for either HTTP or the Hatchet worker."""
    settings = get_settings()
    tampering, genai = init_model_detectors()
    return FraudService(
        store=store,
        storage=storage,
        tampering_detector=tampering,
        genai_detector=genai,
        explainer=build_explainer(),
        trust_store_pem_path=settings.trust_store_pem_path,
        enable_ocr_diff=settings.enable_ocr_diff,
    )
