"""Pure domain caller identity and RBAC matrix for ``repody_core``."""

from dataclasses import dataclass

_CREDITS_READ = "credits:read"

CORE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"case:read", "approval:read", "audit:read"}),
    "operator": frozenset(
        {
            "case:read",
            "case:write",
            _CREDITS_READ,
            "approval:read",
            "approval:make",
            "audit:read",
        }
    ),
    "checker": frozenset(
        {
            "case:read",
            "approval:read",
            "approval:check",
            "audit:read",
        }
    ),
    "admin": frozenset(
        {
            "case:read",
            "case:write",
            "workflow:delete",
            _CREDITS_READ,
            "approval:read",
            "approval:make",
            "approval:check",
            "audit:read",
        }
    ),
    "platform_admin": frozenset(
        {
            "case:read",
            "case:write",
            "workflow:delete",
            _CREDITS_READ,
            "approval:read",
            "approval:make",
            "approval:check",
            "audit:read",
            "audit:verify",
            "credits:grant",
            "clients:manage",
        }
    ),
}


@dataclass(frozen=True, slots=True)
class CoreUser:
    """Authenticated caller identity."""

    subject: str
    roles: frozenset[str]
    client: str | None = None

    def can(self, permission: str) -> bool:
        """Whether any of the caller's roles grants ``permission``."""
        return any(permission in CORE_PERMISSIONS.get(role, ()) for role in self.roles)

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
