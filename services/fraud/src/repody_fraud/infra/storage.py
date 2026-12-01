"""S3-compatible object storage adapter for ``repody_fraud``."""

import asyncio
import io
import re
from contextlib import closing
from functools import lru_cache
from typing import Any

import boto3
from botocore.exceptions import ClientError

from repody_fraud.schemas.analyses import evidence_storage_prefix
from repody_fraud.settings import get_settings

MISSING_BUCKET = {"404", "NoSuchBucket"}


class S3ArtifactStorage:
    """Thread-safe boto3 S3 wrapper running blocking calls in ``asyncio.to_thread``."""

    def __init__(self) -> None:
        settings = get_settings()
        self._bucket = settings.s3_bucket
        self._source_buckets = {
            self._bucket,
            *(name.strip() for name in settings.s3_source_buckets.split(",") if name.strip()),
        }
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        )

    async def ensure_bucket(self) -> None:
        """Create the bucket if missing."""

        def _ensure() -> None:
            try:
                self._client.head_bucket(Bucket=self._bucket)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET:
                    raise
                self._client.create_bucket(Bucket=self._bucket)

        await asyncio.to_thread(_ensure)

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(
            self._client.upload_fileobj,
            io.BytesIO(data),
            self._bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )

    async def get_bytes(
        self, key: str, *, bucket: str | None = None, max_bytes: int | None = None
    ) -> bytes:
        source_bucket = bucket or self._bucket
        if source_bucket not in self._source_buckets:
            raise ValueError("Artifact bucket is not configured for this deployment.")

        def _get() -> bytes:
            response = self._client.get_object(Bucket=source_bucket, Key=key)
            with closing(response["Body"]) as body:
                if max_bytes is None:
                    return body.read()
                if response.get("ContentLength", 0) > max_bytes:
                    raise ValueError("Artifact exceeds the read limit.")
                data = body.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ValueError("Artifact exceeds the read limit.")
                return data

        return await asyncio.to_thread(_get)

    async def delete(self, key: str) -> None:
        """Remove a temporary object from the Fraud bucket."""
        try:
            await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET:
                raise

    async def delete_attempt_evidence(self, attempt_id: str) -> bool:
        """Delete one page from an abandoned attempt. Return whether the prefix is empty."""
        if re.fullmatch(r"frd-[0-9a-f]{32}", attempt_id) is None:
            raise ValueError("Invalid Fraud attempt ID.")

        def sweep() -> bool:
            page = self._client.list_objects_v2(
                Bucket=self._bucket, Prefix=evidence_storage_prefix(attempt_id), MaxKeys=100
            )
            objects = [{"Key": item["Key"]} for item in page.get("Contents", ())]
            if objects:
                deleted = self._client.delete_objects(
                    Bucket=self._bucket, Delete={"Objects": objects, "Quiet": True}
                )
                if deleted.get("Errors"):
                    raise RuntimeError("Object storage did not delete all attempt evidence.")
            # A later pass lists the first remaining page after these deletions.
            return not page.get("IsTruncated", False)

        try:
            return await asyncio.to_thread(sweep)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET:
                raise
            return True


@lru_cache
def get_s3_storage() -> S3ArtifactStorage:
    """Return cached S3 storage adapter."""
    return S3ArtifactStorage()
