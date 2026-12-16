"""The two arms behind `make compare`: one scripted scenario, memory on and off, compared from the
arms' own event logs rather than from anything the comparison is told."""

import json
import zipfile
from pathlib import Path

import pytest
from labharness.providers import ScriptedStep

from runlog.bundle import verify_bundle
from runlog.compare_arms import ARM_MODEL_ID, ComparisonError, compare_arms, record_arms, render
from runlog.demo import make_demo, record_scripted_run
from runlog.events import parse_line

GAME = Path(__file__).resolve().parents[2] / "games" / "fixture"


@pytest.fixture(scope="module")
def arms(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    out = tmp_path_factory.mktemp("arms")
    return record_arms(GAME, out)


def _events(path: Path) -> list:
    with zipfile.ZipFile(path) as archive:
        return [parse_line(line) for line in archive.read("events.jsonl").decode().splitlines()]


def test_the_two_arms_reach_different_milestones_on_the_same_step_budget(arms) -> None:
    result = compare_arms(arms["with_memory"], arms["without_memory"])
    assert result["ok"] is True
    assert result["with_memory"]["steps"] == result["without_memory"]["steps"] == 2
    assert result["with_memory"]["score"] > result["without_memory"]["score"]
    assert result["without_memory"]["score"] == 1
    assert [bit["bit"] for bit in result["with_memory"]["milestones"]] == [0, 1]
    assert [bit["bit"] for bit in result["without_memory"]["milestones"]] == [0]


def test_every_number_printed_comes_from_that_arm_s_own_events(arms) -> None:
    result = compare_arms(arms["with_memory"], arms["without_memory"])
    for key, enabled in (("with_memory", True), ("without_memory", False)):
        events = _events(arms[key])
        report = verify_bundle(arms[key].read_bytes())
        assert report.ok and report.summary["progress_score"] == result[key]["score"]
        assert report.summary["steps"] == result[key]["steps"]
        assert report.summary["events"] == result[key]["events"]
        assert result[key]["memory_enabled"] is enabled
        assert result[key]["memory"]["writes"] == sum(e.type == "mem.write" for e in events)
        assert result[key]["memory"]["rejections"] == sum(e.type == "mem.reject" for e in events)
        assert result[key]["memory"]["reads"] == sum(
            e.type == "mem.read" and e.data.get("op") == "read" for e in events
        )
        assert result[key]["memory"]["injections"] == sum(
            e.type == "mem.read" and e.data.get("op") == "inject" for e in events
        )
        assert result[key]["tool_calls"] == sum(
            (e.type == "action" and e.data.get("ok") is True)
            or e.type == "mem.write"
            or (e.type == "mem.read" and e.data.get("op") == "read")
            for e in events
        )
        assert result[key]["model_calls"] == sum(e.type == "model.call" for e in events)
        # The score the bundle reports and the milestones in the table are the same claim.
        mask = sum(1 << bit["bit"] for bit in result[key]["milestones"])
        assert mask == report.summary["milestones_mask"]


def test_the_table_shows_both_arms_side_by_side(arms) -> None:
    table = render(compare_arms(arms["with_memory"], arms["without_memory"]))
    lines = table.splitlines()
    header = next(line for line in lines if "with memory" in line and "without memory" in line)
    assert header.split() == ["with", "memory", "without", "memory"]
    assert any(line.startswith("score") and "2" in line and "1" in line for line in lines)
    assert "press Right" in table and "mem_read" in table
    assert "not model performance" in table


def test_only_memory_differs_between_the_two_arms(arms) -> None:
    result = compare_arms(arms["with_memory"], arms["without_memory"])
    assert result["difference"]["steps"] == 0 and result["difference"]["score"] == 1
    assert result["difference"]["by_step"] == [
        {
            "step": 1,
            "with_memory": "press Right x3, press Down x3, mem_write route.md",
            "without_memory": "press Right x3, press Down x3",
        },
        {
            "step": 2,
            "with_memory": "mem_read route.md, press Right x8, press Right x4, press Right x1",
            "without_memory": "press Right x3, press Down x3",
        },
    ]


def test_compare_refuses_two_arms_with_the_same_memory_setting(arms) -> None:
    with pytest.raises(ComparisonError, match="one memory-enabled and one memory-disabled"):
        compare_arms(arms["with_memory"], arms["with_memory"])


def test_compare_refuses_arms_that_differ_in_more_than_memory(arms, tmp_path) -> None:  # type: ignore[no-untyped-def]
    other = make_demo(GAME, tmp_path / "other.zip")
    assert other["memory_enabled"] is True
    with pytest.raises(ComparisonError):
        compare_arms(arms["with_memory"], tmp_path / "other.zip")


def test_compare_refuses_arms_whose_actions_match(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """The regression guard behind the gate: if memory ever stops changing what the agent does, the
    two arms run the same actions and `make compare` fails instead of printing a difference."""
    same_script = [
        ScriptedStep((("press", {"buttons": ["Right"] * 3, "hold_frames": 1}),)),
        ScriptedStep((("press", {"buttons": ["Down"] * 3, "hold_frames": 1}),)),
    ]
    for name, enabled in (("on.zip", True), ("off.zip", False)):
        record_scripted_run(
            GAME,
            tmp_path / name,
            memory_enabled=enabled,
            model_id=ARM_MODEL_ID,
            script=same_script,
            max_steps=2,
        )
    with pytest.raises(ComparisonError, match="same actions"):
        compare_arms(tmp_path / "on.zip", tmp_path / "off.zip")


def test_record_arms_writes_two_verifiable_exports(arms) -> None:
    assert sorted(arms) == ["with_memory", "without_memory"]
    for path in arms.values():
        assert path.exists()
        report = verify_bundle(path.read_bytes())
        assert report.ok, report.problems
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        assert manifest["mode"] == "demo" and manifest["provider"] == "fake"
