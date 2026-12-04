"""Keycloak access-token verification and tenant scoping."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, generate_private_key

from repody_common import keycloak

ISSUER = "https://identity.example.test/realms/repody"
AUDIENCE = "repody-api"
ALLOWED_ROLES = frozenset({"operator", "platform_admin"})


@pytest.fixture(scope="module")
def private_key() -> RSAPrivateKey:
    return generate_private_key(public_exponent=65537, key_size=2_048)


@pytest.fixture(autouse=True)
def local_signing_key(monkeypatch: pytest.MonkeyPatch, private_key: RSAPrivateKey) -> None:
    signing_key = SimpleNamespace(key=private_key.public_key())
    jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _token: signing_key)
    monkeypatch.setattr(keycloak, "_jwks", lambda _url: jwks)


def signed_token(private_key: RSAPrivateKey, **overrides: object) -> str:
    claims = {
        "sub": "fixture-user",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "typ": "Bearer",
        **overrides,
    }
    return jwt.encode(claims, private_key, algorithm="RS256")


def identity(token: str, *, tenancy: keycloak.Tenancy = "shared") -> keycloak.KeycloakIdentity:
    return keycloak.verify_keycloak_identity(
        token,
        issuer=ISSUER,
        audience=AUDIENCE,
        jwks_url=None,
        allowed_roles=ALLOWED_ROLES,
        tenancy=tenancy,
    )


@pytest.mark.parametrize(
    ("role", "groups", "expected_roles", "client"),
    [
        # Shared: exactly one client group, or no role at all (fail closed).
        ("operator", [], frozenset(), None),
        ("operator", ["/root/client-B"], frozenset({"operator"}), "client-b"),
        ("operator", ["/root/client-B", "client-A"], frozenset(), None),
        ("operator", ["client-a", "/x/client-A"], frozenset({"operator"}), "client-a"),
        # A platform admin's scope is the platform, with or without a group.
        ("platform_admin", [], frozenset({"platform_admin"}), None),
        ("platform_admin", ["client-a"], frozenset({"platform_admin"}), None),
        ("unmapped", ["client-a"], frozenset(), "client-a"),
    ],
)
def test_verified_roles_are_scoped(
    private_key: RSAPrivateKey,
    role: str,
    groups: list[str],
    expected_roles: frozenset[str],
    client: str | None,
) -> None:
    user = identity(signed_token(private_key, realm_access={"roles": [role]}, groups=groups))
    assert user == keycloak.KeycloakIdentity(
        subject="fixture-user", roles=expected_roles, client=client
    )


def test_a_client_group_is_optional_in_single_tenant_mode(private_key: RSAPrivateKey) -> None:
    token = signed_token(private_key, realm_access={"roles": ["operator"]})
    assert identity(token, tenancy="single").roles == frozenset({"operator"})


def test_multiple_client_groups_fail_closed_in_single_tenant_mode(
    private_key: RSAPrivateKey,
) -> None:
    token = signed_token(
        private_key, realm_access={"roles": ["operator"]}, groups=["/client-a", "/client-b"]
    )
    assert identity(token, tenancy="single") == keycloak.KeycloakIdentity(
        subject="fixture-user", roles=frozenset(), client=None
    )


def test_malformed_claims_fail_safely_without_crashing(private_key: RSAPrivateKey) -> None:
    token = signed_token(private_key, realm_access="not-a-dict", groups="not-a-list")
    assert identity(token, tenancy="single") == keycloak.KeycloakIdentity(
        subject="fixture-user", roles=frozenset(), client=None
    )


def test_rejects_deprecated_require_client_group_without_tenancy(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("AUDIT_REQUIRE_CLIENT_GROUP=false\n", encoding="utf-8")
    with pytest.raises(
        ValueError, match="AUDIT_REQUIRE_CLIENT_GROUP was replaced by AUDIT_TENANCY"
    ):
        keycloak.reject_deprecated_tenancy_env("AUDIT_", {}, env_file=env_file)

    monkeypatch.setenv("AUDIT_REQUIRE_CLIENT_GROUP", "false")
    with pytest.raises(
        ValueError, match="AUDIT_REQUIRE_CLIENT_GROUP was replaced by AUDIT_TENANCY"
    ):
        keycloak.reject_deprecated_tenancy_env("AUDIT_", {}, env_file=None)

    # Allowed when the replacement AUDIT_TENANCY is explicitly configured.
    monkeypatch.setenv("AUDIT_TENANCY", "single")
    keycloak.reject_deprecated_tenancy_env("AUDIT_", {}, env_file=env_file)


@pytest.mark.parametrize(
    "claims", [{"typ": "ID"}, {"aud": "different-api"}, {"iss": "https://other.example.test"}]
)
def test_rejects_tokens_outside_the_configured_context(
    private_key: RSAPrivateKey, claims: dict[str, str]
) -> None:
    with pytest.raises(keycloak.InvalidTokenError):
        identity(signed_token(private_key, **claims))


def test_accepts_configured_issuer_aliases(private_key: RSAPrivateKey) -> None:
    alias = "http://localhost:8080/realms/repody"
    token = signed_token(private_key, iss=alias, realm_access={"roles": ["operator"]})
    user = keycloak.verify_keycloak_identity(
        token,
        issuer=ISSUER,
        issuer_aliases=[alias],
        audience=AUDIENCE,
        jwks_url=None,
        allowed_roles=ALLOWED_ROLES,
        tenancy="single",
    )
    assert user.subject == "fixture-user"
    assert user.roles == frozenset({"operator"})
