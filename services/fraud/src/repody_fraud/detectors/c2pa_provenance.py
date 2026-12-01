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

# C2PA specification sections 15.6 and 15.12 distinguish cryptographic
# mismatches from trust, access, and other verification failures.
_HARD_FAILURES = frozenset(
    {
        "assertion.dataHash.mismatch",
        "assertion.bmffHash.mismatch",
        "assertion.boxesHash.mismatch",
        "assertion.collectionHash.mismatch",
        "assertion.hashedURI.mismatch",
        "claimSignature.mismatch",
    }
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


def _extract_nested_manifest_entry(
    ing: dict[str, Any],
) -> tuple[str, dict[str, Any], bool] | None:
    nested_data = ing.get("manifest_data")
    if not isinstance(nested_data, dict):
        return None
    nested_active = nested_data.get("active_manifest")
    nested_manifests = nested_data.get("manifests")
    if not isinstance(nested_active, str) or not isinstance(nested_manifests, dict):
        return None
    target = nested_manifests.get(nested_active)
    if not isinstance(target, dict):
        return None
    return (nested_active, target, True)


def _process_ingredient_manifest(
    ing: dict[str, Any],
    manifests: dict[str, Any],
    visited: set[str],
    chain: list[tuple[str, dict[str, Any], bool]],
) -> None:
    child_id = ing.get("active_manifest")
    if isinstance(child_id, str) and child_id:
        _visit_manifest_node(child_id, True, manifests, visited, chain)
    nested_entry = _extract_nested_manifest_entry(ing)
    if nested_entry is not None:
        chain.append(nested_entry)
    # Some C2PA stores inline assertions directly inside an ingredient dict.
    if isinstance(ing.get("assertions"), list):
        ing_label = str(ing.get("title") or ing.get("instance_id") or "ingredient")
        chain.append((ing_label, ing, True))


def _visit_manifest_node(
    manifest_id: str,
    is_ingredient: bool,
    manifests: dict[str, Any],
    visited: set[str],
    chain: list[tuple[str, dict[str, Any], bool]],
) -> None:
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
        if isinstance(ing, dict):
            _process_ingredient_manifest(ing, manifests, visited, chain)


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
    _visit_manifest_node(str(active_id), False, manifests, visited, chain)
    return chain


def _record_ai_markers_in_text(text_lower: str, ai_sources: list[str]) -> bool:
    found = False
    for marker in AI_SOURCE_MARKERS:
        if marker in text_lower:
            found = True
            if marker not in ai_sources:
                ai_sources.append(marker)
    return found


def _extract_assertion_actions(assertion: dict[str, Any]) -> list[dict[str, Any]]:
    label = str(assertion.get("label", ""))
    if not label.startswith("c2pa.actions"):
        return []
    data_obj = assertion.get("data")
    if not isinstance(data_obj, dict):
        return []
    actions = data_obj.get("actions")
    if not isinstance(actions, list):
        return []
    return [act for act in actions if isinstance(act, dict)]


def _scan_c2pa_action(
    act: dict[str, Any],
    edited_actions: list[str],
    ai_sources: list[str],
) -> bool:
    ai_found = False
    action_name = str(act.get("action", "")).strip()
    if action_name in _EDIT_ACTIONS:
        edited_actions.append(action_name)

    # Inspect c2pa.actions.v2 structured IPTC digitalSourceType URIs.
    dst = str(act.get("digitalSourceType", "") or "").strip().lower()
    if dst and any(marker in dst for marker in AI_SOURCE_MARKERS):
        ai_found = True
        if dst not in ai_sources:
            ai_sources.append(dst)

    # Also inspect nested parameters / softwareAgent fields inside v2 actions.
    params = act.get("parameters")
    if isinstance(params, dict) and _record_ai_markers_in_text(
        json.dumps(params).lower(), ai_sources
    ):
        ai_found = True
    return ai_found


def _scan_assertions_for_provenance(
    assertions: list[dict[str, Any]],
) -> tuple[bool, list[str], list[str]]:
    """Scan C2PA assertions (including ``c2pa.actions.v2`` IPTC ``digitalSourceType``)."""
    ai_detected = False
    ai_sources: list[str] = []
    edited_actions: list[str] = []

    for assertion in assertions:
        if _record_ai_markers_in_text(json.dumps(assertion).lower(), ai_sources):
            ai_detected = True
        for act in _extract_assertion_actions(assertion):
            if _scan_c2pa_action(act, edited_actions, ai_sources):
                ai_detected = True

    return ai_detected, edited_actions, ai_sources


def _extract_error_codes_from_entries(entries: Any) -> list[str]:
    if not isinstance(entries, list):
        return []
    return [
        str(entry["code"]) for entry in entries if isinstance(entry, dict) and entry.get("code")
    ]


def _collect_validation_results_codes(val_results: Any) -> tuple[list[str], list[str]]:
    if not isinstance(val_results, dict):
        return [], []
    active_res = val_results.get("activeManifest")
    active = (
        _extract_error_codes_from_entries(active_res.get("failure"))
        if isinstance(active_res, dict)
        else []
    )
    ingredients: list[str] = []
    ingredient_deltas = val_results.get("ingredientDeltas")
    if not isinstance(ingredient_deltas, list):
        return active, ingredients
    for ing_delta in ingredient_deltas:
        if not isinstance(ing_delta, dict):
            continue
        deltas = ing_delta.get("validationDeltas")
        if isinstance(deltas, dict):
            ingredients.extend(_extract_error_codes_from_entries(deltas.get("failure")))
    return active, ingredients


def _collect_ingredient_validation_codes(
    chain: list[tuple[str, dict[str, Any], bool]],
) -> list[str]:
    codes: list[str] = []
    for _mid, manifest, _is_ing in chain:
        for ing in manifest.get("ingredients") or []:
            if isinstance(ing, dict):
                codes.extend(_extract_error_codes_from_entries(ing.get("validation_status")))
    return codes


def _collect_validation_error_codes(
    manifest_store: dict[str, Any],
    chain: list[tuple[str, dict[str, Any], bool]],
) -> dict[str, list[str]]:
    active, ingredients = _collect_validation_results_codes(
        manifest_store.get("validation_results")
    )
    ingredients.extend(_collect_ingredient_validation_codes(chain))
    unscoped = _extract_error_codes_from_entries(manifest_store.get("validation_status"))
    return {
        "active_manifest": list(dict.fromkeys(active)),
        "ingredients": list(dict.fromkeys(ingredients)),
        "unscoped": list(dict.fromkeys(unscoped)),
    }


def _build_validation_finding(
    *,
    resolved_state: str | None,
    failures: dict[str, list[str]],
    location_prefix: str,
    page: int | None,
    bbox: tuple[float, float, float, float] | None,
    source_label: str | None,
) -> FraudFinding | None:
    failed_codes = list(dict.fromkeys(code for codes in failures.values() for code in codes))
    state_invalid = resolved_state is not None and resolved_state.strip().lower() == "invalid"
    if not failed_codes and not state_invalid:
        return None
    # Ingredient and legacy unscoped errors cannot establish an active asset mismatch.
    integrity_failure = not _HARD_FAILURES.isdisjoint(failures["active_manifest"])
    detail_parts: list[str] = []
    if resolved_state:
        detail_parts.append(f"validation_state={resolved_state}")
    if failed_codes:
        detail_parts.append(f"errors: {', '.join(failed_codes)}")
    return FraudFinding(
        detector="c2pa_provenance",
        tier=1,
        code="C2PA_MANIFEST_TAMPERED" if integrity_failure else "C2PA_MANIFEST_UNVERIFIED",
        severity="critical" if integrity_failure else "low",
        signal_class="hard" if integrity_failure else "contextual",
        signal_family="c2pa_provenance",
        confidence=0.97 if integrity_failure else 0.30,
        title="C2PA Content Credentials failed verification",
        detail=f"{location_prefix}Manifest validation failed ({'; '.join(detail_parts)}).",
        page=page,
        bbox=bbox,
        evidence_data={
            "kind": "c2pa_provenance",
            "validation_state": resolved_state,
            "failed_codes": failed_codes,
            "failed_by_scope": failures,
            "source_label": source_label,
        },
    )


def _aggregate_chain_provenance(
    chain: list[tuple[str, dict[str, Any], bool]],
) -> tuple[bool, bool, list[str], list[str], list[str]]:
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
        edited_actions.extend(m_edits)
        if not m_ai:
            continue
        ai_detected = True
        ai_in_ingredient = ai_in_ingredient or is_ingredient
        ai_sources = list(dict.fromkeys([*ai_sources, *m_sources]))

    return ai_detected, ai_in_ingredient, ai_sources, edited_actions, ingredient_ids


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
    failures = _collect_validation_error_codes(manifest_store, chain)
    resolved_state = validation_state or str(manifest_store.get("validation_state") or "") or None
    location_prefix = f"[{source_label}] " if source_label else ""

    validation = _build_validation_finding(
        resolved_state=resolved_state,
        failures=failures,
        location_prefix=location_prefix,
        page=page,
        bbox=bbox,
        source_label=source_label,
    )
    if validation is not None:
        findings.append(validation)

    ai_detected, ai_in_ingredient, ai_sources, edited_actions, ingredient_ids = (
        _aggregate_chain_provenance(chain)
    )

    if ai_detected:
        trusted_active = (
            resolved_state or ""
        ).strip().lower() == "trusted" and not ai_in_ingredient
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
                severity="medium" if trusted_active else "low",
                signal_class="corroborating" if trusted_active else "contextual",
                signal_family="c2pa_provenance",
                confidence=0.72 if trusted_active else 0.30,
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
                severity="low",
                signal_class="contextual",
                signal_family="c2pa_provenance",
                confidence=0.30,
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
    context: c2pa.Context,
    page: int | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    source_label: str | None = None,
) -> list[FraudFinding]:
    if not data or mime_type.lower() not in supported_mimes:
        return []
    try:
        reader = c2pa.Reader.try_create(
            format_or_path=mime_type, stream=io.BytesIO(data), manifest_data=None, context=context
        )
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
    with c2pa.Context.from_dict(
        {"verify": {"remote_manifest_fetch": False, "ocsp_fetch": False}}
    ) as context:
        return _scan_c2pa_assets(data, mime_type, supported, context, embedded_images, document)


def _scan_c2pa_assets(
    data: bytes,
    mime_type: str,
    supported: set[str],
    context: c2pa.Context,
    embedded_images: Sequence[EmbeddedImageInfo] | None,
    document: NormalizedDocument | None,
) -> list[FraudFinding]:
    findings: list[FraudFinding] = []

    raw_bytes = document.raw_bytes if document is not None else data
    effective_mime = document.mime_type if document is not None else mime_type

    findings.extend(
        _read_c2pa_blob(
            raw_bytes,
            effective_mime,
            supported_mimes=supported,
            context=context,
        )
    )

    xobjects: Sequence[EmbeddedImageInfo]
    if embedded_images is not None:
        xobjects = embedded_images
    elif document is not None and document.is_pdf:
        xobjects = document.embedded_images
    else:
        xobjects = ()
    for emb in xobjects:
        if not emb.raw_bytes:
            continue
        label = f"embedded-xobject p{emb.page} ({emb.name or emb.mime_type})"
        findings.extend(
            _read_c2pa_blob(
                emb.raw_bytes,
                emb.mime_type,
                supported_mimes=supported,
                context=context,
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
