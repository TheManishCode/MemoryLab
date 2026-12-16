"""Generate a small replay with the bundled game and a scripted provider."""

from dataclasses import replace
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

DEMO_MODEL_ID = "scripted-replay-demo"


def demo_script() -> list[ScriptedStep]:
    usage = Usage(input_tokens=0, output_tokens=0)
    return [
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


def make_demo(game_dir: Path, output: Path, *, memory_enabled: bool = True) -> dict[str, Any]:
    return record_scripted_run(
        game_dir,
        output,
        memory_enabled=memory_enabled,
        model_id=DEMO_MODEL_ID,
        script=demo_script(),
        max_steps=2,
    )


def record_scripted_run(
    game_dir: Path,
    output: Path,
    *,
    memory_enabled: bool,
    model_id: str,
    script: Any,
    max_steps: int,
    inject_path: str | None = None,
) -> dict[str, Any]:
    """Record one scripted run against the fixture and export it: no server, no provider, no key."""
    if output.exists():
        raise FileExistsError(output)
    game = load_bundle(game_dir)
    if not game.is_fixture or game.game_id != "mlfixture":
        raise ValueError("the scripted demo requires the bundled MemoryLab fixture")
    limits = Limits()
    run_id = str(uuid4())
    config = RunConfig(
        "fake",
        model_id,
        "none@1",
        memory=MemoryConfig(enabled=memory_enabled),
        caps=Caps(max_steps=max_steps),
    )
    if inject_path is not None:
        config = replace(config, inject_path=inject_path)
    preset = get_preset(config.preset_ref)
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
