"""Fair queueing between accounts for the agents' Hatchet tasks.

Every agent task input carries ``account_id`` (``contracts.py``). Each agent groups its runs by
that account and serves the groups in turn, so one account's batch cannot hold every slot; runs
without an account (Core's own) share one group. https://docs.hatchet.run/v1/concurrency.md
"""

from hatchet_sdk import ConcurrencyStrategy


def account_group(prefix: str) -> str:
    """A CEL key over the task input: ``<prefix>:account:<id>``, or ``<prefix>:system``.

    The prefix keeps keys apart where Hatchet shares them between tasks (dynamic rate-limit keys
    are global: https://docs.hatchet.run/v1/rate-limits.md).
    """
    return (
        "has(input.account_id) && input.account_id != null && input.account_id != '' "
        f"? '{prefix}:account:' + input.account_id : '{prefix}:system'"
    )


def per_account_concurrency(name: str, max_runs: int) -> list[ConcurrencyStrategy]:
    """At most ``max_runs`` runs in progress per account, accounts served round-robin."""
    return [
        ConcurrencyStrategy(
            expression=account_group(name),
            max_runs=max_runs,
            strategy="GROUP_ROUND_ROBIN",
            name=name,
            is_tenant_scoped=True,
        )
    ]


def at_most(name: str, max_runs: int) -> ConcurrencyStrategy:
    """At most ``max_runs`` runs in progress in all, whatever the account."""
    return ConcurrencyStrategy(
        expression=f"'{name}'",
        max_runs=max_runs,
        strategy="GROUP_ROUND_ROBIN",
        name=name,
        is_tenant_scoped=True,
    )
