"""S3ObjectStore against a fake client: the contract, the two S3 mappings that are not one-to-one, and fail-fast
behaviour. The same contract against a real MinIO server is the docker-marked conformance test."""

import hashlib
import io
import uuid
from typing import Any

import pytest
from botocore.exceptions import ClientError

from runlog.s3store import S3ObjectStore, make_client
from runlog.store import AlreadyExists, BadKey, NotFound, StoreError, TooLarge

BUCKET = "memorylab-test"


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, "Op")


class FakeS3:
    """The subset of the S3 API this store uses, with the semantics that matter: conditional writes, ETags, paging."""

    def __init__(self, page_size: int = 1000) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.page_size = page_size
        self.fail_put_once: str | None = None        # a ClientError code to raise on the next put_object
        self.always_fail_put: str | None = None      # a ClientError code to raise on every put_object

    @staticmethod
    def _etag(body: bytes) -> str:
        return '"' + hashlib.sha256(body).hexdigest() + '"'

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        self.calls.append("head_bucket")
        return {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, IfNoneMatch: str | None = None,
                   IfMatch: str | None = None) -> dict[str, Any]:
        self.calls.append("put_object")
        if self.always_fail_put is not None:
            raise _client_error(self.always_fail_put)
        if self.fail_put_once is not None:
            code, self.fail_put_once = self.fail_put_once, None
            raise _client_error(code)
        if IfNoneMatch == "*" and Key in self.objects:
            raise _client_error("PreconditionFailed")
        if IfMatch is not None and self.objects.get(Key) is None or (
                IfMatch is not None and self._etag(self.objects[Key]) != IfMatch):
            raise _client_error("PreconditionFailed")
        self.objects[Key] = Body
        return {"ETag": self._etag(Body)}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append("get_object")
        if Key not in self.objects:
            raise _client_error("NoSuchKey")
        body = self.objects[Key]
        return {"Body": io.BytesIO(body), "ETag": self._etag(body)}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append("head_object")
        if Key not in self.objects:
            raise _client_error("404")
        return {}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append("delete_object")
        self.objects.pop(Key, None)
        return {}

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken: str | None = None) -> dict[str, Any]:
        self.calls.append("list_objects_v2")
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + self.page_size]
        out: dict[str, Any] = {"Contents": [{"Key": k} for k in page], "IsTruncated": start + len(page) < len(keys)}
        if out["IsTruncated"]:
            out["NextContinuationToken"] = str(start + len(page))
        return out


@pytest.fixture
def fake() -> FakeS3:
    return FakeS3()


@pytest.fixture
def store(fake: FakeS3) -> S3ObjectStore:
    return S3ObjectStore(BUCKET, client=fake)


def test_put_get_exists_delete_round_trip(store: S3ObjectStore, fake: FakeS3) -> None:
    store.put("runs/a/x.json", b"1")
    assert store.get("runs/a/x.json") == b"1"
    assert store.exists("runs/a/x.json") and not store.exists("runs/a/nope")
    store.delete("runs/a/x.json")
    store.delete("runs/a/x.json")                       # idempotent, like the local store
    with pytest.raises(NotFound):
        store.get("runs/a/x.json")
    assert fake.calls[0] == "head_bucket"


def test_list_keeps_the_local_stores_path_meaning(store: S3ObjectStore) -> None:
    """`list("runs/a")` is what is under runs/a/, plus runs/a itself when it is an object, never a sibling like runs/abc."""
    store.put("runs/a/x.json", b"1")
    store.put("runs/a/sub/y.json", b"2")
    store.put("runs/abc/z.json", b"3")
    store.put("runs/a2/other.json", b"4")
    assert store.list("runs/a") == ["runs/a/sub/y.json", "runs/a/x.json"]
    store.put("runs/a", b"5")                            # the prefix is itself an object
    assert store.list("runs/a") == ["runs/a", "runs/a/sub/y.json", "runs/a/x.json"]
    assert store.list("runs/zzz") == []
    assert len(store.list("")) == 5


