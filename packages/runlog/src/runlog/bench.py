"""The numbers the store's design rests on, measured here rather than copied from a document.

Three of the decisions in `docs/DECISIONS.md` came out of measurements made by hand: what one recorded step costs a
bucket in requests, how big an export of a long run is against the store's 64 MiB object cap, and how long an append
takes on the local store. A number nobody can reproduce is a story, so this command makes each measurement again and
prints what it got. Nothing is read from a document and nothing is hard-coded except the cap itself.

The bucket arm runs against an S3 API in this process (moto's server), the same one the contract suite uses, so it
needs the development dependencies: `uv sync --all-packages --all-groups`.
"""

import io
import logging
import statistics
import time
import uuid
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from labharness.agent import AgentLoop, Caps, RunConfig
from labharness.bundle import load_bundle
from labharness.emulator import Limits
from labharness.memory import MemoryConfig
from labharness.presets import get_preset
from labharness.providers import FakeProvider, ScriptedStep, Usage
from labharness.session import Session

from .bundle import build_export
from .eventlog import EventLogReader, EventLogWriter
from .manifest import build_manifest, seal_manifest
from .store import DEFAULT_MAX_OBJECT_BYTES, LocalObjectStore, ObjectStore

BENCH_MODEL_ID = "scripted-bench"
LONG_STEPS = 2000
BUCKET_STEPS = 120
COUNTED = ("put_object", "get_object", "head_object", "list_objects_v2", "delete_object", "delete_objects")


class _TimedSink:
    """The event sink the agent writes through, with the cost of each append kept."""

    def __init__(self, writer: EventLogWriter) -> None:
        self._writer = writer
        self.seconds: list[float] = []

    def emit(self, type_: str, step: int, data: dict[str, Any]) -> None:
        started = time.perf_counter()
        self._writer.append([(type_, step, data)])
        self.seconds.append(time.perf_counter() - started)


