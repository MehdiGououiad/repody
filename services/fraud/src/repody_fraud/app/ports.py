"""The object storage port: source files in, page previews out."""

from typing import Protocol


class ArtifactStorage(Protocol):
    """S3-compatible object storage."""

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes: ...
