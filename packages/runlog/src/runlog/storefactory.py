"""Choosing the object store from one setting.

`MEMORYLAB_OBJECT_STORE` is either a filesystem path (the default everywhere, and what the local stack and the tests
use) or `s3://<bucket>`. An S3 bucket takes its endpoint, region and credentials from the standard AWS environment
variables plus `MEMORYLAB_S3_ENDPOINT`, which is how a local S3-compatible server such as MinIO is pointed at. Anything
else is refused at start rather than falling back to a directory nobody meant to write to.

The local path stays dependency-free: boto3 is imported only on the S3 branch.
"""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .store import ObjectStore, StoreError

S3_SCHEME = "s3://"
ENDPOINT_ENV = "MEMORYLAB_S3_ENDPOINT"


def bucket_of(spec: str) -> str:
    """The bucket a `s3://bucket` spec names, or `StoreError` when the spec is anything else."""
    if not isinstance(spec, str) or not spec.startswith(S3_SCHEME):
        raise StoreError(f"not an s3 store: {spec!r}; expected s3://<bucket>")
    bucket = spec[len(S3_SCHEME):].strip("/")
    if not bucket or "/" in bucket:
        raise StoreError(f"not a bucket name: {spec!r}; expected s3://<bucket>")
    return bucket


def s3_client(environ: Mapping[str, str] | None = None) -> Any:
    """An S3 client built from the environment: `MEMORYLAB_S3_ENDPOINT` plus the standard AWS variables."""
    env = os.environ if environ is None else environ
    from .s3store import make_client

    return make_client(endpoint_url=env.get(ENDPOINT_ENV) or None,
                       region=env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or None,
                       access_key=env.get("AWS_ACCESS_KEY_ID") or None,
                       secret_key=env.get("AWS_SECRET_ACCESS_KEY") or None)


def open_signer(spec: str, environ: Mapping[str, str] | None = None) -> Any:
    """A presigning signer for the bucket `spec` names, on the same connection the store uses."""
    from .s3signing import S3UrlSigner

    return S3UrlSigner(bucket_of(spec), client=s3_client(environ))


def open_store(spec: str, environ: Mapping[str, str] | None = None) -> ObjectStore:
    """The store `spec` names: a directory path, or `s3://bucket` for an S3-compatible bucket."""
    if not isinstance(spec, str) or not spec.strip():
        raise StoreError("MEMORYLAB_OBJECT_STORE is empty: give a directory path or s3://bucket")
    # The emptiness check stripped the value and the store was built from the unstripped one, so a stray space in a
    # deployment variable became a second directory beside the intended one, with the data written into it.
    spec = spec.strip()
    if "://" in spec and not spec.startswith(S3_SCHEME):
        raise StoreError(f"unknown store scheme in {spec!r}: only a directory path and s3://<bucket> are supported")
    if not spec.startswith(S3_SCHEME):
        from .store import LocalObjectStore

        if Path(spec).exists() and not Path(spec).is_dir():
            # mkdir raised FileExistsError here, which names a syscall rather than the setting the operator has to fix.
            raise StoreError(f"{spec} exists and is not a directory, so it cannot hold an object store")
        return LocalObjectStore(spec)
    from .s3store import S3ObjectStore

    return S3ObjectStore(bucket_of(spec), client=s3_client(environ))
