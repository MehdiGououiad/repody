"""S3 adapter for source documents and module artifacts served by Core."""

from functools import cache

from repody_common.storage import S3ObjectStore
from repody_core.settings import get_settings


class S3CaseStorage:
    def __init__(self) -> None:
        settings = get_settings()
        self._store = S3ObjectStore(
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key.get_secret_value(),
            bucket=settings.s3_bucket,
            source_buckets=settings.s3_source_buckets.split(","),
        )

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

    async def delete(self, key: str) -> None:
        await self._store.delete_key(key, ignore_missing_bucket=False)


@cache
def get_case_storage() -> S3CaseStorage:
    return S3CaseStorage()
