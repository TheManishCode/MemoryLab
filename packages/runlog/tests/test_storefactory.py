"""Choosing the store from `MEMORYLAB_OBJECT_STORE`: a path stays the default, s3://bucket is the bucket, and a value
that is neither is refused at start instead of quietly becoming a directory."""

import uuid

import boto3
import pytest

from runlog.s3store import S3ObjectStore
from runlog.store import LocalObjectStore, StoreError
from runlog.storefactory import open_store

CREDS = {"AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test", "AWS_REGION": "eu-west-1"}


@pytest.fixture()
def bucket(s3_endpoint: str) -> str:
    name = f"memorylab-{uuid.uuid4().hex[:16]}"
    boto3.client("s3", endpoint_url=s3_endpoint, aws_access_key_id="test", aws_secret_access_key="test",
                 region_name="us-east-1").create_bucket(Bucket=name)
    return name


def test_a_path_is_still_the_local_store(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = open_store(str(tmp_path / "objects"), {})
    assert isinstance(store, LocalObjectStore)
    store.put("runs/a/x.json", b"1")
    assert (tmp_path / "objects" / "runs" / "a" / "x.json").read_bytes() == b"1"


def test_an_s3_url_is_the_bucket_with_the_endpoint_from_the_environment(bucket: str, s3_endpoint: str) -> None:
    store = open_store(f"s3://{bucket}", {**CREDS, "MEMORYLAB_S3_ENDPOINT": s3_endpoint})
    assert isinstance(store, S3ObjectStore) and store.bucket == bucket
    assert store._client.meta.region_name == "eu-west-1"
    store.put("runs/a/x.json", b"1")
    assert store.get("runs/a/x.json") == b"1"


def test_a_trailing_slash_on_the_url_is_the_same_bucket(bucket: str, s3_endpoint: str) -> None:
    store = open_store(f"s3://{bucket}/", {**CREDS, "MEMORYLAB_S3_ENDPOINT": s3_endpoint})
    assert isinstance(store, S3ObjectStore) and store.bucket == bucket


def test_a_bucket_that_is_not_there_fails_at_start(s3_endpoint: str) -> None:
    with pytest.raises(StoreError, match="not reachable"):
        open_store(f"s3://memorylab-{uuid.uuid4().hex[:16]}", {**CREDS, "MEMORYLAB_S3_ENDPOINT": s3_endpoint})


@pytest.mark.parametrize("spec", ["", "   ", "s3://", "s3://bucket/a/key", "s3://Bad_Name", "gs://bucket",
                                  "http://example/x", "S3://bucket"])
def test_a_value_that_is_neither_a_path_nor_a_bucket_is_refused(spec: str) -> None:
    with pytest.raises(StoreError):
        open_store(spec, {})


def test_an_s3_url_also_gives_a_signer_on_the_same_bucket(bucket: str, s3_endpoint: str) -> None:
    from runlog.s3signing import S3UrlSigner
    from runlog.storefactory import open_signer

    signer = open_signer(f"s3://{bucket}", {**CREDS, "MEMORYLAB_S3_ENDPOINT": s3_endpoint})
    assert isinstance(signer, S3UrlSigner) and signer.bucket == bucket
    assert "X-Amz-Signature=" in signer.sign_get("runs/a/x.json", 60)


def test_a_path_has_no_signer() -> None:
    from runlog.storefactory import open_signer

    with pytest.raises(StoreError):
        open_signer("/var/lib/memorylab/objects", {})


def test_a_path_with_a_stray_space_around_it_is_still_that_directory(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """The emptiness check stripped the value and the store was then built from the unstripped one, so a trailing space
    in a deployment variable created a second directory beside the one that was meant, and wrote into it."""
    target = tmp_path / "objects"
    store = open_store(f"  {target}  ", {})
    assert isinstance(store, LocalObjectStore)
    store.put("runs/a/x.json", b"1")
    assert (target / "runs" / "a" / "x.json").read_bytes() == b"1"
    assert not (tmp_path / "  objects  ").exists()


def test_a_path_that_is_a_file_is_refused_with_a_sentence(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A store path pointing at a file raised FileExistsError from mkdir, which names a syscall rather than the setting
    the operator has to fix."""
    target = tmp_path / "objects"
    target.write_text("not a directory")
    with pytest.raises(StoreError, match="not a directory"):
        open_store(str(target), {})
