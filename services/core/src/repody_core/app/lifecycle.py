"""Allowed transitions for a Four-Eyes approval."""

from repody_core.schemas.approvals import ApprovalStatus

APPROVAL_TRANSITIONS: dict[ApprovalStatus, tuple[ApprovalStatus, ...]] = {
    "waiting_maker": ("waiting_checker", "rejected"),
    "returned_to_maker": ("waiting_checker", "rejected"),
    "waiting_checker": ("approved", "rejected", "returned_to_maker"),
    "approved": (),
    "rejected": (),
}


def assert_approval_transition(current: ApprovalStatus, target: ApprovalStatus) -> None:
    """Raise ``ValueError`` if transitioning an approval from ``current`` to ``target`` is invalid."""
    if target not in APPROVAL_TRANSITIONS[current]:
        raise ValueError(f"Invalid approval transition: {current} -> {target}.")
