"""Generate a small replay with the bundled game and a scripted provider."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from labharness.agent import AgentLoop, Caps, RunConfig
from labharness.bundle import load_bundle
from labharness.emulator import Limits
from labharness.memory import MemoryConfig
from labharness.presets import get_preset
from labharness.providers import FakeProvider, ScriptedStep, Usage
from labharness.session import Session

from .bundle import build_export
from .client import LocalLogSink
from .eventlog import EventLogWriter
from .manifest import build_manifest, seal_manifest
from .store import LocalObjectStore


def make_demo(game_dir: Path, output: Path, *, memory_enabled: bool = True) -> dict[str, Any]:
    if output.exists():
        raise FileExistsError(output)
    game = load_bundle(game_dir)
    if not game.is_fixture or game.game_id != "mlfixture":
        raise ValueError("the scripted demo requires the bundled MemoryLab fixture")
    limits = Limits()
    run_id = str(uuid4())
    config = RunConfig(
        "fake",
        "scripted-replay-demo",
        "none@1",
        memory=MemoryConfig(enabled=memory_enabled),
        caps=Caps(max_steps=2),
    )
    preset = get_preset(config.preset_ref)
    usage = Usage(input_tokens=0, output_tokens=0)
    script = [
        ScriptedStep(
            (
                ("press", {"buttons": ["Right"] * 3, "hold_frames": 1}),
                ("mem_write", {"path": "route.md", "content": "Head south at the next turn."}),
            ),
            usage=usage,
        ),
        ScriptedStep(
            (
                ("mem_read", {"path": "route.md"}),
                ("press", {"buttons": ["Down"] * 3, "hold_frames": 1}),
            ),
            usage=usage,
        ),
    ]
    with TemporaryDirectory(prefix="memorylab-demo-") as scratch:
        store = LocalObjectStore(scratch)
        manifest = build_manifest(
            run_id=run_id,
            config=config,
            bundle=game,
            preset=preset,
            pyboy_version=game.pyboy_version,
            max_total_frames=limits.max_total_frames,
        )
        seal_manifest(store, run_id, manifest)
        writer = EventLogWriter(store, run_id)
        writer.append([("run.state", 0, {"state": "starting"})])
        with Session(game, limits, config.screenshots) as session:
            AgentLoop(
                session,
                FakeProvider(script, config.model_id),
                config,
                preset,
                LocalLogSink(writer),
                run_id=run_id,
            ).run()
        writer.close()
        info = build_export(store, run_id)
        with output.open("xb") as file:
            file.write(store.get(f"runs/{run_id}/bundle.zip"))
    return {
        "memory_enabled": memory_enabled,
        "provider": "scripted",
        "run_id": run_id,
        "file": str(output),
        "sha256": info.sha256,
    }
