from repody_common.fairness import account_group, at_most, per_account_concurrency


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


def test_at_most_puts_every_run_in_one_group() -> None:
    strategy = at_most("repody-idp-model", 4)
    assert (strategy.expression, strategy.max_runs) == ("'repody-idp-model'", 4)
    assert strategy.is_tenant_scoped
