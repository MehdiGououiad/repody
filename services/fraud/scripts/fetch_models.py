"""Air-gap ONNX model catalog, packager, and SHA-256 manifest generator for Fraud Shield.

Packages operator-supplied local ONNX weights (exported from commercial-safe upstream
repositories) into a read-only directory accompanied by a SHA-256-verified
``models.manifest.json`` consumed by ``AirGapModelRegistry``.

Commercial-safe model catalog (zero NC/GPL/AGPL dependencies):
- ``catnet-v2``         (CAT-Net v2: Apache-2.0 code / CC-BY-4.0 weights) -> ``tampering``
- ``safire``            (SAFIRE: Apache-2.0 code / CC-BY-4.0 weights)     -> ``tampering``
- ``commfor-model-384`` (OwensLab/commfor-model-384: MIT)                 -> ``genai``
- ``minifasnet-v2``     (MiniFASNetV2: Apache-2.0)                        -> ``kyc_pad``
- ``dinov2-small``      (DINOv2-small: Apache-2.0)                        -> ``embedding``
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from repody_fraud.infra.model_registry import (
    ALLOWED_COMMERCIAL_SPDX,
    AirGapModelRegistry,
    ModelManifest,
    ModelRegistryError,
    ModelSpec,
    ModelTask,
    compute_file_sha256,
    validate_spdx_license,
)


@dataclass(frozen=True, slots=True)
class CatalogModel:
    """Metadata describing a commercial-safe optional ONNX model supported by Fraud Shield."""

    model_id: str
    display_name: str
    task: ModelTask
    default_filename: str
    spdx_license: str
    license_note: str
    upstream_repo: str
    input_size: int
    tile_size: int
    tile_stride: int
    threshold: float
    version: str


_SPDX_APACHE_2 = "Apache-2.0"

COMMERCIAL_SAFE_CATALOG: tuple[CatalogModel, ...] = (
    CatalogModel(
        model_id="catnet-v2",
        display_name="CAT-Net v2",
        task="tampering",
        default_filename="catnet_v2.onnx",
        spdx_license=_SPDX_APACHE_2,
        license_note="Apache-2.0 code / CC-BY-4.0 weights",
        upstream_repo="mjkwon2021/CAT-Net",
        input_size=512,
        tile_size=512,
        tile_stride=384,
        threshold=0.42,
        version="2.0.0",
    ),
    CatalogModel(
        model_id="safire",
        display_name="SAFIRE",
        task="tampering",
        default_filename="safire.onnx",
        spdx_license=_SPDX_APACHE_2,
        license_note="Apache-2.0 code / CC-BY-4.0 weights",
        upstream_repo="mjkwon2021/SAFIRE",
        input_size=512,
        tile_size=512,
        tile_stride=384,
        threshold=0.45,
        version="1.0.0",
    ),
    CatalogModel(
        model_id="commfor-model-384",
        display_name="OwensLab/commfor-model-384",
        task="genai",
        default_filename="commfor_model_384.onnx",
        spdx_license="MIT",
        license_note="MIT code & weights",
        upstream_repo="OwensLab/commfor-model-384",
        input_size=384,
        tile_size=384,
        tile_stride=384,
        threshold=0.65,
        version="1.0.0",
    ),
    CatalogModel(
        model_id="minifasnet-v2",
        display_name="MiniFASNetV2",
        task="kyc_pad",
        default_filename="minifasnet_v2.onnx",
        spdx_license=_SPDX_APACHE_2,
        license_note="Apache-2.0 code & weights",
        upstream_repo="minivision-ai/Silent-Face-Anti-Spoofing",
        input_size=80,
        tile_size=80,
        tile_stride=80,
        threshold=0.65,
        version="2.0.0",
    ),
    CatalogModel(
        model_id="dinov2-small",
        display_name="DINOv2-small",
        task="embedding",
        default_filename="dinov2_small.onnx",
        spdx_license=_SPDX_APACHE_2,
        license_note="Apache-2.0 code & weights",
        upstream_repo="facebookresearch/dinov2",
        input_size=224,
        tile_size=224,
        tile_stride=224,
        threshold=0.50,
        version="1.0.0",
    ),
)

CATALOG_BY_ID: dict[str, CatalogModel] = {
    entry.model_id: entry for entry in COMMERCIAL_SAFE_CATALOG
}


def _relative_or_name(file_path: Path, base_dir: Path) -> str:
    try:
        return file_path.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return file_path.resolve().as_posix()


def build_manifest_for_directory(
    models_dir: Path,
    *,
    overrides: dict[str, Path] | None = None,
) -> ModelManifest:
    """Discover local catalog ONNX files in ``models_dir`` and hash them into a ``ModelManifest``."""
    resolved_dir = models_dir.resolve()
    if not resolved_dir.is_dir():
        raise FileNotFoundError(f"Models directory does not exist: {resolved_dir}")

    override_map = overrides or {}
    specs: list[ModelSpec] = []

    for entry in COMMERCIAL_SAFE_CATALOG:
        candidate = (
            override_map[entry.model_id].resolve()
            if entry.model_id in override_map
            else (resolved_dir / entry.default_filename).resolve()
        )
        if not candidate.is_file():
            continue

        spec = ModelSpec(
            model_id=entry.model_id,
            task=entry.task,
            file_path=_relative_or_name(candidate, resolved_dir),
            sha256=compute_file_sha256(candidate),
            spdx_license=entry.spdx_license,
            input_size=entry.input_size,
            tile_size=entry.tile_size,
            tile_stride=entry.tile_stride,
            threshold=entry.threshold,
            version=entry.version,
        )
        validate_spdx_license(spec)
        specs.append(spec)

    return ModelManifest(models=specs)


def write_and_verify_manifest(
    models_dir: Path,
    *,
    output_path: Path | None = None,
    overrides: dict[str, Path] | None = None,
) -> tuple[Path, ModelManifest]:
    """Generate ``models.manifest.json`` and verify every spec via ``AirGapModelRegistry``."""
    resolved_dir = models_dir.resolve()
    manifest_path = (output_path or (resolved_dir / "models.manifest.json")).resolve()
    manifest = build_manifest_for_directory(resolved_dir, overrides=overrides)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")

    registry = AirGapModelRegistry(manifest_path=manifest_path)
    for spec in manifest.models:
        registry.verify_spec(spec)
    return manifest_path, manifest


def _parse_model_overrides(raw_pairs: Sequence[str]) -> dict[str, Path]:
    overrides: dict[str, Path] = {}
    for pair in raw_pairs:
        if "=" not in pair:
            raise ValueError(f"Invalid --model override {pair!r}; expected 'model_id=path.onnx'.")
        model_id, raw_path = pair.split("=", 1)
        clean_id = model_id.strip()
        if clean_id not in CATALOG_BY_ID:
            known = ", ".join(sorted(CATALOG_BY_ID))
            raise ValueError(f"Unknown model_id {clean_id!r}. Supported: {known}.")
        overrides[clean_id] = Path(raw_path.strip())
    return overrides


def _cmd_catalog() -> int:
    sys.stdout.write(
        "Commercial-Safe Air-Gap ONNX Model Catalog (SPDX allowlist: "
        + ", ".join(sorted(ALLOWED_COMMERCIAL_SPDX))
        + ")\n\n"
    )
    for entry in COMMERCIAL_SAFE_CATALOG:
        sys.stdout.write(
            f"- {entry.model_id:<18} task={entry.task:<10} license={entry.spdx_license:<10} "
            f"file={entry.default_filename:<22} ({entry.display_name} | {entry.license_note} | "
            f"{entry.upstream_repo})\n"
        )
    return 0


def _cmd_package(args: argparse.Namespace) -> int:
    overrides = _parse_model_overrides(args.model or ())
    models_dir = Path(args.models_dir)
    output_path = Path(args.output) if args.output else None
    manifest_path, manifest = write_and_verify_manifest(
        models_dir,
        output_path=output_path,
        overrides=overrides,
    )
    sys.stdout.write(
        f"Wrote verified manifest with {len(manifest.models)} model(s) to {manifest_path}\n"
    )
    for spec in manifest.models:
        sys.stdout.write(
            f"  - {spec.model_id} ({spec.task}, {spec.spdx_license}): sha256={spec.sha256[:16]}...\n"
        )
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    registry = AirGapModelRegistry(manifest_path=manifest_path)
    specs = registry.list_specs()
    for spec in specs:
        registry.verify_spec(spec)
    sys.stdout.write(
        f"Verified {len(specs)} model(s) in {manifest_path} (SPDX + local SHA-256 OK).\n"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Package and verify commercial-safe air-gap ONNX models for Repody Fraud Shield."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser(
        "catalog", help="List supported commercial-safe ONNX models and expected filenames."
    )

    pkg = sub.add_parser(
        "package",
        help="Scan a local models directory and write a SHA-256-verified models.manifest.json.",
    )
    pkg.add_argument(
        "--models-dir",
        required=True,
        help="Local directory containing exported .onnx model weights.",
    )
    pkg.add_argument(
        "--output",
        default=None,
        help="Optional manifest output path (defaults to <models-dir>/models.manifest.json).",
    )
    pkg.add_argument(
        "--model",
        action="append",
        default=[],
        help="Optional explicit model mapping as 'model_id=/path/to/file.onnx' (repeatable).",
    )

    ver = sub.add_parser(
        "verify",
        help="Verify SPDX licenses, local paths, and SHA-256 digests in an existing manifest.",
    )
    ver.add_argument("--manifest", required=True, help="Path to models.manifest.json.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "catalog":
            return _cmd_catalog()
        if args.command == "package":
            return _cmd_package(args)
        if args.command == "verify":
            return _cmd_verify(args)
    except (FileNotFoundError, ValueError, ModelRegistryError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
