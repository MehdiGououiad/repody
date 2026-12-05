"""Public credit grant receipts and current account totals."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class CreditGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    account_id: str = Field(min_length=1, max_length=128)
    amount: Annotated[int, Field(strict=True, gt=0, le=10**9)]
    note: str = Field(min_length=1, max_length=500)


class CreditGrant(CreditGrantRequest):
    model_config = ConfigDict(from_attributes=True)

    id: str
    actor_sub: str
    created_at: datetime


class AccountUsage(BaseModel):
    account_id: str | None
    balance: int = 0
    held: int = 0
    available: int = 0
    credits_granted: int = 0
    pages_charged: int = 0
    extraction_stages: int = 0


class CreditUsage(BaseModel):
    accounts: list[AccountUsage]
