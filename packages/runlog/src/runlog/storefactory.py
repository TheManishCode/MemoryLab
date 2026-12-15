"""Choosing the object store from one setting.

`MEMORYLAB_OBJECT_STORE` is either a filesystem path (the default everywhere, and what the local stack and the tests
use) or `s3://<bucket>`. An S3 bucket takes its endpoint, region and credentials from the standard AWS environment
variables plus `MEMORYLAB_S3_ENDPOINT`, which is how a local S3-compatible server such as MinIO is pointed at. Anything
else is refused at start rather than falling back to a directory nobody meant to write to.

The local path stays dependency-free: boto3 is imported only on the S3 branch.
"""

import os
from collections.abc import Mapping

from .store import ObjectStore, StoreError

S3_SCHEME = "s3://"
ENDPOINT_ENV = "MEMORYLAB_S3_ENDPOINT"


def open_store(spec: str, environ: Mapping[str, str] | None = None) -> ObjectStore:
    """The store `spec` names: a directory path, or `s3://bucket` for an S3-compatible bucket."""
    env = os.environ if environ is None else environ
    if not isinstance(spec, str) or not spec.strip():
        raise StoreError("MEMORYLAB_OBJECT_STORE is empty: give a directory path or s3://bucket")
    if "://" in spec and not spec.startswith(S3_SCHEME):
        raise StoreError(f"unknown store scheme in {spec!r}: only a directory path and s3://<bucket> are supported")
    if not spec.startswith(S3_SCHEME):
        from .store import LocalObjectStore

        return LocalObjectStore(spec)
    bucket = spec[len(S3_SCHEME):].strip("/")
    if not bucket or "/" in bucket:
        raise StoreError(f"not a bucket name: {spec!r}; expected s3://<bucket>")
    from .s3store import S3ObjectStore

    return S3ObjectStore(bucket, endpoint_url=env.get(ENDPOINT_ENV) or None,
                         region=env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or None,
                         access_key=env.get("AWS_ACCESS_KEY_ID") or None,
                         secret_key=env.get("AWS_SECRET_ACCESS_KEY") or None)
