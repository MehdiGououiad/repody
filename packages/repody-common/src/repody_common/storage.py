"""Shared async S3-compatible object storage adapter for Repody services."""

import asyncio
from collections.abc import Generator, Iterable
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Self

import boto3
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    IncompleteReadError,
    ReadTimeoutError,
    ResponseStreamingError,
)
from pydantic import SecretStr
from pydantic_settings import BaseSettings

MISSING_BUCKET_CODES = frozenset({"404", "NoSuchBucket"})
MISSING_OBJECT_CODES = frozenset({"404", "NoSuchKey", "NoSuchBucket", "NotFound"})
ACCESS_DENIED_CODES = frozenset({"403", "AccessDenied"})
S3_CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=30,
    retries={"mode": "standard", "max_attempts": 3},
    max_pool_connections=32,
)


class StorageUnavailableError(RuntimeError):
    """A transient storage failure after the SDK's own retries."""

    def __init__(self) -> None:
        super().__init__("Document storage is temporarily unavailable.")


@contextmanager
def _translate_outage() -> Generator[None]:
    try:
        yield
    except (
        ConnectionClosedError,
        ConnectTimeoutError,
        EndpointConnectionError,
        IncompleteReadError,
        ReadTimeoutError,
        ResponseStreamingError,
    ) as exc:
        raise StorageUnavailableError from exc
    except ClientError as exc:
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        code = exc.response.get("Error", {}).get("Code")
        if status in {408, 429, 500, 502, 503, 504} or code in {"SlowDown", "RequestTimeout"}:
            raise StorageUnavailableError from exc
        raise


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


class S3Settings(BaseSettings):
    """The S3 fields every service's settings share: each service subclasses it with its own env
    prefix (``REPODY_CORE_``, ``IDP_``, ``FRAUD_``)."""

    s3_endpoint_url: str = "http://localhost:8333"
    s3_region: str = "us-east-1"
    s3_access_key: str = "repody"
    s3_secret_key: SecretStr = SecretStr("")
    s3_bucket: str = "audit-documents"
    # Comma-separated buckets this service may also read (Core also deletes a case's files there).
    s3_source_buckets: str = ""


class S3ObjectStore:
    """Thread-safe boto3 S3 wrapper running blocking calls in ``asyncio.to_thread``."""

    @classmethod
    def from_settings(cls, settings: S3Settings) -> Self:
        return cls(
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key.get_secret_value(),
            bucket=settings.s3_bucket,
            source_buckets=settings.s3_source_buckets.split(","),
        )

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
        with _translate_outage():
            await asyncio.to_thread(self._ensure_bucket_sync)

    async def ping(self) -> bool:
        """Verify S3 endpoint reachability and credentials (a not-yet-created bucket is reachable)."""

        def _head() -> bool:
            try:
                self._client.head_bucket(Bucket=self._bucket)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in MISSING_BUCKET_CODES:
                    return True
                raise
            return True

        with _translate_outage():
            return await asyncio.to_thread(_head)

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

        with _translate_outage():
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

        with _translate_outage():
            return await asyncio.to_thread(_get)

    async def delete_key(
        self, key: str, *, bucket: str | None = None, ignore_missing_bucket: bool = True
    ) -> None:
        """Delete one object from the configured bucket, or from ``bucket`` when it is allowed."""
        target = bucket or self._bucket
        if target not in self._source_buckets:
            raise ObjectBucketNotAllowedError(
                "Artifact bucket is not configured for this deployment."
            )
        try:
            with _translate_outage():
                await asyncio.to_thread(self._client.delete_object, Bucket=target, Key=key)
        except ClientError as exc:
            if (
                not ignore_missing_bucket
                or exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET_CODES
            ):
                raise

    async def delete_prefix(self, prefix: str) -> int:
        """Delete every object under ``prefix``, in the configured bucket and the source buckets."""
        if not prefix:
            raise ValueError("Deleting needs a prefix.")

        def _delete() -> int:
            deleted = 0
            pages = self._client.get_paginator("list_objects_v2")
            for bucket in sorted(self._source_buckets):
                try:
                    for page in pages.paginate(Bucket=bucket, Prefix=prefix):
                        for item in page.get("Contents", []):
                            self._client.delete_object(Bucket=bucket, Key=item["Key"])
                            deleted += 1
                except ClientError as exc:
                    if exc.response.get("Error", {}).get("Code") not in MISSING_BUCKET_CODES:
                        raise
            return deleted

        with _translate_outage():
            return await asyncio.to_thread(_delete)

    async def delete_older_than(self, prefix: str, age: timedelta) -> int:
        """Delete the objects under ``prefix`` last written more than ``age`` ago."""
        if not prefix:
            raise ValueError("Deleting by age needs a prefix.")
        written_before = datetime.now(UTC) - age

        def _delete() -> int:
            deleted = 0
            pages = self._client.get_paginator("list_objects_v2")
            for page in pages.paginate(Bucket=self._bucket, Prefix=prefix):
                for item in page.get("Contents", []):
                    if item["LastModified"] < written_before:
                        self._client.delete_object(Bucket=self._bucket, Key=item["Key"])
                        deleted += 1
            return deleted

        with _translate_outage():
            return await asyncio.to_thread(_delete)
