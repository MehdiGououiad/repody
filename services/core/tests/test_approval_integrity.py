"""Decision checks run without Hatchet, storage or a database."""

import pytest

from repody_core.domain.hashing import canonical_sha256
from repody_core.domain.lifecycle import approval_is_intact


@pytest.mark.parametrize(
    ("maker", "checker", "amount", "expected"),
    [
        ("alice", "bob", 10, True),
        ("alice", "alice", 10, False),
        (None, "bob", 10, False),
        ("alice", None, 10, False),
        ("alice", "bob", 11, False),
    ],
)
def test_only_independent_review_of_the_recorded_snapshot_can_resume_a_run(
    maker: str | None, checker: str | None, amount: int, expected: bool
) -> None:
    assert (
        approval_is_intact(
            maker_sub=maker,
            checker_sub=checker,
            payload={"amount": amount},
            digest=canonical_sha256({"amount": 10}),
        )
        is expected
    )
