"""Pure domain caller identity and RBAC matrix for ``repody_core``."""

from dataclasses import dataclass
from typing import Literal

type Permission = Literal[
    "case:read",
    "case:write",
    "case:delete",
    "workflow:publish",
    "workflow:delete",
    "credits:read",
    "credits:grant",
    "approval:read",
    "approval:make",
    "approval:check",
    "audit:read",
    "audit:verify",
    "team:manage",
    "clients:manage",
]


def _grant(*permissions: Permission) -> frozenset[Permission]:
    return frozenset(permissions)


# Verifying the hash chain is read-only, and RLS limits it to the caller's own account, so every
# role that reads the audit trail may verify it (an auditor's main task).
_READ = _grant("case:read", "approval:read", "audit:read", "audit:verify")
_MAKE = _grant("case:write", "credits:read", "approval:make")
# A published workflow decides for every later case, so a Maker drafts it and an admin publishes it.
_ADMIN = _grant(
    "approval:check", "case:delete", "workflow:publish", "workflow:delete", "team:manage"
)

CORE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    "viewer": _READ,
    "operator": _READ | _MAKE,
    "checker": _READ | _grant("approval:check"),
    "admin": _READ | _MAKE | _ADMIN,
    "platform_admin": _READ | _MAKE | _ADMIN | _grant("credits:grant", "clients:manage"),
}


@dataclass(frozen=True, slots=True)
class CoreUser:
    """Authenticated caller identity."""

    subject: str
    roles: frozenset[str]
    client: str | None = None
    name: str | None = None

    def can(self, permission: Permission) -> bool:
        """Whether any of the caller's roles grants ``permission``."""
        return permission in self.permissions

    @property
    def permissions(self) -> frozenset[Permission]:
        """Every permission the caller's roles grant."""
        return frozenset().union(*(CORE_PERMISSIONS.get(role, ()) for role in self.roles))

    @property
    def is_platform_admin(self) -> bool:
        """Whether the caller holds platform-wide administrative scope."""
        return "platform_admin" in self.roles

    @property
    def account(self) -> str | None:
        """Tenant account scope (None for platform admins)."""
        if self.is_platform_admin:
            return None
        return self.client


DEV_USER = CoreUser(subject="dev-local", roles=frozenset({"platform_admin"}))
