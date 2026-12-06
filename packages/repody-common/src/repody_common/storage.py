"""Shared async S3-compatible object storage adapter for Repody services."""

import asyncio
from collections.abc import Iterable
from contextlib import closing
from itertools import batched
from typing import Any, BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

MISSING_BUCKET_CODES = frozenset({"404", "NoSuchBucket"})
MISSING_OBJECT_CODES = frozenset({"404", "NoSuchKey", "NoSuchBucket", "NotFound"})
ACCESS_DENIED_CODES = frozenset({"403", "AccessDenied"})
DELETE_BATCH_SIZE = 1000
S3_CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=30,
    retries={"mode": "standard", "max_attempts": 3},
    max_pool_connections=32,
)


class ObjectTooLargeError(ValueError):
    """The object exceeds the caller's read limit."""


class ObjectBucketNotAllowedError(ValueError):
    """The deployment does not permit reads from this bucket."""


class ObjectNotFoundError(LookupError):
    """The requested object or bucket does not exist in S3."""


class ObjectAccessDeniedError(PermissionError):
    """Object storage rejected access to the requested object."""


def _read_limited_body(response: dict[str, Any], max_bytes: int | None) -> bytes:
    with closing(response["Body"]) as body:
        if max_bytes is None:
            return body.read()
        if (response.get("ContentLength") or 0) > max_bytes:
            raise ObjectTooLargeError("Artifact exceeds the read limit.")
        data = body.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ObjectTooLargeError("Artifact exceeds the read limit.")
        return data


class S3ObjectStore:
    """Thread-safe boto3 S3 wrapper running blocking calls in ``asyncio.to_thread``."""

    def __init__(
        self,
        *,
        endpoint_url: str | None,
        region: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        source_buckets: Iterable[str] = (),
    ) -> None:
        self._bucket = bucket
        self._region = region
        self._source_buckets = {
            bucket,
            *(name.strip() for name in source_buckets if name.strip()),
        }
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=S3_CLIENT_CONFIG,
        )

    @property
    def bucket(self) -> str:
        return self._bucket

    def _create_bucket_sync(self) -> None:
        config = (
            {}
            if self._region in ("", "us-east-1")
            else {"CreateBucketConfiguration": {"LocationConstraint": self._region}}
        )
        try:
            self._client.create_bucket(Bucket=self._bucket, **config)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "BucketAlreadyOwnedByYou":
                raise

    def _ensure_bucket_sync(self) -> None:
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET_CODES:
                raise
            self._create_bucket_sync()

    async def ensure_bucket(self) -> None:
        """Create the configured bucket if it does not yet exist."""
        await asyncio.to_thread(self._ensure_bucket_sync)

    async def put_file(self, key: str, file: BinaryIO, content_type: str) -> None:
        """Upload a binary file using boto3's managed multipart transfer."""
        await asyncio.to_thread(
            self._client.upload_fileobj,
            file,
            self._bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        content_type: str,
        *,
        ensure_bucket_on_missing: bool = True,
    ) -> str:
        """Upload raw bytes to the configured bucket and return the bucket name."""

        def _put() -> None:
            try:
                self._client.put_object(
                    Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
                )
            except ClientError as exc:
                if (
                    not ensure_bucket_on_missing
                    or exc.response.get("Error", {}).get("Code") != "NoSuchBucket"
                ):
                    raise
                self._create_bucket_sync()
                self._client.put_object(
                    Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
                )

        await asyncio.to_thread(_put)
        return self._bucket

    async def get_bytes(
        self,
        key: str,
        *,
        bucket: str | None = None,
        max_bytes: int | None = None,
    ) -> bytes:
        """Download raw bytes from an allowed bucket, enforcing ``max_bytes`` when set."""
        source_bucket = bucket or self._bucket
        if source_bucket not in self._source_buckets:
            raise ObjectBucketNotAllowedError(
                "Artifact bucket is not configured for this deployment."
            )
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("Artifact read limit must be non-negative.")

        def _get() -> bytes:
            try:
                response = self._client.get_object(Bucket=source_bucket, Key=key)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code")
                if code in MISSING_OBJECT_CODES:
                    raise ObjectNotFoundError("Artifact object was not found.") from exc
                if code in ACCESS_DENIED_CODES:
                    raise ObjectAccessDeniedError("Artifact object access denied.") from exc
                raise
            return _read_limited_body(response, max_bytes)

        return await asyncio.to_thread(_get)

    async def delete_key(self, key: str, *, ignore_missing_bucket: bool = True) -> None:
        """Delete one object from the configured bucket."""
        try:
            await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if (
                not ignore_missing_bucket
                or exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET_CODES
            ):
                raise

    def _delete_batch_sync(self, keys: Iterable[str]) -> list[dict[str, str]]:
        objects = [{"Key": key} for key in keys]
        if not objects:
            return []
        return self._client.delete_objects(
            Bucket=self._bucket, Delete={"Objects": objects, "Quiet": True}
        ).get("Errors", [])

    async def delete_keys(self, keys: list[str]) -> list[dict[str, str]]:
        """Delete the given keys in S3 batches and return per-object failures."""

        def _delete() -> list[dict[str, str]]:
            errors: list[dict[str, str]] = []
            for batch in batched(keys, DELETE_BATCH_SIZE):
                errors.extend(self._delete_batch_sync(batch))
            return errors

        return await asyncio.to_thread(_delete) if keys else []

    async def delete_prefix_page(self, prefix: str, *, max_keys: int = 100) -> bool:
        """Delete up to ``max_keys`` objects under ``prefix``. Return whether none remain."""

        def _sweep() -> bool:
            page = self._client.list_objects_v2(
                Bucket=self._bucket, Prefix=prefix, MaxKeys=max_keys
            )
            keys = (item["Key"] for item in page.get("Contents", ()))
            if self._delete_batch_sync(keys):
                raise RuntimeError("Object storage did not delete all objects under prefix.")
            return not page.get("IsTruncated", False)

        try:
            return await asyncio.to_thread(_sweep)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET_CODES:
                raise
            return True
