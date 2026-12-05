"""Tenant directory response models."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repody_common.models import Name
from repody_common.tenant_identity import ClientRole, Email

MemberAuditAction = Literal[
    "tenant.member.invited",
    "tenant.member.updated",
    "tenant.member.password_reset",
    "tenant.member.removed",
]


class Tenant(BaseModel):
    account_id: str


class TenantPage(BaseModel):
    tenants: list[Tenant]
    next_offset: int | None


class TenantMember(BaseModel):
    id: str
    email: str
    first_name: str
    last_name: str
    enabled: bool
    created_at: datetime | None
    role: ClientRole | None


class TenantMemberPage(BaseModel):
    members: list[TenantMember]
    next_offset: int | None


class TenantMemberInvite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    email: Email
    first_name: Name = ""
    last_name: Name = ""
    role: ClientRole = "operator"


class TenantMemberChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: ClientRole | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if self.role is None and self.enabled is None:
            raise ValueError("Specify at least one of role or enabled.")
        return self


class TenantMemberCredential(BaseModel):
    user: TenantMember
    temporary_password: str = Field(
        repr=False, description="Temporary credential returned only by this operation."
    )
