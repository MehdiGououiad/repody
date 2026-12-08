"""S3-compatible object storage for the ``repody_fraud`` worker."""

from functools import cache

from repody_common.storage import S3ObjectStore
from repody_fraud.settings import get_settings


@cache
def get_s3_storage() -> S3ObjectStore:
    """The worker's object store (one boto3 client, created on first use)."""
    return S3ObjectStore.from_settings(get_settings())
