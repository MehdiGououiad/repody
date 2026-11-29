"""Tier-1 Content Credentials (C2PA 2.x) provenance verification via official ``c2pa-python``."""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from typing import Any

import c2pa

from repody_common.contracts import FraudFinding
from repody_fraud.detectors.ingest import EmbeddedImageInfo, NormalizedDocument

AI_SOURCE_MARKERS: tuple[str, ...] = (
    "trainedalgorithmicmedia",
    "compositewithtrainedalgorithmicmedia",
    "algorithmicmedia",
    "compositesynthetic",
    "trainedalgorithmicdata",
    "c2pa.ai_generated",
)

_EDIT_ACTIONS = frozenset(
    {
        "c2pa.edited",
        "c2pa.cropped",
        "c2pa.drawn",
        "c2pa.filtered",
        "c2pa.placed",
        "c2pa.resized",
        "c2pa.color_adjustments",
        "c2pa.redacted",
        "c2pa.inpainted",
    }
)


def _extract_manifest_assertions(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    assertions = manifest.get("assertions")
    if not isinstance(assertions, list):
        return []
    return [item for item in assertions if isinstance(item, dict)]


def _collect_manifest_chain(
    manifest_store: dict[str, Any],
) -> list[tuple[str, dict[str, Any], bool]]:
    """Walk the active manifest and all nested ``ingredients[]`` manifests without cycles.

    Returns ``[(manifest_id_or_label, manifest_dict, is_ingredient), ...]``.
    """
    manifests = manifest_store.get("manifests")
    active_id = manifest_store.get("active_manifest")
    if not isinstance(manifests, dict) or not active_id:
        return []

    visited: set[str] = set()
    chain: list[tuple[str, dict[str, Any], bool]] = []

    def visit_manifest(manifest_id: str, is_ingredient: bool) -> None:
        if not manifest_id or manifest_id in visited:
            return
        manifest = manifests.get(manifest_id)
        if not isinstance(manifest, dict):
            return
        visited.add(manifest_id)
        chain.append((manifest_id, manifest, is_ingredient))

        ingredients = manifest.get("ingredients")
        if not isinstance(ingredients, list):
            return
        for ing in ingredients:
            if not isinstance(ing, dict):
                continue
            child_id = ing.get("active_manifest")
            if isinstance(child_id, str) and child_id:
                visit_manifest(child_id, True)
            nested_data = ing.get("manifest_data")
            if isinstance(nested_data, dict):
                nested_active = nested_data.get("active_manifest")
                nested_manifests = nested_data.get("manifests")
                if (
                    isinstance(nested_active, str)
                    and isinstance(nested_manifests, dict)
                    and isinstance(nested_manifests.get(nested_active), dict)
                ):
                    chain.append((nested_active, nested_manifests[nested_active], True))
            # Some C2PA stores inline assertions directly inside an ingredient dict.
            if isinstance(ing.get("assertions"), list):
                ing_label = str(ing.get("title") or ing.get("instance_id") or "ingredient")
                chain.append((ing_label, ing, True))

    visit_manifest(str(active_id), False)
    return chain


def _scan_assertions_for_provenance(
    assertions: list[dict[str, Any]],
) -> tuple[bool, list[str], list[str]]:
    """Scan C2PA assertions (including ``c2pa.actions.v2`` IPTC ``digitalSourceType``)."""
    ai_detected = False
    ai_sources: list[str] = []
    edited_actions: list[str] = []

    for assertion in assertions:
        label = str(assertion.get("label", ""))
        blob = json.dumps(assertion).lower()
        for marker in AI_SOURCE_MARKERS:
            if marker in blob:
                ai_detected = True
                if marker not in ai_sources:
                    ai_sources.append(marker)

        if not label.startswith("c2pa.actions"):
            continue
        data_obj = assertion.get("data")
        actions = data_obj.get("actions") if isinstance(data_obj, dict) else None
        if not isinstance(actions, list):
            continue
        for act in actions:
            if not isinstance(act, dict):
                continue
            action_name = str(act.get("action", "")).strip()
            if action_name in _EDIT_ACTIONS:
                edited_actions.append(action_name)

            # Inspect c2pa.actions.v2 structured IPTC digitalSourceType URIs.
            dst = str(act.get("digitalSourceType", "") or "").strip().lower()
            if dst and any(marker in dst for marker in AI_SOURCE_MARKERS):
                ai_detected = True
                if dst not in ai_sources:
                    ai_sources.append(dst)

            # Also inspect nested parameters / softwareAgent fields inside v2 actions.
            params = act.get("parameters")
            if isinstance(params, dict):
                params_blob = json.dumps(params).lower()
                for marker in AI_SOURCE_MARKERS:
                    if marker in params_blob:
                        ai_detected = True
                        if marker not in ai_sources:
                            ai_sources.append(marker)

    return ai_detected, edited_actions, ai_sources


def _collect_validation_error_codes(
    manifest_store: dict[str, Any],
    chain: list[tuple[str, dict[str, Any], bool]],
) -> list[str]:
    codes: list[str] = []
    for entry in manifest_store.get("validation_status") or []:
        if isinstance(entry, dict) and entry.get("code"):
            codes.append(str(entry["code"]))

    # Inspect C2PA 2.x structured validation_results failure lists if present.
    val_results = manifest_store.get("validation_results")
    if isinstance(val_results, dict):
        active_res = val_results.get("activeManifest")
        if isinstance(active_res, dict):
            for entry in active_res.get("failure") or []:
                if isinstance(entry, dict) and entry.get("code"):
                    codes.append(str(entry["code"]))
        for ing_delta in val_results.get("ingredientDeltas") or []:
            if isinstance(ing_delta, dict):
                deltas = ing_delta.get("validationDeltas")
                if isinstance(deltas, dict):
                    for entry in deltas.get("failure") or []:
                        if isinstance(entry, dict) and entry.get("code"):
                            codes.append(str(entry["code"]))

    for _mid, manifest, _is_ing in chain:
        for ing in manifest.get("ingredients") or []:
            if not isinstance(ing, dict):
                continue
            for entry in ing.get("validation_status") or []:
                if isinstance(entry, dict) and entry.get("code"):
                    codes.append(str(entry["code"]))

    # Preserve order while deduplicating.
    return list(dict.fromkeys(codes))


def evaluate_c2pa_manifest(
    manifest_store: dict[str, Any],
    *,
    validation_state: str | None = None,
    page: int | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    source_label: str | None = None,
) -> list[FraudFinding]:
    """Evaluate a parsed C2PA manifest store dict (including nested ingredients) into findings."""
    findings: list[FraudFinding] = []
    chain = _collect_manifest_chain(manifest_store)
    failed_codes = _collect_validation_error_codes(manifest_store, chain)
    resolved_state = validation_state or str(manifest_store.get("validation_state") or "") or None
    state_invalid = resolved_state is not None and resolved_state.strip().lower() == "invalid"

    location_prefix = f"[{source_label}] " if source_label else ""

    if failed_codes or state_invalid:
        detail_parts: list[str] = []
        if resolved_state:
            detail_parts.append(f"validation_state={resolved_state}")
        if failed_codes:
            detail_parts.append(f"errors: {', '.join(failed_codes)}")
        findings.append(
            FraudFinding(
                detector="c2pa_provenance",
                tier=1,
                code="C2PA_MANIFEST_TAMPERED",
                severity="critical",
                signal_class="hard",
                signal_family="c2pa_provenance",
                confidence=0.97,
                title="C2PA Content Credentials failed verification",
                detail=f"{location_prefix}Manifest validation failed ({'; '.join(detail_parts)}).",
                page=page,
                bbox=bbox,
                evidence_data={
                    "kind": "c2pa_provenance",
                    "validation_state": resolved_state,
                    "failed_codes": failed_codes,
                    "source_label": source_label,
                },
            )
        )

    ai_detected = False
    ai_in_ingredient = False
    ai_sources: list[str] = []
    edited_actions: list[str] = []
    ingredient_ids: list[str] = []

    for manifest_id, manifest, is_ingredient in chain:
        if is_ingredient:
            ingredient_ids.append(manifest_id)
        assertions = _extract_manifest_assertions(manifest)
        m_ai, m_edits, m_sources = _scan_assertions_for_provenance(assertions)
        if m_ai:
            ai_detected = True
            if is_ingredient:
                ai_in_ingredient = True
            for src in m_sources:
                if src not in ai_sources:
                    ai_sources.append(src)
        edited_actions.extend(m_edits)

    if ai_detected:
        scope_note = (
            "Nested ingredient Content Credentials"
            if ai_in_ingredient
            else "Active Content Credentials"
        )
        findings.append(
            FraudFinding(
                detector="c2pa_provenance",
                tier=1,
                code="C2PA_AI_GENERATED_MEDIA",
                severity="critical",
                signal_class="hard",
                signal_family="c2pa_provenance",
                confidence=0.97,
                title="C2PA manifest declares AI-generated media",
                detail=(
                    f"{location_prefix}{scope_note} assert algorithmic/generative synthesis "
                    f"({', '.join(ai_sources[:5]) or 'trainedAlgorithmicMedia'})."
                ),
                page=page,
                bbox=bbox,
                evidence_data={
                    "kind": "c2pa_provenance",
                    "validation_state": resolved_state,
                    "ai_sources": ai_sources[:10],
                    "detected_in_ingredient": ai_in_ingredient,
                    "ingredient_chain": ingredient_ids[:10],
                    "source_label": source_label,
                },
            )
        )

    if edited_actions:
        unique_actions = sorted(set(edited_actions))
        findings.append(
            FraudFinding(
                detector="c2pa_provenance",
                tier=1,
                code="C2PA_EDITED_PROVENANCE",
                severity="medium",
                signal_class="corroborating",
                signal_family="c2pa_provenance",
                confidence=0.72,
                title="C2PA manifest records post-capture image editing",
                detail=f"{location_prefix}Recorded C2PA actions: {', '.join(unique_actions)}.",
                page=page,
                bbox=bbox,
                evidence_data={
                    "kind": "c2pa_provenance",
                    "validation_state": resolved_state,
                    "actions": unique_actions,
                    "ingredient_chain": ingredient_ids[:10],
                    "source_label": source_label,
                },
            )
        )

    return findings


def _read_c2pa_blob(
    data: bytes,
    mime_type: str,
    *,
    supported_mimes: set[str],
    page: int | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    source_label: str | None = None,
) -> list[FraudFinding]:
    if not data or mime_type.lower() not in supported_mimes:
        return []
    try:
        reader = c2pa.Reader.try_create(format_or_path=mime_type, stream=io.BytesIO(data))
    except c2pa.C2paError:
        return []
    if reader is None:
        return []

    validation_state: str | None = None
    with reader:
        state_fn = getattr(reader, "get_validation_state", None) or getattr(
            reader, "validation_state", None
        )
        if callable(state_fn):
            try:
                raw_state = state_fn()
                if raw_state is not None:
                    validation_state = str(raw_state)
            except Exception:
                validation_state = None
        raw_json = reader.json()

    return evaluate_c2pa_manifest(
        json.loads(raw_json),
        validation_state=validation_state,
        page=page,
        bbox=bbox,
        source_label=source_label,
    )


def analyze_c2pa_provenance(
    data: bytes,
    mime_type: str,
    *,
    embedded_images: Sequence[EmbeddedImageInfo] | None = None,
    document: NormalizedDocument | None = None,
) -> list[FraudFinding]:
    """Read and validate C2PA Content Credentials in outer file bytes and embedded PDF XObjects."""
    supported = {m.lower() for m in c2pa.Reader.get_supported_mime_types()}
    findings: list[FraudFinding] = []

    raw_bytes = document.raw_bytes if document is not None else data
    effective_mime = document.mime_type if document is not None else mime_type

    findings.extend(
        _read_c2pa_blob(
            raw_bytes,
            effective_mime,
            supported_mimes=supported,
        )
    )

    xobjects: Sequence[EmbeddedImageInfo] = (
        embedded_images
        if embedded_images is not None
        else (document.embedded_images if document is not None and document.is_pdf else ())
    )
    for emb in xobjects:
        if not emb.raw_bytes:
            continue
        label = f"embedded-xobject p{emb.page} ({emb.name or emb.mime_type})"
        findings.extend(
            _read_c2pa_blob(
                emb.raw_bytes,
                emb.mime_type,
                supported_mimes=supported,
                page=emb.page,
                bbox=emb.bbox,
                source_label=label,
            )
        )

    return findings


def analyze_c2pa_for_document(document: NormalizedDocument) -> list[FraudFinding]:
    """Convenience entrypoint scanning a Stage-0 ``NormalizedDocument`` and its embedded XObjects."""
    return analyze_c2pa_provenance(
        document.raw_bytes,
        document.mime_type,
        embedded_images=document.embedded_images if document.is_pdf else None,
        document=document,
    )
