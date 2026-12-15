import itertools
import os
import uuid
from collections.abc import Callable, Iterator

import pytest

from runlog.s3store import S3ObjectStore, make_client
from runlog.store import LocalObjectStore, ObjectStore

MakeStore = Callable[..., ObjectStore]


@pytest.fixture()
def store(tmp_path):  # type: ignore[no-untyped-def]
    return LocalObjectStore(tmp_path / "objects")


@pytest.fixture()
def run_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture()
def clock():  # type: ignore[no-untyped-def]
    counter = itertools.count(1)
    return lambda: f"2026-11-08T00:00:{next(counter) % 60:02d}.000Z"


@pytest.fixture(scope="session")
def game_bundle():  # type: ignore[no-untyped-def]
    from pathlib import Path

    from labharness import load_bundle
    return load_bundle(Path(__file__).resolve().parents[2] / "games" / "fixture")


@pytest.fixture(scope="session")
def s3_endpoint() -> Iterator[str]:
    """A real S3 API in this process: moto's server, which implements the two conditional writes this store depends on
    (If-None-Match: * on put, If-Match on append). Point MEMORYLAB_S3_TEST_ENDPOINT at a real S3-compatible server
    (MinIO, S3) to run the same conformance tests against it instead."""
    override = os.environ.get("MEMORYLAB_S3_TEST_ENDPOINT")
    if override:
        yield override
        return
    from moto.server import ThreadedMotoServer

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.stop()


@pytest.fixture(params=["local", "s3"])
def make_store(request: pytest.FixtureRequest, tmp_path, s3_endpoint: str) -> MakeStore:  # type: ignore[no-untyped-def]
    """A fresh, isolated store per call: a new directory locally, a new bucket on the S3 side."""
    counter = iter(range(10_000))

    if request.param == "local":

        def local(**kw: int) -> ObjectStore:
            return LocalObjectStore(tmp_path / f"o{next(counter)}", **kw)

        return local

    # The client comes from the same factory a deployment uses, so the suite exercises the production signing path, and
    # the credentials come from the environment when they are set: against a real MinIO or S3 the defaults are wrong.
    client = make_client(endpoint_url=s3_endpoint,
                         region=os.environ.get("AWS_REGION") or "us-east-1",
                         access_key=os.environ.get("AWS_ACCESS_KEY_ID") or "test",
                         secret_key=os.environ.get("AWS_SECRET_ACCESS_KEY") or "test")

    def s3(**kw: int) -> ObjectStore:
        bucket = f"memorylab-{uuid.uuid4().hex[:16]}"
        client.create_bucket(Bucket=bucket)
        return S3ObjectStore(bucket, client=client, **kw)

    return s3
