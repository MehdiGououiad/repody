"""Calibrated two-tier banking signal fusion and policy escalation for Fraud Shield."""

from __future__ import annotations

from dataclasses import dataclass, field

from repody_common.contracts import FraudFinding, FraudSeverity, SignalClass
from repody_fraud.schemas.policy import (
    DecisionBand,
    FraudPolicy,
    ScoreBreakdown,
    get_default_policy,
)

_DEFAULT_FAMILY_WEIGHTS: dict[str, float] = {
    "pdf_signatures": 0.78,
    "pdf_revision_diff": 0.76,
    "pdf_text_mismatch": 0.78,
    "pdf_fonts": 0.72,
    "pdf_xobjects": 0.68,
    "pdf_structure": 0.66,
    "bank_ledger": 0.78,
    "financial_math": 0.72,
    "date_logic": 0.72,
    "identity_mrz": 0.78,
    "identity_banking": 0.74,
    "identity_tax_id": 0.74,
    "identity_contact": 0.65,
    "cross_document": 0.72,
    "template_reuse": 0.72,
    "visual_classical": 0.62,
    "c2pa_provenance": 0.75,
    "scan_coverage": 0.35,
    "general": 0.68,
}

# Known high-risk raster/PDF editors that remain corroborating even if an allowlist exists.
_DISALLOWED_EDITORS: tuple[str, ...] = (
    "photoshop",
    "gimp",
    "ilovepdf",
    "sejda",
    "pdfescape",
    "smallpdf",
    "inkscape",
    "foxit phantom",
    "nitro",
)

_SEVERITY_RANK: dict[FraudSeverity, int] = {
    "clean": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}


def _effective_signal_class(finding: FraudFinding, policy: FraudPolicy) -> SignalClass:
    """Resolve effective signal class honoring document-type allowed producer rules."""
    if finding.code == "PDF_SUSPICIOUS_PRODUCER" and policy.allowed_producers:
        detail_lower = finding.detail.lower()
        has_allowed = any(prod.lower() in detail_lower for prod in policy.allowed_producers)
        has_disallowed = any(ed in detail_lower for ed in _DISALLOWED_EDITORS)
        if has_allowed and not has_disallowed:
            return "contextual"
    return finding.signal_class


def _damped_topk_collapse(confidences: list[float]) -> float:
    """Collapse multiple findings inside one signal family without linear inflation.

    Formula: ``s_f = c_1 + 0.15 * (1 - c_1) * min(1.0, sum_{i > 1} c_i)``.
    """
    if not confidences:
        return 0.0
    ordered = sorted((max(0.0, min(1.0, float(c))) for c in confidences), reverse=True)
    top = ordered[0]
    tail_sum = sum(ordered[1:])
    return min(1.0, top + 0.15 * (1.0 - top) * min(1.0, tail_sum))


def _resolve_family_weight(
    family: str,
    family_findings: list[FraudFinding],
    policy: FraudPolicy,
) -> float:
    if family in policy.family_weights:
        return max(0.0, min(0.95, float(policy.family_weights[family])))

    base = _DEFAULT_FAMILY_WEIGHTS.get(family, 0.68)
    max_rank = max(_SEVERITY_RANK.get(item.severity, 2) for item in family_findings)
    if max_rank <= 1:  # low
        return min(base, 0.35)
    if max_rank == 2:  # medium
        return min(base, 0.60)
    return base


def _score_to_severity(score: int, *, has_hard: bool) -> FraudSeverity:
    if has_hard or score >= 80:
        return "critical"
    if score == 0:
        return "clean"
    if score < 25:
        return "low"
    if score < 50:
        return "medium"
    return "high"


@dataclass(frozen=True, slots=True)
class _SoftFusionResult:
    score_float: float = 0.0
    family_scores: dict[str, float] = field(default_factory=dict)
    noisy_or_score: float = 0.0
    contextual_modifier: float = 0.0
    single_family_cap_applied: bool = False
    applied_colocation_boost: float = 0.0


