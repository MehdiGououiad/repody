"""Air-gapped ONNX model registry with SPDX license enforcement, SHA-256 verification, and singleton cache."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

import onnxruntime as ort
import structlog
from pydantic import BaseModel, Field

log = structlog.get_logger(__name__)

ModelTask = Literal["tampering", "genai", "kyc_pad", "embedding"]

ALLOWED_COMMERCIAL_SPDX: frozenset[str] = frozenset(
    {
        "MIT",
        "Apache-2.0",
        "BSD-3-Clause",
        "BSD-2-Clause",
        "CC-BY-4.0",
    }
)

_FORBIDDEN_URL_SCHEMES = ("http://", "https://", "ftp://", "s3://", "gs://", "hf://")


class ModelRegistryError(RuntimeError):
    """Base error raised when an ONNX model fails air-gap verification."""


class DisallowedLicenseError(ModelRegistryError):
    """Raised when a model's SPDX license is outside the commercial-safe allowlist."""


class ModelIntegrityError(ModelRegistryError):
    """Raised when a model weight is missing, remote, or fails SHA-256 verification."""


class ModelSpec(BaseModel):
    """Manifest entry describing a single air-gapped ONNX model artifact."""

    model_id: str = Field(min_length=1)
    task: ModelTask
    file_path: str = Field(min_length=1)
    sha256: str = Field(min_length=64, max_length=64)
    spdx_license: str = Field(min_length=1)
    input_size: int = Field(default=512, ge=32)
    tile_size: int = Field(default=512, ge=32)
    tile_stride: int = Field(default=384, ge=16)
    threshold: float = Field(default=0.42, ge=0.0, le=1.0)
    version: str = Field(default="1.0.0", min_length=1)


class ModelManifest(BaseModel):
    """Root schema for read-only local ``models.manifest.json``."""

    models: list[ModelSpec] = Field(default_factory=list)


def validate_spdx_license(spec: ModelSpec) -> None:
    """Enforce commercial-safe SPDX allowlist before touching any weight file."""
    license_id = spec.spdx_license.strip()
    if license_id not in ALLOWED_COMMERCIAL_SPDX:
        raise DisallowedLicenseError(
            f"Model '{spec.model_id}' license '{license_id}' is not in the commercial-safe "
            f"SPDX allowlist {sorted(ALLOWED_COMMERCIAL_SPDX)}."
        )


