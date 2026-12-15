import io
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from runlog.s3store import S3ObjectStore, make_client
from runlog.store import LocalObjectStore, ObjectStore

from ingest.app import create_app
from ingest.repository import InMemoryRunRepository
from ingest.service import IngestService, Limits
from ingest.tokens import issue_token

SECRET = b"unit-test-secret-unit-test-secret-32b"


def png(size: tuple[int, int] = (160, 144), mode: str = "RGB", color: object = (10, 20, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format="PNG")  # type: ignore[arg-type]
    return buf.getvalue()


@dataclass
class Env:
    repo: InMemoryRunRepository
    store: ObjectStore
    service: IngestService
    client: TestClient
    now: list[float]

    def run(self) -> str:
        run_id = str(uuid.uuid4())
        self.repo.register(run_id)
        return run_id

    def token(self, run_id: str, scope: str = "worker", ttl: int = 600) -> str:
        return issue_token(SECRET, run_id, scope, ttl, self.now[0])

    def headers(self, run_id: str, scope: str = "worker") -> dict[str, str]:
        return {"authorization": f"Bearer {self.token(run_id, scope)}"}

    def post(self, run_id: str, batch_no: int, events: list[dict[str, Any]], scope: str = "worker"):  # type: ignore[no-untyped-def]
        return self.client.post(f"/v1/runs/{run_id}/events", json={"batch_no": batch_no, "events": events},
                                headers=self.headers(run_id, scope))

    def start(self, run_id: str, *, worker: bool = True):  # type: ignore[no-untyped-def]
        """orchestrator: starting (its batch 1), worker: running (its batch 1)."""
        r1 = self.post(run_id, 1, [ev("run.state", state="starting")], "orchestrator")
        assert r1.status_code == 200, r1.text
        if worker:
            r2 = self.post(run_id, 1, [ev("run.state", state="running")])
            assert r2.status_code == 200, r2.text


def ev(type_: str, step: int = 0, **data: Any) -> dict[str, Any]:
    return {"type": type_, "step": step, "data": data}


def make_env(tmp_path, limits: Limits | None = None, store: ObjectStore | None = None) -> Env:  # type: ignore[no-untyped-def]
    repo = InMemoryRunRepository()
    store = store if store is not None else LocalObjectStore(tmp_path / "objects")
    now = [1_000_000.0]
    service = IngestService(repo, store, SECRET, limits=limits, clock=lambda: now[0])
    return Env(repo, store, service, TestClient(create_app(service), raise_server_exceptions=False), now)


@pytest.fixture(scope="session")
def s3_endpoint() -> Iterator[str]:
    """An S3 API in this process, so the whole ingest suite runs against a bucket without Docker; set
    MEMORYLAB_S3_TEST_ENDPOINT to point it at a real S3-compatible server instead."""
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


def bucket_store(endpoint: str) -> S3ObjectStore:
    client = make_client(endpoint_url=endpoint, region=os.environ.get("AWS_REGION") or "us-east-1",
                         access_key=os.environ.get("AWS_ACCESS_KEY_ID") or "test",
                         secret_key=os.environ.get("AWS_SECRET_ACCESS_KEY") or "test")
    name = f"memorylab-{uuid.uuid4().hex[:16]}"
    client.create_bucket(Bucket=name)
    return S3ObjectStore(name, client=client)


@pytest.fixture(params=["local", "s3"])
def env(request: pytest.FixtureRequest, tmp_path, s3_endpoint: str) -> Env:  # type: ignore[no-untyped-def]
    """Every ingest test runs against both stores: the service holds an `ObjectStore` and must not care which."""
    return make_env(tmp_path, store=bucket_store(s3_endpoint) if request.param == "s3" else None)
