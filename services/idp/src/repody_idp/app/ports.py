"""Object storage port for ``repody_idp`` use cases."""

from datetime import timedelta
from typing import Protocol


class ReportStorage(Protocol):
    """S3-compatible object storage: source files in, JSON extraction reports out."""

    @property
    def bucket(self) -> str: ...

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> str: ...

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes: ...

    async def delete_older_than(self, prefix: str, age: timedelta) -> int: ...
