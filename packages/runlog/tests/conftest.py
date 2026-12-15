import itertools
import os
import uuid
from collections.abc import Iterator

import pytest

from runlog.store import LocalObjectStore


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
