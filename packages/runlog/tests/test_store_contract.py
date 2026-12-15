"""The object store contract, run against every implementation.

The same tests pass for `LocalObjectStore` and `S3ObjectStore`, so the two are interchangeable wherever one is used:
the run log, the export bundle and the manifest all hold a store and must not care which one they got. The S3 side
runs against moto's in-process server, which implements the conditional writes the store relies on (If-None-Match: *
on put, If-Match on append); set MEMORYLAB_S3_TEST_ENDPOINT to run it against a real S3-compatible server instead.

Local-only behaviour (temp files beside the target, a symlink that leads out of the root) stays in test_store.py: it
has no meaning for a bucket. One difference cannot be expressed here: a filesystem cannot hold a key that is also a
directory, so `put("runs/a")` next to `runs/a/x.json` is an S3-only case and is tested in test_s3store.py.
"""

import threading
import uuid
from collections.abc import Callable

import boto3
import pytest

from runlog.s3store import S3ObjectStore
from runlog.store import AlreadyExists, BadKey, LocalObjectStore, NotFound, ObjectStore, TooLarge

MakeStore = Callable[..., ObjectStore]


@pytest.fixture(params=["local", "s3"])
def make_store(request: pytest.FixtureRequest, tmp_path, s3_endpoint: str) -> MakeStore:  # type: ignore[no-untyped-def]
    """A fresh, isolated store per call: a new directory locally, a new bucket on the S3 side."""
    counter = iter(range(10_000))

    if request.param == "local":

        def local(**kw: int) -> ObjectStore:
            return LocalObjectStore(tmp_path / f"o{next(counter)}", **kw)

        return local

    client = boto3.client("s3", endpoint_url=s3_endpoint, aws_access_key_id="test",
                          aws_secret_access_key="test", region_name="us-east-1")

    def s3(**kw: int) -> ObjectStore:
        bucket = f"memorylab-{uuid.uuid4().hex[:16]}"
        client.create_bucket(Bucket=bucket)
        return S3ObjectStore(bucket, client=client, **kw)

    return s3


def test_put_get_exists_list_delete(make_store: MakeStore) -> None:
    store = make_store()
    store.put("runs/a/x.json", b"1")
    store.put("runs/a/sub/y.json", b"2")
    store.put("runs/b/z.json", b"3")
    assert store.get("runs/a/x.json") == b"1"
    assert store.exists("runs/a/x.json") and not store.exists("runs/a/nope")
    assert store.list("runs/a") == ["runs/a/sub/y.json", "runs/a/x.json"]
    assert store.list("runs/zzz") == []
    store.delete("runs/a/x.json")
    store.delete("runs/a/x.json")                                   # idempotent
    with pytest.raises(NotFound):
        store.get("runs/a/x.json")


def test_list_means_a_path_not_a_string_prefix(make_store: MakeStore) -> None:
    store = make_store()
    store.put("runs/a/x.json", b"1")
    store.put("runs/abc/z.json", b"2")
    store.put("runs/a2/other.json", b"3")
    assert store.list("runs/a") == ["runs/a/x.json"]                # never runs/abc or runs/a2
    assert len(store.list("")) == 3


def test_objects_are_immutable_unless_overwrite_is_explicit(make_store: MakeStore) -> None:
    store = make_store()
    store.put("k", b"1")
    with pytest.raises(AlreadyExists):
        store.put("k", b"2")
    assert store.get("k") == b"1"
    store.put("k", b"3", overwrite=True)
    assert store.get("k") == b"3"


def test_keys_are_validated_before_anything_is_written(make_store: MakeStore) -> None:
    store = make_store()
    for key in ("", "/a", "../a", "A", "a b", "a/./b", "x."):
        with pytest.raises(BadKey):
            store.put(key, b"x")


def test_the_size_cap_applies_to_put_and_to_append(make_store: MakeStore) -> None:
    store = make_store(max_object_bytes=10)
    with pytest.raises(TooLarge):
        store.put("big", b"x" * 11)
    assert store.append("log", b"abcde") == 0
    assert store.append("log", b"fghij") == 5
    with pytest.raises(TooLarge):
        store.append("log", b"k")
    assert store.get("log") == b"abcdefghij"


def test_append_returns_the_offset_where_the_data_starts(make_store: MakeStore) -> None:
    store = make_store()
    assert store.append("log", b"abcde") == 0
    assert store.append("log", b"fghij") == 5
    assert store.append("log", b"!") == 10
    assert store.get("log") == b"abcdefghij!"


def test_concurrent_appends_do_not_lose_or_interleave_bytes(make_store: MakeStore) -> None:
    """Eight writers, fifty appends each: 400 whole lines, none lost, none torn. The local store serialises per key in
    the process; the S3 store relies on the ETag condition and its retry, which is the mapping that has to hold."""
    store = make_store()

    def worker(n: int) -> None:
        for i in range(50):
            store.append("log", f"{n}:{i:03d}\n".encode())

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = store.get("log").decode().splitlines()
    assert len(lines) == 400 and all(len(line) == 5 for line in lines)
    assert len(set(lines)) == 400
