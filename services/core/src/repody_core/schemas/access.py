"""Public intake and platform administrator decisions."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from repody_common.models import CamelModel
from repody_common.tenant_identity import CLIENT_SLUG, ClientRole, Email
from repody_core.schemas.tenants import TenantMemberCredential

AccessStatus = Literal["new", "provisioning", "approved", "declined"]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]


class AccessRequestInput(CamelModel):
    """The existing public contact form's wire contract."""

    model_config = ConfigDict(hide_input_in_errors=True)

    name: Short
    email: Email
    company: Short
    sector: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] = ""
    message: Message = ""
    locale: Literal["fr", "en"] = "fr"
    consent: Literal[True]
    turnstile_token: str = Field("", max_length=2048, repr=False)


class AccessRequestView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    email: str
    company: str
    sector: str
    message: str
    locale: str
    status: AccessStatus
    note: str
    account_id: str | None
    decided_by: str | None
    created_at: datetime
    decided_at: datetime | None


class ApproveAccessRequest(BaseModel):
    slug: str = Field(pattern=CLIENT_SLUG)
    role: ClientRole = "admin"
    credits: int = Field(default=200, ge=0, le=100_000)


class DeclineAccessRequest(BaseModel):
    note: Message = ""


class AccessApproval(BaseModel):
    request: AccessRequestView
    user_id: str
    invited: TenantMemberCredential | None = None
