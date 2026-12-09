from repody_common.fairness import account_group, per_account_concurrency


def test_account_group_keys_runs_by_account_under_a_prefix() -> None:
    key = account_group("repody-idp")
    assert "'repody-idp:account:' + input.account_id" in key
    assert key.endswith("'repody-idp:system'")


def test_per_account_concurrency_serves_accounts_in_turn() -> None:
    (strategy,) = per_account_concurrency("repody-fraud-per-account", 4)
    assert strategy.max_runs == 4
    assert strategy.strategy == "GROUP_ROUND_ROBIN"
    assert strategy.is_tenant_scoped
    assert strategy.expression == account_group("repody-fraud-per-account")
