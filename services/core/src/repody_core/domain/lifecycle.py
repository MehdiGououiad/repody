"""Allowed state transitions for Four-Eyes approvals."""

from typing import Any, Literal

from repody_core.domain.hashing import canonical_sha256

# These top-level references come only from recorded pipeline results.
REVIEW_EVIDENCE_FIELDS = frozenset({"idp_report_ids", "fraud_analysis_id"})

ApprovalState = Literal[
    "waiting_maker",
    "waiting_checker",
    "approved",
    "rejected",
    "returned_to_maker",
    "cancelled",
]
# Not decided yet: the states a run can leave its approval in when it ends another way.
OPEN_APPROVAL_STATES: tuple[ApprovalState, ...] = (
    "waiting_maker",
    "returned_to_maker",
    "waiting_checker",
)

APPROVAL_TRANSITIONS: dict[ApprovalState, tuple[ApprovalState, ...]] = {
    "waiting_maker": ("waiting_checker", "rejected", "cancelled"),
    "returned_to_maker": ("waiting_checker", "rejected", "cancelled"),
    "waiting_checker": ("approved", "rejected", "returned_to_maker", "cancelled"),
    "approved": (),
    "rejected": (),
    "cancelled": (),  # its run ended (cancelled or failed) before anyone decided
}


def assert_approval_transition(current: ApprovalState, target: ApprovalState) -> None:
    """Raise ``ValueError`` if transitioning an approval from ``current`` to ``target`` is invalid."""
    if target not in APPROVAL_TRANSITIONS[current]:
        raise ValueError(f"Invalid approval transition: {current} -> {target}.")


def approval_is_intact(
    *, maker_sub: str | None, checker_sub: str | None, payload: dict[str, Any], digest: str
) -> bool:
    """Only two distinct reviewers can authorize the exact snapshot that was recorded."""
    return (
        bool(maker_sub)
        and bool(checker_sub)
        and maker_sub != checker_sub
        and canonical_sha256(payload) == digest
    )