def compute_file_sha256(path: Path) -> str:
    """Stream-hash a local weight file with SHA-256 in 1 MiB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_local_path(raw_path: str, base_dir: Path | None) -> Path:
    stripped = raw_path.strip()
    lowered = stripped.lower()
    if any(lowered.startswith(scheme) for scheme in _FORBIDDEN_URL_SCHEMES):
        raise ModelIntegrityError(
            f"Remote model URLs are forbidden in air-gapped mode: {stripped!r}"
        )
    candidate = Path(stripped)
    if not candidate.is_absolute() and base_dir is not None:
        candidate = (base_dir / candidate).resolve()
    else:
        candidate = candidate.resolve()
    return candidate


def _default_session_factory(model_path: str, providers: list[str]) -> Any:
    return ort.InferenceSession(model_path, providers=providers)


class AirGapModelRegistry:
    """Read-only air-gapped ONNX model registry with process-level singleton caching."""

    def __init__(
        self,
        *,
        manifest_path: str | Path | None = None,
        session_factory: Callable[[str, list[str]], Any] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._manifest_dir: Path | None = None
        self._specs: dict[str, ModelSpec] = {}
        self._sessions: dict[tuple[str, str, str], Any] = {}
        self._session_factory = session_factory or _default_session_factory
        if manifest_path is not None:
            self.load_manifest(manifest_path)

    def load_manifest(self, manifest_path: str | Path) -> list[ModelSpec]:
        """Load and schema-validate a local ``models.manifest.json`` file."""
        path = Path(manifest_path).resolve()
        if not path.is_file():
            raise ModelIntegrityError(f"Model manifest not found: {path}")

        raw_payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw_payload, list):
            manifest = ModelManifest(
                models=[ModelSpec.model_validate(item) for item in raw_payload]
            )
        else:
            manifest = ModelManifest.model_validate(raw_payload)

        with self._lock:
            self._manifest_dir = path.parent
            self._specs = {spec.model_id: spec for spec in manifest.models}
        return list(manifest.models)

    def register_spec(self, spec: ModelSpec, *, base_dir: Path | None = None) -> None:
        """Register an in-memory ``ModelSpec`` (still verified before session creation)."""
        with self._lock:
            if base_dir is not None:
                self._manifest_dir = base_dir
            self._specs[spec.model_id] = spec

    def get_spec(self, model_id: str) -> ModelSpec | None:
        with self._lock:
            return self._specs.get(model_id)

    def list_specs(self, *, task: ModelTask | None = None) -> list[ModelSpec]:
        with self._lock:
            specs = list(self._specs.values())
        if task is None:
            return specs
        return [spec for spec in specs if spec.task == task]

    def verify_spec(self, spec: ModelSpec) -> Path:
        """Verify commercial SPDX license, local file presence, and SHA-256 digest."""
        validate_spdx_license(spec)
        resolved = _resolve_local_path(spec.file_path, self._manifest_dir)
        if not resolved.is_file():
            raise ModelIntegrityError(
                f"Model '{spec.model_id}' weight file does not exist locally: {resolved}"
            )
        actual_sha = compute_file_sha256(resolved).lower()
        expected_sha = spec.sha256.strip().lower()
        if not hmac.compare_digest(actual_sha, expected_sha):
            raise ModelIntegrityError(
                f"Model '{spec.model_id}' SHA-256 mismatch: expected {expected_sha}, got {actual_sha}."
            )
        return resolved

    def get_session(
        self,
        model_id: str,
        *,
        providers: Sequence[str] | None = None,
    ) -> Any:
        """Return a verified process-level singleton ``ort.InferenceSession`` for ``model_id``."""
        with self._lock:
            spec = self._specs.get(model_id)
            if spec is None:
                raise ModelRegistryError(f"Unknown model_id '{model_id}' in air-gap registry.")
            manifest_dir = self._manifest_dir

        # Fast-path license + local path check before acquiring cache key.
        validate_spdx_license(spec)
        resolved = _resolve_local_path(spec.file_path, manifest_dir)
        cache_key = (spec.model_id, str(resolved), spec.sha256.strip().lower())

        with self._lock:
            cached = self._sessions.get(cache_key)
            if cached is not None:
                return cached

            # Verify full SHA-256 digest BEFORE creating the ONNX Runtime session.
            verified_path = self.verify_spec(spec)
            if providers is not None:
                resolved_providers = list(providers)
            else:
                available = ort.get_available_providers()
                resolved_providers = [
                    p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in available
                ] or ["CPUExecutionProvider"]

            session = self._session_factory(str(verified_path), resolved_providers)
            self._sessions[cache_key] = session
            log.info(
                "airgap_onnx_session_loaded",
                model_id=spec.model_id,
                task=spec.task,
                spdx_license=spec.spdx_license,
                version=spec.version,
                providers=resolved_providers,
            )
            return session

    def get_session_for_task(
        self,
        task: ModelTask,
        *,
        providers: Sequence[str] | None = None,
    ) -> tuple[ModelSpec, Any] | None:
        """Return ``(ModelSpec, session)`` for the first configured model matching ``task``."""
        candidates = self.list_specs(task=task)
        if not candidates:
            return None
        spec = candidates[0]
        return spec, self.get_session(spec.model_id, providers=providers)

    def clear_cache(self) -> None:
        """Drop all cached ONNX Runtime sessions (intended for shutdown/tests)."""
        with self._lock:
            self._sessions.clear()


_GLOBAL_LOCK = threading.Lock()
_GLOBAL_REGISTRY: AirGapModelRegistry | None = None


def get_model_registry(manifest_path: str | Path | None = None) -> AirGapModelRegistry:
    """Return the process-wide singleton ``AirGapModelRegistry``."""
    global _GLOBAL_REGISTRY
    with _GLOBAL_LOCK:
        if _GLOBAL_REGISTRY is None:
            _GLOBAL_REGISTRY = AirGapModelRegistry(manifest_path=manifest_path)
        elif manifest_path is not None:
            _GLOBAL_REGISTRY.load_manifest(manifest_path)
        return _GLOBAL_REGISTRY


def reset_model_registry() -> None:
    """Reset the process-wide singleton registry (primarily for isolated unit tests)."""
    global _GLOBAL_REGISTRY
    with _GLOBAL_LOCK:
        if _GLOBAL_REGISTRY is not None:
            _GLOBAL_REGISTRY.clear_cache()
        _GLOBAL_REGISTRY = None
