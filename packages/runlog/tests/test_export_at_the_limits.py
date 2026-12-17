"""An export at the documented limits: 3000 frames and 200,000 events, under the 64 MiB object cap.

The limits in `docs/DECISIONS.md` (M4-10) and the ingest service - 200k events, 256 MiB of event data, 3000 frames -
are enforced one at a time in unit tests. The claim a launch rests on is the one nobody was making: that a run which
fills those budgets still produces an export the store will accept and that verifies. These tests record at the
ceiling, export through the same path a real run takes, and hold the measured size.
"""

import io
import zipfile
from pathlib import Path
from typing import Any
from uuid import uuid4

from labharness.agent import AgentLoop, Caps, RunConfig
from labharness.bundle import load_bundle
from labharness.emulator import Limits
from labharness.memory import MemoryConfig
from labharness.presets import get_preset
from labharness.providers import FakeProvider, ScriptedStep, Usage
from labharness.screenshots import ScreenshotPolicy
from labharness.session import Session

from runlog.bundle import build_export, verify_bundle
from runlog.client import LocalLogSink
from runlog.eventlog import EventLogReader, EventLogWriter
from runlog.manifest import build_manifest, seal_manifest
from runlog.store import DEFAULT_MAX_OBJECT_BYTES, LocalObjectStore

GAME = Path(__file__).resolve().parents[2] / "games" / "fixture"
FRAME_CEILING = 3000          # the ingest service's max_frames_per_run
EVENT_CEILING = 200_000       # the per-run event cap in DECISIONS M4-10


def _open_run(store: LocalObjectStore, steps: int, policy: ScreenshotPolicy) -> tuple[str, RunConfig, Any]:
    game = load_bundle(GAME)
    limits = Limits(max_steps=steps + 1)      # the session refuses a step past its own cap
    run_id = str(uuid4())
    config = RunConfig(
        "fake",
        "ceiling",
        "none@1",
        memory=MemoryConfig(enabled=True),
        caps=Caps(max_steps=steps),
        screenshots=policy,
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
    return run_id, config, (game, limits, preset)


def _frames_in(blob: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return sum(name.startswith("frames/") and name.endswith(".png") for name in archive.namelist())


def _record_at_the_frame_ceiling(tmp_path: Path) -> tuple[int, int]:
    """Record until the frame budget is full; returns (frames, bundle bytes)."""
    store = LocalObjectStore(str(tmp_path / "store"))
    # One frame per step, so the run fills the frame budget at the step budget. The policy captures step 0 as well,
    # which is why the step count is one below the frame count.
    steps = FRAME_CEILING - 1
    run_id, config, (game, limits, preset) = _open_run(store, steps, ScreenshotPolicy(mode="every_k", k=1))
    writer = EventLogWriter(store, run_id)
    writer.append([("run.state", 0, {"state": "starting"})])
    script = [
        ScriptedStep((("press", {"buttons": ["Right", "Down"], "hold_frames": 1}),), usage=Usage(0, 0))
        for _ in range(steps)
    ]

    def frame_sink(step: int, png: bytes) -> None:
        store.put(f"runs/{run_id}/frames/{step:07d}.png", png)

    with Session(game, limits, config.screenshots) as session:
        AgentLoop(
            session,
            FakeProvider(script, config.model_id),
            config,
            preset,
            LocalLogSink(writer),
            run_id=run_id,
            frame_sink=frame_sink,
        ).run()
    writer.close()
    build_export(store, run_id)
    blob = store.get(f"runs/{run_id}/bundle.zip")
    report = verify_bundle(blob)
    assert report.ok, report.problems
    return _frames_in(blob), len(blob)


def test_a_run_at_the_frame_ceiling_exports_and_verifies_under_the_cap(tmp_path) -> None:  # type: ignore[no-untyped-def]
    frames, size = _record_at_the_frame_ceiling(tmp_path)
    assert frames == FRAME_CEILING, f"the run captured {frames} frames, not the {FRAME_CEILING} budget"
    assert size < DEFAULT_MAX_OBJECT_BYTES, (
        f"an export at the {FRAME_CEILING}-frame ceiling is {size} bytes, over the {DEFAULT_MAX_OBJECT_BYTES} cap"
    )
    # The number the cap is judged against, kept where a change in the export will show it moving.
    assert size < DEFAULT_MAX_OBJECT_BYTES // 4, f"the ceiling export grew to {size} bytes"


def _event_shapes(tmp_path: Path) -> list[tuple[str, dict[str, Any]]]:
    """The exact event records a real run emits, which the event-ceiling test repeats."""
    store = LocalObjectStore(str(tmp_path / "short"))
    run_id, config, (game, limits, preset) = _open_run(store, 6, ScreenshotPolicy(mode="never"))
    writer = EventLogWriter(store, run_id)
    writer.append([("run.state", 0, {"state": "starting"})])
    script = [
        ScriptedStep((("press", {"buttons": ["Right", "Down"], "hold_frames": 1}),), usage=Usage(0, 0))
        for _ in range(6)
    ]
    with Session(game, limits, config.screenshots) as session:
        AgentLoop(session, FakeProvider(script, config.model_id), config, preset, LocalLogSink(writer),
                  run_id=run_id).run()
    writer.close()
    return [(event.type, event.data) for event in EventLogReader(store, run_id).iter_events()]


def _record_at_the_event_ceiling(tmp_path: Path) -> tuple[int, int]:
    """Write a log to the event budget and export it; returns (events, bundle bytes)."""
    shapes = _event_shapes(tmp_path)
    body = [(type_, data) for type_, data in shapes if type_ != "run.state"]
    opening = [(type_, data) for type_, data in shapes if type_ == "run.state"]
    assert body and opening, "the short run produced no events to repeat"
    store = LocalObjectStore(str(tmp_path / "store"))
    run_id, config, (game, limits, preset) = _open_run(store, 2, ScreenshotPolicy(mode="never"))
    writer = EventLogWriter(store, run_id)
    writer.append([(opening[0][0], 0, opening[0][1])])       # a log starts with the run's first state
    written = 0
    step = 0
    batch: list[tuple[str, int, dict[str, Any]]] = []
    while written < EVENT_CEILING:
        for type_, data in body:
            batch.append((type_, step, data))
            written += 1
            if len(batch) == 100:          # the ingest service's own batch ceiling
                writer.append(batch)
                batch = []
        step += 1
    batch += [(type_, step, data) for type_, data in opening[1:]]   # and ends in a terminal one
    writer.append(batch)
    writer.close()
    build_export(store, run_id)
    blob = store.get(f"runs/{run_id}/bundle.zip")
    report = verify_bundle(blob)
    assert report.ok, report.problems
    return report.summary["events"], len(blob)


def test_a_log_at_the_event_ceiling_exports_and_verifies_under_the_cap(tmp_path) -> None:  # type: ignore[no-untyped-def]
    events, size = _record_at_the_event_ceiling(tmp_path)
    assert events >= EVENT_CEILING
    assert size < DEFAULT_MAX_OBJECT_BYTES, (
        f"a log at the {EVENT_CEILING}-event ceiling is {size} bytes, over the {DEFAULT_MAX_OBJECT_BYTES} cap"
    )
    # The number the cap is judged against, kept where a change in the export will show it moving.
    assert size < DEFAULT_MAX_OBJECT_BYTES // 4, f"the event-ceiling export grew to {size} bytes"
