"""Record one scripted scenario twice, memory on and off, and compare what the two runs did.

`make demo` answers "can a run be recorded, verified and replayed without an account". This answers the
next question: what does memory change? The script is the same both times and the step budget is the
same; the only difference is that the memory-enabled arm is offered the memory tools and gets the
remembered note injected into its prompt. The scripted agent's second move is decided by what it can
recall: with memory it reads the note it wrote and walks east to map 2, without it, it repeats the
search pattern it already ran and the budget runs out on the tile it already reached.

Every number in the table is read from that arm's own event log, and the comparison refuses to print if
the log and the arm's own verification disagree, or if the two arms no longer differ in what they did:
that would mean memory stopped mattering, which is the regression this target exists to catch.

Scripted arms demonstrate the memory path, not model performance.
"""

import io
import json
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from labharness.providers import ProviderRequest, ScriptedStep, Usage

from .bundle import verify_bundle
from .demo import record_scripted_run
from .events import parse_line

ARM_MODEL_ID = "scripted-compare-arms"
ROUTE_PATH = "route.md"
ROUTE_NOTE = "(3,3) is the marked tile. Go east to the wall, then east once more for map 2."
ARM_STEPS = 2


class ComparisonError(ValueError):
    """The two archives cannot be compared as the two arms of this scenario."""


def _usage() -> Usage:
    return Usage(input_tokens=0, output_tokens=0)


def _offers_memory(request: ProviderRequest) -> bool:
    """What the model is given, not what it is told: with memory off the memory tools are absent."""
    return any(tool.name.startswith("mem_") for tool in request.tools)


def _press(direction: str, times: int) -> tuple[str, dict[str, Any]]:
    return ("press", {"buttons": [direction] * times, "hold_frames": 1})


def _first_step(request: ProviderRequest) -> ScriptedStep:
    calls = [_press("Right", 3), _press("Down", 3)]
    if _offers_memory(request):
        calls.append(("mem_write", {"path": ROUTE_PATH, "content": ROUTE_NOTE}))
    return ScriptedStep(tuple(calls), usage=_usage())


def _second_step(request: ProviderRequest) -> ScriptedStep:
    if _offers_memory(request):
        return ScriptedStep(
            (
                ("mem_read", {"path": ROUTE_PATH}),
                _press("Right", 8),
                _press("Right", 4),
                _press("Right", 1),
            ),
            usage=_usage(),
        )
    return ScriptedStep((_press("Right", 3), _press("Down", 3)), usage=_usage())


def arm_script() -> list[Any]:
    return [_first_step, _second_step]