def _partition_findings(
    findings: list[FraudFinding],
    policy: FraudPolicy,
    hard_short_circuit_confidence: float,
) -> tuple[list[FraudFinding], dict[str, list[FraudFinding]], list[FraudFinding]]:
    hard_qualifying: list[FraudFinding] = []
    families: dict[str, list[FraudFinding]] = {}
    contextual: list[FraudFinding] = []

    for item in findings:
        eff_class = _effective_signal_class(item, policy)
        if eff_class == "hard" and item.confidence >= hard_short_circuit_confidence:
            hard_qualifying.append(item)
        elif eff_class == "contextual":
            contextual.append(item)
        else:
            # Corroborating signals + sub-threshold hard signals fall into corroborating fusion.
            fam = (item.signal_family or "general").strip() or "general"
            families.setdefault(fam, []).append(item)

    return hard_qualifying, families, contextual


def _compute_corroborating_fusion(
    families: dict[str, list[FraudFinding]],
    *,
    has_contextual: bool,
    has_hard: bool,
    has_colocation: bool,
    policy: FraudPolicy,
) -> _SoftFusionResult:
    base_survival = 1.0
    amp_survival = 1.0
    amp_factor = policy.contextual_amplification_factor if has_contextual else 1.0
    family_scores: dict[str, float] = {}

    for fam, fam_items in sorted(families.items()):
        collapsed = _damped_topk_collapse([f.confidence for f in fam_items])
        base_w = _resolve_family_weight(fam, fam_items, policy)
        eff_w = min(0.95, base_w * amp_factor)

        base_prob = min(0.99, max(0.0, base_w * collapsed))
        eff_prob = min(0.99, max(0.0, eff_w * collapsed))

        base_survival *= 1.0 - base_prob
        amp_survival *= 1.0 - eff_prob
        family_scores[fam] = round(100.0 * eff_prob, 2)

    base_noisy_or = 100.0 * (1.0 - base_survival)
    amp_noisy_or = 100.0 * (1.0 - amp_survival)
    contextual_modifier = round(amp_noisy_or - base_noisy_or, 2) if has_contextual else 0.0

    score_float = amp_noisy_or
    single_family_cap_applied = False
    # Single-family cap: 1 family alone can never inflate past single_family_cap (default 55).
    if len(families) == 1 and score_float > float(policy.single_family_cap):
        score_float = float(policy.single_family_cap)
        single_family_cap_applied = True

    applied_colocation_boost = 0.0
    # Spatial/field co-location boost when >= 2 independent families corroborate.
    if has_colocation and (len(families) >= 2 or has_hard):
        applied_colocation_boost = float(policy.colocation_boost)
        score_float += applied_colocation_boost

    return _SoftFusionResult(
        score_float=score_float,
        family_scores=family_scores,
        noisy_or_score=round(amp_noisy_or, 2),
        contextual_modifier=contextual_modifier,
        single_family_cap_applied=single_family_cap_applied,
        applied_colocation_boost=applied_colocation_boost,
    )


def _score_standalone_contextual(
    contextual: list[FraudFinding],
    policy: FraudPolicy,
) -> _SoftFusionResult:
    # Standalone contextual priors are strictly capped (default <= +10 -> auto_pass).
    ctx_collapsed = _damped_topk_collapse([f.confidence for f in contextual])
    ctx_points = min(
        float(policy.contextual_standalone_cap),
        round(float(policy.contextual_standalone_cap) * ctx_collapsed, 2),
    )
    return _SoftFusionResult(score_float=ctx_points, contextual_modifier=ctx_points)


def _compute_soft_fusion(
    families: dict[str, list[FraudFinding]],
    contextual: list[FraudFinding],
    *,
    has_hard: bool,
    has_colocation: bool,
    policy: FraudPolicy,
) -> _SoftFusionResult:
    if families:
        return _compute_corroborating_fusion(
            families,
            has_contextual=bool(contextual),
            has_hard=has_hard,
            has_colocation=has_colocation,
            policy=policy,
        )
    if contextual and not has_hard:
        return _score_standalone_contextual(contextual, policy)
    return _SoftFusionResult()


def _resolve_decision_band(short_circuit: bool, requires_four_eyes: bool) -> DecisionBand:
    if short_circuit:
        return "short_circuit_reject"
    if requires_four_eyes:
        return "four_eyes_review"
    return "auto_pass"