def test_list_follows_the_continuation_token() -> None:
    fake = FakeS3(page_size=2)
    store = S3ObjectStore(BUCKET, client=fake)
    for i in range(5):
        store.put(f"k/{i}.json", b"x")
    assert store.list("k") == [f"k/{i}.json" for i in range(5)]
    assert fake.calls.count("list_objects_v2") >= 3


def test_objects_are_immutable_unless_overwrite_is_explicit(store: S3ObjectStore) -> None:
    store.put("k", b"1")
    with pytest.raises(AlreadyExists):
        store.put("k", b"2")
    assert store.get("k") == b"1"
    store.put("k", b"3", overwrite=True)
    assert store.get("k") == b"3"


def test_a_bad_key_and_an_oversized_object_are_refused_before_any_call(store: S3ObjectStore, fake: FakeS3) -> None:
    for key in ("", "/a", "../a", "A", "a b"):
        with pytest.raises(BadKey):
            store.put(key, b"x")
    small = S3ObjectStore(BUCKET, client=fake, max_object_bytes=4)
    fake.calls.clear()
    with pytest.raises(TooLarge):
        small.put("k", b"12345")
    assert fake.calls == []                              # refused before the upload, not after


def test_append_returns_the_offset_and_grows_the_object(store: S3ObjectStore) -> None:
    assert store.append("log", b"abcde") == 0            # creates the object
    assert store.append("log", b"fghij") == 5
    assert store.get("log") == b"abcdefghij"


def test_append_refuses_past_the_size_cap(fake: FakeS3) -> None:
    small = S3ObjectStore(BUCKET, client=fake, max_object_bytes=10)
    assert small.append("log", b"abcde") == 0
    assert small.append("log", b"fghij") == 5
    with pytest.raises(TooLarge):
        small.append("log", b"k")


def test_append_retries_when_another_writer_wins(store: S3ObjectStore, fake: FakeS3) -> None:
    store.append("log", b"one")
    fake.fail_put_once = "PreconditionFailed"            # the first write loses the race
    assert store.append("log", b"two") == 3
    assert store.get("log") == b"onetwo"


def test_append_gives_up_after_repeated_races(store: S3ObjectStore, fake: FakeS3) -> None:
    store.append("log", b"one")
    fake.always_fail_put = "PreconditionFailed"          # no writer ever wins
    with pytest.raises(StoreError):
        store.append("log", b"x")


def test_an_unreachable_bucket_fails_at_start(fake: FakeS3) -> None:
    def broken(**_: Any) -> dict[str, Any]:
        raise _client_error("NoSuchBucket")

    fake.head_bucket = broken  # type: ignore[method-assign]
    with pytest.raises(StoreError):
        S3ObjectStore(BUCKET, client=fake)


def test_a_bad_bucket_name_is_refused() -> None:
    for name in ("", "A", "a", "a b", "bucket/with/slash", "-leading"):
        with pytest.raises(StoreError):
            S3ObjectStore(name, client=FakeS3())


def test_the_shared_client_signs_with_v4(s3_endpoint: str) -> None:
    """The store, the presigning signer and the test suite all build their client here; V4 is what MinIO and R2 accept,
    and botocore's default would sign us-east-1 with the legacy V2 query signature."""
    from runlog.s3store import make_client

    client = make_client(endpoint_url=s3_endpoint, region="us-east-1", access_key="test", secret_key="test")
    assert client.meta.config.signature_version == "s3v4"


def test_the_per_key_lock_map_stays_bounded(s3_endpoint: str, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A long-lived process appends to one key per log segment for every run it handles; the map must not grow forever."""
    from runlog import s3store

    monkeypatch.setattr(s3store, "LOCK_CACHE_SIZE", 4)
    client = make_client(endpoint_url=s3_endpoint, region="us-east-1", access_key="test", secret_key="test")
    bucket = f"memorylab-{uuid.uuid4().hex[:16]}"
    client.create_bucket(Bucket=bucket)
    store = S3ObjectStore(bucket, client=client)
    for i in range(12):
        assert store.append(f"runs/a/logs/{i:04d}.jsonl", b"line\n") == 0
    assert len(store._locks) <= 4