class _CountingClient:
    """A boto3 client that counts the calls the store makes, so request cost is counted, not timed."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls: dict[str, int] = {name: 0 for name in COUNTED}

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self.inner, name)
        if name not in COUNTED or not callable(attr):
            return attr

        def counted(*args: Any, **kwargs: Any) -> Any:
            self.calls[name] += 1
            return attr(*args, **kwargs)

        return counted

    @property
    def requests(self) -> int:
        return sum(self.calls.values())


def _script(steps: int) -> list[ScriptedStep]:
    usage = Usage(input_tokens=0, output_tokens=0)
    return [
        ScriptedStep((("press", {"buttons": ["Right", "Down"], "hold_frames": 1}),), usage=usage)
        for _ in range(steps)
    ]


def _record(store: ObjectStore, game_dir: Path, steps: int) -> dict[str, Any]:
    game = load_bundle(game_dir)
    if not game.is_fixture or game.game_id != "mlfixture":
        raise ValueError("the bench records against the bundled MemoryLab fixture")
    limits = Limits()
    run_id = str(uuid.uuid4())
    config = RunConfig(
        "fake",
        BENCH_MODEL_ID,
        "none@1",
        memory=MemoryConfig(enabled=True),
        caps=Caps(max_steps=steps),
    )
    preset = get_preset(config.preset_ref)
    seal_manifest(
        store,
        run_id,
        build_manifest(
            run_id=run_id,
            config=config,
            bundle=game,
            preset=preset,
            pyboy_version=game.pyboy_version,
            max_total_frames=limits.max_total_frames,
        ),
    )
    writer = EventLogWriter(store, run_id)
    writer.append([("run.state", 0, {"state": "starting"})])
    sink = _TimedSink(writer)
    def frame_sink(step: int, png: bytes) -> None:
        # The key the ingest API writes, so the export carries the frames a real run would carry.
        store.put(f"runs/{run_id}/frames/{step:07d}.png", png)

    started = time.perf_counter()
    with Session(game, limits, config.screenshots) as session:
        AgentLoop(
            session,
            FakeProvider(_script(steps), config.model_id),
            config,
            preset,
            sink,
            run_id=run_id,
            frame_sink=frame_sink,
        ).run()
    writer.close()
    elapsed = time.perf_counter() - started
    info = build_export(store, run_id)
    blob = store.get(f"runs/{run_id}/bundle.zip")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        frame_sizes = [
            entry.file_size
            for entry in archive.infolist()
            if entry.filename.startswith("frames/") and entry.filename.endswith(".png")
        ]
    frames = len(frame_sizes)
    events = sum(1 for _ in EventLogReader(store, run_id).iter_events())
    return {
        "steps": steps,
        "events": events,
        "bundle_bytes": len(blob),
        "bundle_bytes_per_step": round(len(blob) / steps, 1),
        "frames": frames,
        "bytes_per_frame": round(sum(frame_sizes) / frames, 1) if frames else 0,
        "bundle_sha256": info.sha256,
        "run_seconds": round(elapsed, 3),
        "append_ms_median": round(statistics.median(sink.seconds) * 1000, 3),
        "append_ms_p95": round(sorted(sink.seconds)[int(len(sink.seconds) * 0.95)] * 1000, 3),
        "appends": len(sink.seconds),
    }


def measure_long_run(game_dir: Path, steps: int = LONG_STEPS) -> dict[str, Any]:
    """Bundle size and append cost on the local store, from a real run of `steps` steps."""
    with TemporaryDirectory(prefix="memorylab-bench-") as scratch:
        return _record(LocalObjectStore(scratch), game_dir, steps)


def measure_bucket(game_dir: Path, steps: int = BUCKET_STEPS) -> dict[str, Any]:
    """What the same kind of run costs a bucket, counted from an S3 API in this process."""
    from moto.server import ThreadedMotoServer

    from .s3store import S3ObjectStore, make_client

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    quiet = logging.getLogger("werkzeug")
    previous = quiet.level
    quiet.setLevel(logging.ERROR)          # one access-log line per request would bury the table
    server.start()
    try:
        host, port = server.get_host_and_port()
        client = _CountingClient(
            make_client(
                endpoint_url=f"http://{host}:{port}",
                region="us-east-1",
                access_key="bench",
                secret_key="bench",
            )
        )
        bucket = f"memorylab-bench-{uuid.uuid4().hex[:12]}"
        client.inner.create_bucket(Bucket=bucket)
        store = S3ObjectStore(bucket, client=client)
        run = _record(store, game_dir, steps)
        run.update(
            {
                "requests": client.requests,
                "requests_per_event": round(client.requests / run["events"], 3),
                "requests_per_step": round(client.requests / run["steps"], 2),
                "puts": client.calls["put_object"],
                "gets": client.calls["get_object"],
                "heads": client.calls["head_object"],
                "lists": client.calls["list_objects_v2"],
                "deletes": client.calls["delete_object"] + client.calls["delete_objects"],
            }
        )
        return run
    finally:
        quiet.setLevel(previous)
        server.stop()


def run_bench(game_dir: Path, *, steps: int = LONG_STEPS, bucket_steps: int = BUCKET_STEPS) -> dict[str, Any]:
    local = measure_long_run(game_dir, steps)
    bucket = measure_bucket(game_dir, bucket_steps)
    return {
        "ok": True,
        "kind": "bench",
        "object_cap_bytes": DEFAULT_MAX_OBJECT_BYTES,
        "bundle_percent_of_cap": round(100 * local["bundle_bytes"] / DEFAULT_MAX_OBJECT_BYTES, 2),
        "local": local,
        "bucket": bucket,
        "note": "A scripted provider: these are the costs of recording, not of a model.",
    }


def _mib(size: int) -> str:
    return f"{size / (1024 * 1024):.2f} MiB"


def render(result: dict[str, Any]) -> str:
    local, bucket = result["local"], result["bucket"]
    rows = [
        ("recorded run", f"{local['steps']} steps, {local['events']} events, {local['run_seconds']} s"),
        (
            "frames in the export",
            f"{local['frames']} PNGs, about {local['bytes_per_frame']} bytes each in the archive",
        ),
        (
            "export bundle",
            (
                f"{_mib(local['bundle_bytes'])} of a {_mib(result['object_cap_bytes'])} object cap "
                f"({result['bundle_percent_of_cap']}%), {local['bundle_bytes_per_step']} bytes per step"
            ),
        ),
        (
            "append, local store",
            f"median {local['append_ms_median']} ms, p95 {local['append_ms_p95']} ms over {local['appends']} appends",
        ),
        ("", ""),
        ("on a bucket", f"{bucket['steps']} steps, {bucket['events']} events"),
        (
            "requests",
            (
                f"{bucket['requests']} total over {bucket['steps']} steps: "
                f"{bucket['requests_per_step']} per step, {bucket['requests_per_event']} per event"
            ),
        ),
        (
            "of those",
            (
                f"{bucket['puts']} puts (of which {bucket['frames']} frame uploads), "
                f"{bucket['gets']} gets, {bucket['heads']} heads, {bucket['lists']} lists, "
                f"{bucket['deletes']} deletes"
            ),
        ),
        (
            "append, bucket",
            (
                f"median {bucket['append_ms_median']} ms, p95 {bucket['append_ms_p95']} ms "
                f"over {bucket['appends']} appends"
            ),
        ),
    ]
    width = max(len(left) for left, _ in rows) + 2
    lines = [
        "MemoryLab bench: every number below was measured by this command on this machine.",
        "",
    ]
    lines += [left.ljust(width) + right for left, right in rows]
    lines += ["", result["note"]]
    return "\n".join(lines)
