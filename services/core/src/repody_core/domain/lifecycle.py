"""Allowed state transitions for Four-Eyes approvals."""

from typing import Literal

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
