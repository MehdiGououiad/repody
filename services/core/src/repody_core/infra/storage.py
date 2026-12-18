"""S3 adapter for source documents and module artifacts served by Core."""

from functools import cache

from repody_common.storage import S3ObjectStore
from repody_core.settings import get_settings


class S3CaseStorage:
    def __init__(self) -> None:
        self._store = S3ObjectStore.from_settings(get_settings())

    async def put(self, key: str, data: bytes, mime_type: str) -> str:
        return await self._store.put_bytes(key, data, mime_type)

    async def get(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        return await self._store.get_bytes(key, bucket=bucket, max_bytes=max_bytes)

    async def delete_prefix(self, prefix: str) -> int:
        """Delete every file under ``prefix``, in Core's bucket and the modules' buckets."""
        return await self._store.delete_prefix(prefix)

    async def delete(self, key: str, *, bucket: str | None = None) -> None:
        await self._store.delete_key(key, bucket=bucket, ignore_missing_bucket=False)

    async def ping(self) -> bool:
        return await self._store.ping()


@cache
def get_case_storage() -> S3CaseStorage:
    return S3CaseStorage()
