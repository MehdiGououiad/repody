"""Tenant-scoped token roles on a multi-account deployment."""

from types import SimpleNamespace

import pytest

from repody_fraud.infra import auth
from repody_fraud.settings import get_settings


@pytest.mark.parametrize(
    ("roles", "groups", "allowed", "account"),
    [
        (["operator"], [], False, None),
        (["operator"], ["/client-a"], True, "client-a"),
        (["platform_admin"], [], True, None),
    ],
)
def test_user_scope_when_client_group_is_required(
    roles: list[str],
    groups: list[str],
    allowed: bool,
    account: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "require_client_group", True)
    fake_jwks = SimpleNamespace(
        get_signing_key_from_jwt=lambda _token: SimpleNamespace(key="fixture")
    )
    monkeypatch.setattr(auth, "_jwks", lambda _url: fake_jwks)
    claims = {
        "sub": "fixture-user",
        "typ": "Bearer",
        "realm_access": {"roles": roles},
        "groups": groups,
    }
    monkeypatch.setattr(auth.jwt, "decode", lambda *_args, **_kwargs: claims)

    user = auth.user_from_token("fixture")
    assert user.can("fraud:read") is allowed
    assert user.account == account
