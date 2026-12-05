"""Shared input types for tenant member administration."""

from typing import Annotated, Literal

from pydantic import StringConstraints

ClientRole = Literal["viewer", "operator", "admin"]
CLIENT_ROLES: tuple[ClientRole, ...] = ("viewer", "operator", "admin")
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]
