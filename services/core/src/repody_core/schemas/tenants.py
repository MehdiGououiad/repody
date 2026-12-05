"""Tenant directory response models."""

from datetime import datetime

from pydantic import BaseModel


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


class TenantMemberPage(BaseModel):
    members: list[TenantMember]
    next_offset: int | None
