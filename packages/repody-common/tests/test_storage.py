"""Unit tests for the shared S3ObjectStore adapter."""

import io
from typing import Any, BinaryIO

import pytest
from botocore.exceptions import ClientError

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
        self.delete_batches: list[list[str]] = []
        self.upload_content_type: str | None = None
        self.denied_key: str | None = None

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

    def upload_fileobj(
        self,
        file: BinaryIO,
        bucket: str,
        key: str,
        **kwargs: dict[str, str],
    ) -> None:
        self.objects[(bucket, key)] = file.read()
        self.upload_content_type = kwargs["ExtraArgs"]["ContentType"]

    def delete_objects(self, **kwargs: Any) -> dict[str, Any]:
        bucket = str(kwargs["Bucket"])
        keys = [obj["Key"] for obj in kwargs["Delete"]["Objects"]]
        self.delete_batches.append(keys)
        errors = []
        for key in keys:
            if key == self.denied_key:
                errors.append({"Key": key, "Code": "AccessDenied"})
            else:
                self.objects.pop((bucket, key), None)
        return {"Errors": errors}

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


async def test_managed_upload_and_inaccurate_content_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch)
    await store.put_file("doc.pdf", io.BytesIO(b"pdf"), "application/pdf")
    assert fake.upload_content_type == "application/pdf"
    assert await store.get_bytes("doc.pdf", max_bytes=3) == b"pdf"

    fake.reported_length = 1
    with pytest.raises(storage_mod.ObjectTooLargeError, match="read limit"):
        await store.get_bytes("doc.pdf", max_bytes=2)
    assert fake.last_body is not None
    assert fake.last_body.closed_flag


async def test_delete_keys_batches_and_returns_per_key_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch)
    fake.denied_key = "doc-2"
    keys = [f"doc-{i}" for i in range(1001)]

    assert await store.delete_keys([]) == []
    assert await store.delete_keys(keys) == [{"Key": "doc-2", "Code": "AccessDenied"}]
    assert fake.delete_batches == [keys[:1000], keys[1000:]]


async def test_get_bytes_maps_missing_and_access_denied_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, fake = _make_store(monkeypatch)
    fake.denied_key = "secret.pdf"
    with pytest.raises(storage_mod.ObjectNotFoundError):
        await store.get_bytes("missing.pdf")
    with pytest.raises(storage_mod.ObjectAccessDeniedError):
        await store.get_bytes("secret.pdf")
