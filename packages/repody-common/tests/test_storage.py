"""Unit tests for the shared S3ObjectStore adapter."""

import io
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any, Self

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

from repody_common import storage as storage_mod


class _FakeBody(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.closed_flag = False

    def close(self) -> None:
        self.closed_flag = True
        super().close()


class _FakeS3Client:
    def __init__(self) -> None:
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], bytes] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.fail_create_with_owned = False
        self.last_body: _FakeBody | None = None
        self.reported_length: int | None = None
        self.denied_key: str | None = None
        self.written: dict[str, datetime] = {}

    def head_bucket(self, **kwargs: Any) -> None:
        bucket = str(kwargs["Bucket"])
        if bucket not in self.buckets:
            raise ClientError({"Error": {"Code": "404"}}, "HeadBucket")

    def create_bucket(self, **kwargs: Any) -> None:
        bucket = str(kwargs["Bucket"])
        self.create_calls.append(dict(kwargs))
        if self.fail_create_with_owned:
            self.buckets.add(bucket)
            raise ClientError({"Error": {"Code": "BucketAlreadyOwnedByYou"}}, "CreateBucket")
        self.buckets.add(bucket)

    def put_object(self, **kwargs: Any) -> None:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        if bucket not in self.buckets:
            raise ClientError({"Error": {"Code": "NoSuchBucket"}}, "PutObject")
        self.objects[(bucket, key)] = bytes(kwargs["Body"])

    def delete_object(self, **kwargs: Any) -> None:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        if bucket not in self.buckets:
            raise ClientError({"Error": {"Code": "NoSuchBucket"}}, "DeleteObject")
        self.objects.pop((bucket, key), None)

    def get_paginator(self, operation: str) -> Self:
        assert operation == "list_objects_v2"
        return self

    def paginate(self, **kwargs: Any) -> Generator[dict[str, Any]]:
        """One object a page, and an empty last one."""
        for bucket, key in sorted(self.objects):
            if bucket == kwargs["Bucket"] and key.startswith(kwargs["Prefix"]):
                written = self.written.get(key, datetime.now(UTC))
                yield {"Contents": [{"Key": key, "LastModified": written}]}
        yield {}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        bucket = str(kwargs["Bucket"])
        key = str(kwargs["Key"])
        if key == self.denied_key:
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        if (bucket, key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        data = self.objects[(bucket, key)]
        self.last_body = _FakeBody(data)
        return {"Body": self.last_body, "ContentLength": self.reported_length}


def _make_store(
    monkeypatch: pytest.MonkeyPatch,
    *,
    region: str = "eu-west-1",
    source_buckets: tuple[str, ...] = (),
) -> tuple[storage_mod.S3ObjectStore, _FakeS3Client]:
    fake = _FakeS3Client()
    monkeypatch.setattr(storage_mod.boto3, "client", lambda *_a, **_kw: fake)
    store = storage_mod.S3ObjectStore(
        endpoint_url="http://minio:9000",
        region=region,
        access_key="k",
        secret_key="s",
        bucket="primary",
        source_buckets=source_buckets,
    )
    return store, fake


@pytest.mark.parametrize(
    "error",
    [
        EndpointConnectionError(endpoint_url="http://storage.internal/private-key"),
        ClientError({"ResponseMetadata": {"HTTPStatusCode": 503}}, "PutObject"),
        ClientError({"Error": {"Code": "SlowDown"}}, "PutObject"),
    ],
)
async def test_upload_outage_preserves_cause_only_for_operators(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    store, fake = _make_store(monkeypatch)

    def fail(**_kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(fake, "put_object", fail)
    with pytest.raises(storage_mod.StorageUnavailableError) as caught:
        await store.put_bytes("private-key", b"data", "application/pdf")
    assert caught.value.__cause__ is error
    assert "private-key" not in str(caught.value)


async def test_timeout_during_download_closes_body(monkeypatch: pytest.MonkeyPatch) -> None:
    store, fake = _make_store(monkeypatch)
    await store.put_bytes("doc", b"data", "application/pdf")

    def timeout(*_args: Any) -> bytes:
        raise ReadTimeoutError(endpoint_url="http://storage.internal/doc")

    monkeypatch.setattr(_FakeBody, "read", timeout)
    with pytest.raises(storage_mod.StorageUnavailableError):
        await store.get_bytes("doc")
    assert fake.last_body is not None
    assert fake.last_body.closed_flag


async def test_ensure_bucket_passes_location_constraint_and_handles_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch, region="eu-west-1")
    fake.fail_create_with_owned = True
    await store.ensure_bucket()
    assert fake.create_calls == [
        {"Bucket": "primary", "CreateBucketConfiguration": {"LocationConstraint": "eu-west-1"}}
    ]


async def test_put_bytes_creates_missing_bucket_and_get_enforces_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch, region="us-east-1", source_buckets=("shared",))
    bucket = await store.put_bytes("doc.bin", b"abcdef", "application/octet-stream")
    assert bucket == "primary"
    assert fake.create_calls == [{"Bucket": "primary"}]

    assert await store.get_bytes("doc.bin", max_bytes=6) == b"abcdef"
    assert fake.last_body is not None
    assert fake.last_body.closed_flag

    with pytest.raises(ValueError, match="non-negative"):
        await store.get_bytes("doc.bin", max_bytes=-1)
    fake.reported_length = 6
    with pytest.raises(storage_mod.ObjectTooLargeError, match="read limit"):
        await store.get_bytes("doc.bin", max_bytes=5)
    assert fake.last_body.closed_flag
    with pytest.raises(storage_mod.ObjectBucketNotAllowedError, match="not configured"):
        await store.get_bytes("doc.bin", bucket="unauthorized")


async def test_inaccurate_content_length_still_enforces_limit_and_delete_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch)
    await store.put_bytes("doc.pdf", b"pdf", "application/pdf")
    assert await store.get_bytes("doc.pdf", max_bytes=3) == b"pdf"

    fake.reported_length = 1
    with pytest.raises(storage_mod.ObjectTooLargeError, match="read limit"):
        await store.get_bytes("doc.pdf", max_bytes=2)
    assert fake.last_body is not None
    assert fake.last_body.closed_flag

    await store.delete_key("doc.pdf")
    with pytest.raises(storage_mod.ObjectNotFoundError):
        await store.get_bytes("doc.pdf")


