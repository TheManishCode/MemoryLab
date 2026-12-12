"""Compare the observed memory behaviour of two scripted fixture demos."""

import io
import json
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .bundle import verify_bundle
from .events import parse_line


class DemoComparisonError(ValueError):
    """The supplied archives cannot be compared as scripted demos."""


@dataclass(frozen=True)
class Arm:
    enabled: bool
    inputs: dict[str, Any]
    actions: list[tuple[int, Any]]
    summary: dict[str, Any]


def _arm(path: Path) -> Arm:
    blob = path.read_bytes()
    report = verify_bundle(blob)
    if not report.ok:
        raise DemoComparisonError("both archives must pass export verification")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        events = [parse_line(line) for line in archive.read("events.jsonl").decode().splitlines()]
    game, memory = manifest.get("game"), manifest.get("memory")
    if (
        manifest.get("mode") != "demo"
        or manifest.get("provider") != "fake"
        or manifest.get("model_id") != "scripted-replay-demo"
        or not isinstance(game, dict)
        or game.get("fixture") is not True
        or game.get("id") != "mlfixture"
        or manifest.get("parent") is not None
        or not isinstance(memory, dict)
        or not isinstance(memory.get("enabled"), bool)
    ):
        raise DemoComparisonError("both archives must be scripted fixture demos")
    inputs = {
        key: manifest[key]
        for key in (
            "game",
            "harness_sha",
            "semantics_sha256",
            "start_state_sha256",
            "pyboy_version",
            "preset_text_sha256",
            "observation",
            "caps",
            "sessions",
        )
    }
    inputs["memory"] = {key: value for key, value in memory.items() if key != "enabled"}
    counts = Counter(event.type for event in events)
    actions = [
        (
            event.step,
            event.data.get("action") if event.data.get("ok") is True else event.data.get("error"),
        )
        for event in events
        if event.type == "action"
    ]
    summary = {
        "writes": counts["mem.write"],
        "reads": sum(
            event.type == "mem.read" and event.data.get("op") == "read" for event in events
        ),
        "rejections": counts["mem.reject"],
        "score": report.summary["progress_score"],
    }
    return Arm(memory["enabled"], inputs, actions, summary)


def compare_demos(first: Path, second: Path) -> dict[str, Any]:
    a, b = _arm(first), _arm(second)
    if a.enabled == b.enabled:
        raise DemoComparisonError("use one memory-enabled and one memory-disabled demo")
    if a.inputs != b.inputs or a.actions != b.actions:
        raise DemoComparisonError("demos must use the same game, settings and game actions")
    enabled, disabled = (a, b) if a.enabled else (b, a)
    return {
        "ok": True,
        "kind": "scripted_demo",
        "memory_enabled": enabled.summary,
        "memory_disabled": disabled.summary,
        "note": "Scripted outcomes demonstrate memory behaviour, not model performance.",
    }