def record_arms(game_dir: Path, out_dir: Path) -> dict[str, Path]:
    """Record both arms into `out_dir`; returns the two export paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "with_memory": out_dir / "with-memory.zip",
        "without_memory": out_dir / "without-memory.zip",
    }
    for key, path in paths.items():
        record_scripted_run(
            game_dir,
            path,
            memory_enabled=key == "with_memory",
            model_id=ARM_MODEL_ID,
            script=arm_script(),
            max_steps=ARM_STEPS,
            inject_path=ROUTE_PATH,     # what the agent remembers is what it is shown
        )
    return paths


@dataclass(frozen=True)
class Arm:
    enabled: bool
    inputs: dict[str, Any]
    steps: int
    calls: dict[int, list[str]]
    metrics: dict[str, Any]


def _compact(action: dict[str, Any]) -> str:
    tool = action.get("tool")
    if tool == "press":
        buttons = action.get("buttons") or []
        runs: list[tuple[str, int]] = []
        for button in buttons:
            if runs and runs[-1][0] == button:
                runs[-1] = (button, runs[-1][1] + 1)
            else:
                runs.append((button, 1))
        return "press " + ", ".join(f"{button} x{count}" for button, count in runs)
    if tool in {"mem_read", "mem_write"}:
        return f"{tool} {action.get('path')}"
    return str(tool)


def _arm(path: Path) -> Arm:
    blob = path.read_bytes()
    report = verify_bundle(blob)
    if not report.ok:
        raise ComparisonError("both arms must pass export verification")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        events = [parse_line(line) for line in archive.read("events.jsonl").decode().splitlines()]
    game, memory = manifest.get("game"), manifest.get("memory")
    if (
        manifest.get("mode") != "demo"
        or manifest.get("provider") != "fake"
        or manifest.get("model_id") != ARM_MODEL_ID
        or not isinstance(game, dict)
        or game.get("fixture") is not True
        or game.get("id") != "mlfixture"
        or manifest.get("parent") is not None
        or not isinstance(memory, dict)
        or not isinstance(memory.get("enabled"), bool)
    ):
        raise ComparisonError("both archives must be arms of the compare scenario")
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
    calls: dict[int, list[str]] = {}
    for event in events:
        if event.type == "action" and event.data.get("ok") is True:
            calls.setdefault(event.step, []).append(_compact(event.data.get("action") or {}))
        elif event.type == "mem.write":
            calls.setdefault(event.step, []).append(f"mem_write {event.data.get('path')}")
        elif event.type == "mem.read" and event.data.get("op") == "read":
            calls.setdefault(event.step, []).append(f"mem_read {event.data.get('path')}")
    milestones = [
        {"bit": bit, "step": event.step}
        for event in events
        if event.type == "obs"
        for bit in event.data.get("new_milestones") or []
    ]
    states = [event.data for event in events if event.type == "run.state"]
    model_calls = [event.data for event in events if event.type == "model.call"]
    injections = [
        event.data for event in events if event.type == "mem.read" and event.data.get("op") == "inject"
    ]
    steps = max((event.step for event in events), default=0)
    metrics = {
        "memory_enabled": memory["enabled"],
        "steps": steps,
        "final_state": states[-1].get("state") if states else None,
        "end_reason": states[-1].get("reason") if states else None,
        "score": report.summary.get("progress_score"),
        "milestones": milestones,
        "tool_calls": sum(len(step_calls) for step_calls in calls.values()),
        "memory": {
            "writes": counts["mem.write"],
            "reads": sum(
                event.type == "mem.read" and event.data.get("op") == "read" for event in events
            ),
            "injections": len(injections),
            "injected_chars": sum(int(row.get("chars") or 0) for row in injections),
            "rejections": counts["mem.reject"],
        },
        "model_calls": len(model_calls),
        "tokens": model_calls[-1].get("tokens_total", 0) if model_calls else 0,
        "events": len(events),
        "run_id": report.summary.get("run_id"),
    }
    # The table is a second reading of the same run, so it must agree with the arm's own verification.
    mask = sum(1 << row["bit"] for row in milestones)
    if (
        report.summary.get("steps") != steps
        or report.summary.get("milestones_mask") != mask
        or report.summary.get("events") != len(events)
    ):
        raise ComparisonError("the arm's events and its own verification disagree")
    return Arm(memory["enabled"], inputs, steps, calls, metrics)


def compare_arms(with_memory: Path, without_memory: Path) -> dict[str, Any]:
    a, b = _arm(with_memory), _arm(without_memory)
    if a.enabled == b.enabled:
        raise ComparisonError("use one memory-enabled and one memory-disabled arm")
    if a.inputs != b.inputs:
        raise ComparisonError("the arms must use the same game, settings and step budget")
    enabled, disabled = (a, b) if a.enabled else (b, a)
    if enabled.calls == disabled.calls:
        raise ComparisonError(
            "the two arms ran the same actions: memory no longer changes what the agent does"
        )
    differing = sorted(set(enabled.calls) | set(disabled.calls))
    difference = {
        "steps": enabled.steps - disabled.steps,
        "score": enabled.metrics["score"] - disabled.metrics["score"],
        "by_step": [
            {
                "step": step,
                "with_memory": ", ".join(enabled.calls.get(step, [])) or "nothing",
                "without_memory": ", ".join(disabled.calls.get(step, [])) or "nothing",
            }
            for step in differing
            if enabled.calls.get(step) != disabled.calls.get(step)
        ],
    }
    if difference["score"] <= 0:
        raise ComparisonError(
            "memory did not change the outcome: both arms scored "
            f"{enabled.metrics['score']} in {enabled.steps} steps"
        )
    caps = enabled.inputs.get("caps") or {}
    budget = caps.get("max_steps") if isinstance(caps, dict) else None
    return {
        "ok": True,
        "kind": "scripted_arms",
        "budget_steps": budget if isinstance(budget, int) else enabled.steps,
        "with_memory": enabled.metrics,
        "without_memory": disabled.metrics,
        "difference": difference,
        "note": "Scripted arms demonstrate the memory path, not model performance.",
    }


_ROWS: tuple[tuple[str, Callable[[dict[str, Any]], str]], ...] = (
    ("steps taken", lambda arm: str(arm["steps"])),
    ("final state", lambda arm: str(arm["final_state"])),
    ("stopped because", lambda arm: str(arm["end_reason"])),
    ("score", lambda arm: str(arm["score"])),
    (
        "milestones (bit at step)",
        lambda arm: ", ".join(f"{row['bit']} at {row['step']}" for row in arm["milestones"]) or "none",
    ),
    ("tool calls executed", lambda arm: str(arm["tool_calls"])),
    ("memory writes", lambda arm: str(arm["memory"]["writes"])),
    ("memory reads", lambda arm: str(arm["memory"]["reads"])),
    ("prompt injections", lambda arm: str(arm["memory"]["injections"])),
    ("prompt chars injected", lambda arm: str(arm["memory"]["injected_chars"])),
    ("memory rejections", lambda arm: str(arm["memory"]["rejections"])),
    ("model calls", lambda arm: str(arm["model_calls"])),
    ("tokens", lambda arm: str(arm["tokens"])),
    ("events", lambda arm: str(arm["events"])),
)


def render(result: dict[str, Any]) -> str:
    left, right = result["with_memory"], result["without_memory"]
    rows = [("", "with memory", "without memory")]
    rows += [(label, fmt(left), fmt(right)) for label, fmt in _ROWS]
    label_width = max(len(row[0]) for row in rows) + 2
    column = max(len(row[1]) for row in rows) + 2
    lines = [
        (
            f"MemoryLab compare: the same script and the same {result['budget_steps']}-step budget; "
            "the only difference is memory."
        ),
        "",
    ]
    for index, row in enumerate(rows):
        if index == 1:
            lines.append("-" * (label_width + 2 * column))
        lines.append(row[0].ljust(label_width) + row[1].ljust(column) + row[2])
    lines += ["", f"what memory changed: score {left['score']} against {right['score']}, step by step"]
    for row in result["difference"]["by_step"]:
        lines.append(f"  step {row['step']}")
        lines.append(f"    with memory:    {row['with_memory']}")
        lines.append(f"    without memory: {row['without_memory']}")
    lines += ["", result["note"]]
    return "\n".join(lines)