async def test_get_bytes_maps_missing_and_access_denied_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch)
    fake.denied_key = "secret.pdf"
    with pytest.raises(storage_mod.ObjectNotFoundError):
        await store.get_bytes("missing.pdf")
    with pytest.raises(storage_mod.ObjectAccessDeniedError):
        await store.get_bytes("secret.pdf")


async def test_deleting_a_prefix_covers_the_source_buckets_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch, source_buckets=("previews",))
    for key in ("cases/1/a.pdf", "cases/1/rules/b.json", "cases/10/a.pdf"):
        await store.put_bytes(key, b"x", "application/json")
    fake.buckets.add("previews")
    fake.objects[("previews", "cases/1/preview.webp")] = fake.objects[
        (store.bucket, "cases/1/a.pdf")
    ]
    assert await store.delete_prefix("cases/1/") == 3
    assert [key for _, key in fake.objects] == ["cases/10/a.pdf"]
    assert await store.delete_prefix("cases/1/") == 0
    with pytest.raises(ValueError, match="prefix"):
        await store.delete_prefix("")


async def test_only_old_objects_under_the_prefix_are_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch)
    for key in ("work/old-1", "work/old-2", "work/new", "reports/old"):
        await store.put_bytes(key, b"x", "application/json")
        if "old" in key:
            fake.written[key] = datetime.now(UTC) - timedelta(days=2)
    assert await store.delete_older_than("work/", timedelta(days=1)) == 2
    assert sorted(key for _, key in fake.objects) == ["reports/old", "work/new"]
    with pytest.raises(ValueError, match="prefix"):
        await store.delete_older_than("", timedelta(days=1))
