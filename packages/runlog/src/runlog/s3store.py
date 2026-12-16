"""S3-compatible object store: the same contract as `LocalObjectStore`, over an S3 API.

Two of the six calls are not one-to-one with a filesystem and each costs something, documented here rather than
discovered later:

- `put(overwrite=False)` is a conditional put (`If-None-Match: *`), so an immutable object stays immutable without a
  read-then-write race. A store that ignores the condition cannot be used safely; the conformance test fails on it.
- `append` is a read-concat-write with an `If-Match` condition on the object's ETag, retried when another writer wins
  the race. S3 has no append, so one append costs a GET plus a PUT of the whole object: the cost is linear in the
  object's size, not in the batch. The run log bounds that by sealing a segment every 1000 events, so a tail object
  stays around 65 KB, but the *count* is what a deployment pays: one append per step, two round trips each. Measured
  against an S3 API on loopback, an append costs about 4.5 ms and stays flat as the tail grows; over a WAN at 30 ms
  round trip, a 2000-step run spends roughly two minutes in log appends alone. That is a cost to know before choosing a
  bucket for the log, not a defect: the local store appends in place.

`list(prefix)` keeps the local store's *path* meaning, not S3's string-prefix meaning: `list("runs/a")` returns what
is under `runs/a/` plus `runs/a` itself when that is an object, never a sibling such as `runs/abc`.
"""

import random
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import ClientError  # type: ignore[import-untyped]

from .store import (
    DEFAULT_MAX_OBJECT_BYTES,
    AlreadyExists,
    NotFound,
    StoreError,
    TooLarge,
    check_key,
)

_BUCKET = re.compile(r"[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]")
_NOT_FOUND = frozenset({"NoSuchKey", "404", "NotFound"})
_PRECONDITION = frozenset({"PreconditionFailed", "412", "ConditionalRequestConflict", "409"})
APPEND_RETRIES = 8
LOCK_CACHE_SIZE = 64
BACKOFF_S = 0.02


def make_client(*, endpoint_url: str | None = None, region: str | None = None,
                access_key: str | None = None, secret_key: str | None = None) -> Any:
    """A boto3 S3 client for one endpoint and one set of credentials. The store and the presigning signer share it so
    a deployment configures its S3 connection once.

    Signature V4 is pinned rather than left to botocore's default: with the default, us-east-1 is signed with the
    legacy V2 query signature, whose presigned URLs use a different set of query parameters (`Signature`, `Expires`)
    that MinIO, Cloudflare R2 and most S3-compatible servers refuse. V4 works against all of them and against S3."""
    return boto3.session.Session(
        aws_access_key_id=access_key, aws_secret_access_key=secret_key, region_name=region,
    ).client("s3", endpoint_url=endpoint_url, config=Config(signature_version="s3v4"))


def _code(exc: ClientError) -> str:
    error: dict[str, Any] = exc.response.get("Error", {})
    return str(error.get("Code", ""))


