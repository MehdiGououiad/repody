"""S3 adapter for source documents uploaded with a Case."""

import asyncio
from functools import cache

import boto3
from botocore.exceptions import ClientError

from repody_core.settings import get_settings


class S3CaseStorage:
    def __init__(self) -> None:
        settings = get_settings()
        self._bucket = settings.s3_bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        )

    async def put(self, key: str, data: bytes, mime_type: str) -> str:
        def put() -> None:
            try:
                self._client.put_object(
                    Bucket=self._bucket, Key=key, Body=data, ContentType=mime_type
                )
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "NoSuchBucket":
                    raise
                try:
                    config = (
                        {}
                        if get_settings().s3_region == "us-east-1"
                        else {
                            "CreateBucketConfiguration": {
                                "LocationConstraint": get_settings().s3_region
                            }
                        }
                    )
                    self._client.create_bucket(Bucket=self._bucket, **config)
                except ClientError as create_error:
                    if (
                        create_error.response.get("Error", {}).get("Code")
                        != "BucketAlreadyOwnedByYou"
                    ):
                        raise
                self._client.put_object(
                    Bucket=self._bucket, Key=key, Body=data, ContentType=mime_type
                )

        await asyncio.to_thread(put)
        return self._bucket

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)


@cache
def get_case_storage() -> S3CaseStorage:
    return S3CaseStorage()
