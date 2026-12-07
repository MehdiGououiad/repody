"""Allowed state transitions for Four-Eyes approvals."""

from typing import Literal

ApprovalState = Literal[
    "waiting_maker",
    "waiting_checker",
    "approved",
    "rejected",
    "returned_to_maker",
]

APPROVAL_TRANSITIONS: dict[ApprovalState, tuple[ApprovalState, ...]] = {
    "waiting_maker": ("waiting_checker", "rejected"),
    "returned_to_maker": ("waiting_checker", "rejected"),
    "waiting_checker": ("approved", "rejected", "returned_to_maker"),
    "approved": (),
    "rejected": (),
}


def assert_approval_transition(current: ApprovalState, target: ApprovalState) -> None:
    """Raise ``ValueError`` if transitioning an approval from ``current`` to ``target`` is invalid."""
    if target not in APPROVAL_TRANSITIONS[current]:
        raise ValueError(f"Invalid approval transition: {current} -> {target}.")