class S3ObjectStore:
    """An S3 bucket as an `ObjectStore`. One bucket per environment is the isolation unit; keys are used unchanged."""

    def __init__(self, bucket: str, *, endpoint_url: str | None = None, region: str | None = None,
                 access_key: str | None = None, secret_key: str | None = None,
                 max_object_bytes: int = DEFAULT_MAX_OBJECT_BYTES, client: Any = None) -> None:
        if not isinstance(bucket, str) or _BUCKET.fullmatch(bucket) is None:
            raise StoreError(f"not a valid bucket name: {bucket!r}")
        if max_object_bytes < 1:
            raise StoreError("max_object_bytes must be positive")
        self.bucket = bucket
        self.max_object_bytes = max_object_bytes
        # One lock per key being appended, kept in insertion order and bounded: a long-lived process appends to one key
        # per log segment for every run it handles, so an unbounded map would grow for the life of the process.
        self._locks: OrderedDict[str, threading.Lock] = OrderedDict()
        self._locks_guard = threading.Lock()
        self._client: Any = client if client is not None else make_client(
            endpoint_url=endpoint_url, region=region, access_key=access_key, secret_key=secret_key)
        try:
            self._client.head_bucket(Bucket=bucket)
        except ClientError as exc:                      # a wrong bucket or endpoint fails at start, not at the first write
            raise StoreError(f"bucket {bucket!r} is not reachable: {_code(exc) or type(exc).__name__}") from None

    def put(self, key: str, data: bytes, *, overwrite: bool = False) -> None:
        key = check_key(key)
        if len(data) > self.max_object_bytes:
            raise TooLarge(key)
        try:
            if overwrite:
                self._client.put_object(Bucket=self.bucket, Key=key, Body=data)
            else:
                self._client.put_object(Bucket=self.bucket, Key=key, Body=data, IfNoneMatch="*")
        except ClientError as exc:
            if not overwrite and _code(exc) in _PRECONDITION:
                raise AlreadyExists(key) from None
            raise StoreError(f"put {key} failed: {_code(exc)}") from None

    def get(self, key: str) -> bytes:
        key = check_key(key)
        try:
            body: bytes = self._client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as exc:
            if _code(exc) in _NOT_FOUND:
                raise NotFound(key) from None
            raise StoreError(f"get {key} failed: {_code(exc)}") from None
        return body

    def exists(self, key: str) -> bool:
        key = check_key(key)
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if _code(exc) in _NOT_FOUND:
                return False
            raise StoreError(f"head {key} failed: {_code(exc)}") from None
        return True

    def list(self, prefix: str) -> list[str]:
        """Keys under `prefix` as a path, plus `prefix` itself when it is an object (the local store's meaning).

        A trailing slash is accepted and means the same thing, because the local store has always accepted it and
        callers build prefixes by concatenation (`f"runs/{run_id}/frames/"`); a key never ends in one."""
        prefix = check_key(prefix.rstrip("/")) if prefix else ""
        keys: list[str] = []
        token: str | None = None
        while True:
            request: dict[str, Any] = {"Bucket": self.bucket, "Prefix": f"{prefix}/" if prefix else ""}
            if token is not None:
                request["ContinuationToken"] = token
            try:
                page: dict[str, Any] = self._client.list_objects_v2(**request)
            except ClientError as exc:
                raise StoreError(f"list {prefix or '/'} failed: {_code(exc)}") from None
            keys.extend(str(item["Key"]) for item in page.get("Contents", []))
            token = page.get("NextContinuationToken") if page.get("IsTruncated") else None
            if token is None:
                break
        if prefix and self.exists(prefix):
            keys.append(prefix)
        return sorted(keys)

    def delete_many(self, keys: Sequence[str]) -> None:
        """One `DeleteObjects` per 1000 keys: sealing a segment must not cost a request per batch."""
        batch: Sequence[dict[str, str]] = []
        for key in keys:
            batch = [*batch, {"Key": check_key(key)}]
            if len(batch) == 1000:
                self._delete_batch(batch)
                batch = []
        if batch:
            self._delete_batch(batch)

    def _delete_batch(self, batch: Sequence[dict[str, str]]) -> None:
        try:
            self._client.delete_objects(Bucket=self.bucket, Delete={"Objects": batch, "Quiet": True})
        except ClientError as exc:
            raise StoreError(f"delete failed: {_code(exc) or type(exc).__name__}") from None

    def delete(self, key: str) -> None:
        key = check_key(key)
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)      # idempotent: a missing key is not an error
        except ClientError as exc:
            raise StoreError(f"delete {key} failed: {_code(exc)}") from None

    @contextmanager
    def _key_lock(self, key: str) -> Iterator[None]:
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
                while len(self._locks) > LOCK_CACHE_SIZE:
                    oldest, oldest_lock = next(iter(self._locks.items()))
                    if oldest_lock.locked():          # never evict a lock someone is holding: it would not exclude them
                        break
                    del self._locks[oldest]
        with lock:
            yield

    def append(self, key: str, data: bytes) -> int:
        """Append and return the byte offset where `data` starts.

        Two layers, because one is not enough: an in-process lock per key, so this process never races itself (the same
        guarantee the local store gives with its lock), and the If-Match condition with a jittered retry, so another
        process cannot lose or interleave bytes. Contention with another process that never yields ends in StoreError
        after APPEND_RETRIES; the run log is single-writer per key by design, so that is a fault, not a workload."""
        key = check_key(key)
        with self._key_lock(key):
            return self._append_locked(key, data)

    def _append_locked(self, key: str, data: bytes) -> int:
        for attempt in range(APPEND_RETRIES):
            body, etag = self._read_for_append(key)
            if len(body) + len(data) > self.max_object_bytes:
                raise TooLarge(key)
            try:
                if etag is None:
                    self._client.put_object(Bucket=self.bucket, Key=key, Body=body + data, IfNoneMatch="*")
                else:
                    self._client.put_object(Bucket=self.bucket, Key=key, Body=body + data, IfMatch=etag)
            except ClientError as exc:
                if _code(exc) in _PRECONDITION:
                    time.sleep(min(BACKOFF_S * 2 ** attempt, 0.25) * (0.5 + random.random()))  # another writer won
                    continue
                raise StoreError(f"append {key} failed: {_code(exc)}") from None
            return len(body)
        raise StoreError(f"append {key} lost the write race {APPEND_RETRIES} times")

    def _read_for_append(self, key: str) -> tuple[bytes, str | None]:
        try:
            got: dict[str, Any] = self._client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if _code(exc) in _NOT_FOUND:
                return b"", None
            raise StoreError(f"append {key}: read failed: {_code(exc)}") from None
        body: bytes = got["Body"].read()
        etag = got.get("ETag")
        return body, str(etag) if etag else None