def score_findings(
    findings: list[FraudFinding],
    *,
    policy: FraudPolicy | None = None,
    has_colocation: bool = False,
    hard_short_circuit_confidence: float = 0.95,
) -> tuple[int, FraudSeverity, bool, bool, ScoreBreakdown]:
    """Compute calibrated two-tier banking risk score, flags, and auditable ``ScoreBreakdown``.

    Rules:
    - ``hard`` signals (``confidence >= 0.95``): floor ``score >= policy.hard_signal_floor`` (85),
      ``severity="critical"``, ``decision_band="short_circuit_reject"``,
      ``short_circuit_recommended=True``, ``requires_four_eyes=True``.
    - ``corroborating`` signals: per-family damped top-k collapse -> Noisy-OR across independent
      families -> single-family cap (``<= policy.single_family_cap``, 55) -> spatial/field
      co-location boost (``+policy.colocation_boost``, +15) -> soft-only cap
      (``<= policy.soft_only_cap``, 79 when ``policy.require_hard_signal_for_short_circuit=True``).
    - ``contextual`` signals: capped at ``+policy.contextual_standalone_cap`` (+10) alone
      (never triggers Four-Eyes on clean Canva invoices); amplifies corroborating weights by
      ``policy.contextual_amplification_factor`` (1.15x) when paired with corroborating signals.
    """
    pol = policy or get_default_policy("generic")

    if not findings:
        breakdown = ScoreBreakdown(
            policy_version=pol.policy_version,
            document_type=pol.document_type,
            decision_band="auto_pass",
            final_score=0,
        )
        return 0, "clean", False, False, breakdown

    hard_qualifying, families, contextual = _partition_findings(
        findings, pol, hard_short_circuit_confidence
    )
    has_hard = bool(hard_qualifying)
    soft = _compute_soft_fusion(
        families,
        contextual,
        has_hard=has_hard,
        has_colocation=has_colocation,
        policy=pol,
    )

    score_float = soft.score_float
    soft_short_circuit_cap_applied = False
    # Soft-only short-circuit guard: without a qualifying hard signal, cap at soft_only_cap (79).
    if (
        not has_hard
        and pol.require_hard_signal_for_short_circuit
        and score_float > float(pol.soft_only_cap)
    ):
        score_float = float(pol.soft_only_cap)
        soft_short_circuit_cap_applied = True

    # Deterministic hard signal floor (>= 85, short_circuit_reject).
    hard_signal_codes: list[str] = []
    if has_hard:
        hard_signal_codes = sorted({item.code for item in hard_qualifying})
        hard_floor = float(pol.hard_signal_floor) + min(
            15.0, 5.0 * max(0, len(hard_qualifying) - 1)
        )
        score_float = max(score_float, hard_floor)

    final_score = int(min(100, max(0, round(score_float))))
    short_circuit = has_hard or (
        (not pol.require_hard_signal_for_short_circuit)
        and final_score >= pol.short_circuit_threshold
    )
    requires_four_eyes = short_circuit or final_score >= pol.four_eyes_threshold
    decision_band = _resolve_decision_band(short_circuit, requires_four_eyes)
    severity = _score_to_severity(final_score, has_hard=has_hard)

    breakdown = ScoreBreakdown(
        policy_version=pol.policy_version,
        document_type=pol.document_type,
        decision_band=decision_band,
        hard_signal_codes=hard_signal_codes,
        hard_floor_applied=has_hard,
        corroborating_family_scores=soft.family_scores,
        noisy_or_score=round(min(100.0, max(0.0, soft.noisy_or_score)), 2),
        colocation_boost=round(min(100.0, max(0.0, soft.applied_colocation_boost)), 2),
        contextual_modifier=round(min(50.0, max(-50.0, soft.contextual_modifier)), 2),
        single_family_cap_applied=soft.single_family_cap_applied,
        soft_short_circuit_cap_applied=soft_short_circuit_cap_applied,
        final_score=final_score,
    )
    return final_score, severity, short_circuit, requires_four_eyes, breakdown
