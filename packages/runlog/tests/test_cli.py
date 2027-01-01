import json
import zipfile
from pathlib import Path

import pytest

from helpers import press, produce_run, step
from runlog.bundle import build_export
from runlog.cli import main


def test_cli_agrees_with_reexecution(game_bundle, store, tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    run_id, _, _, _ = produce_run(game_bundle, store, script=[step(press("Right"))])
    build_export(store, run_id)
    bundle = tmp_path / "run.zip"
    bundle.write_bytes(store.get(f"runs/{run_id}/bundle.zip"))
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    assert main(["verify", str(bundle), "--game", str(game)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True and report["reexecution"]["ok"] is True
    assert report["checks"] == {"expected_sha256": None, "archive": True, "emulator": True}


@pytest.mark.parametrize("replay_ok", [True, False])
def test_cli_json_and_exit_code_use_same_replay_verdict(
    game_bundle, store, tmp_path, capsys, monkeypatch, replay_ok
) -> None:  # type: ignore[no-untyped-def]
    run_id, _, _, _ = produce_run(game_bundle, store)
    build_export(store, run_id)
    bundle = tmp_path / "run.zip"
    bundle.write_bytes(store.get(f"runs/{run_id}/bundle.zip"))
    monkeypatch.setattr("runlog.cli.load_bundle", lambda path: game_bundle)
    monkeypatch.setattr("runlog.cli.reexecute", lambda events, game: {"ok": replay_ok})

    assert main(["verify", str(bundle), "--game", "unused"]) == (0 if replay_ok else 1)
    assert json.loads(capsys.readouterr().out)["ok"] is replay_ok


@pytest.mark.parametrize("field", ["rom_info", "start_state_sha256", "state_map", "release_frames"])
def test_cli_refuses_a_different_game_before_replay(
    game_bundle, store, tmp_path, capsys, monkeypatch, field
) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    run_id, _, _, _ = produce_run(game_bundle, store)
    build_export(store, run_id)
    bundle = tmp_path / "run.zip"
    bundle.write_bytes(store.get(f"runs/{run_id}/bundle.zip"))
    changes = {
        "rom_info": replace(game_bundle.rom_info, sha256="0" * 64),
        "start_state_sha256": "0" * 64,
        "state_map": replace(game_bundle.state_map, sha256="0" * 64),
        "release_frames": game_bundle.release_frames + 1,
    }
    monkeypatch.setattr(
        "runlog.cli.load_bundle", lambda path: replace(game_bundle, **{field: changes[field]})
    )

    def no_replay(*args):  # type: ignore[no-untyped-def]
        pytest.fail("the emulator should not run with a mismatched game")

    monkeypatch.setattr("runlog.cli.reexecute", no_replay)
    assert main(["verify", str(bundle), "--game", "unused"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    assert report["problems"] and "does not match" in report["problems"][0]


def test_fork_can_be_verified_but_not_reexecuted_from_the_default_start(
    game_bundle, store, tmp_path, capsys, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    parent_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    run_id, _, _, _ = produce_run(
        game_bundle,
        store,
        extra_event=("fork.start", 0, {"parent_run_id": parent_id, "parent_step": 2}),
    )
    build_export(store, run_id)
    bundle = tmp_path / "fork.zip"
    bundle.write_bytes(store.get(f"runs/{run_id}/bundle.zip"))
    assert main(["verify", str(bundle)]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    monkeypatch.setattr("runlog.cli.load_bundle", lambda path: game_bundle)
    monkeypatch.setattr("runlog.cli.reexecute", lambda *args: pytest.fail("fork is not replayable"))
    assert main(["verify", str(bundle), "--game", "unused"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and "reexecution" not in report
    assert "parent checkpoint" in report["problems"][0]


@pytest.mark.parametrize("matches", [True, False])
def test_cli_can_verify_the_export_digest(game_bundle, store, tmp_path, capsys, matches) -> None:  # type: ignore[no-untyped-def]
    run_id, _, _, _ = produce_run(game_bundle, store, script=[step(press("Right"))])
    export = build_export(store, run_id)
    bundle = tmp_path / "run.zip"
    bundle.write_bytes(store.get(f"runs/{run_id}/bundle.zip"))
    digest = export.sha256 if matches else "0" * 64
    assert main(["verify", str(bundle), "--sha256", digest]) == (0 if matches else 1)
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is matches
    assert report["checks"] == {
        "expected_sha256": matches,
        "archive": True if matches else None,
        "emulator": None,
    }
    if not matches:
        assert report["problems"] == ["archive SHA-256 does not match the expected digest"]
        assert report["summary"] == {}


def test_cli_reports_an_unreadable_export_as_json(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert main(["verify", str(tmp_path / "missing.zip")]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "ok": False,
        "problems": ["could not read the export bundle"],
        "summary": {},
        "checks": {"expected_sha256": None, "archive": None, "emulator": None},
    }


def test_demo_generates_an_export_that_replays_offline(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    export = tmp_path / "demo.zip"
    assert main(["demo", "--game", str(game), "--out", str(export)]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["provider"] == "scripted"
    with zipfile.ZipFile(export) as archive:
        history = [json.loads(line) for line in archive.read("memory/history.jsonl").splitlines()]
        final = json.loads(archive.read("memory/final.json"))
        events = [json.loads(line) for line in archive.read("events.jsonl").splitlines()]
    assert [(row["step"], row["path"]) for row in history] == [(1, "route.md")]
    assert final["route.md"]["content"] == "Head south at the next turn."
    assert any(
        event["type"] == "mem.read" and event["step"] == 2 and event["data"]["path"] == "route.md"
        for event in events
    )
    assert main(["verify", str(export), "--game", str(game), "--sha256", created["sha256"]]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True and report["summary"]["progress_score"] >= 1
    assert report["reexecution"]["steps_checked"] == 2
    before = export.read_bytes()
    assert main(["demo", "--game", str(game), "--out", str(export)]) == 1
    assert export.read_bytes() == before


def test_demo_without_memory_keeps_the_same_script_and_rejects_memory_calls(
    tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    export = tmp_path / "no-memory.zip"
    assert main(["demo", "--game", str(game), "--out", str(export), "--no-memory"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["memory_enabled"] is False
    with zipfile.ZipFile(export) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        events = [json.loads(line) for line in archive.read("events.jsonl").splitlines()]
        assert archive.read("memory/history.jsonl") == b""
    assert manifest["mode"] == "demo" and manifest["memory"]["enabled"] is False
    assert [e["data"]["reason"] for e in events if e["type"] == "mem.reject"] == [
        "memory_disabled",
        "memory_disabled",
    ]
    assert main(["verify", str(export), "--game", str(game)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["summary"]["progress_score"] == 1
    assert report["reexecution"]["steps_checked"] == 2


def test_compare_scripted_demos_reports_memory_not_model_performance(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    enabled, disabled = tmp_path / "with.zip", tmp_path / "without.zip"
    for path, args in ((enabled, []), (disabled, ["--no-memory"])):
        assert main(["demo", "--game", str(game), "--out", str(path), *args]) == 0
    capsys.readouterr()
    assert main(["compare-demo", str(disabled), str(enabled)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["kind"] == "scripted_demo"
    assert report["memory_enabled"] == {"writes": 1, "reads": 1, "rejections": 0, "score": 1}
    assert report["memory_disabled"] == {"writes": 0, "reads": 0, "rejections": 2, "score": 1}
    assert main(["compare-demo", str(enabled), str(enabled)]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    disabled.write_bytes(b"not a zip")
    assert main(["compare-demo", str(enabled), str(disabled)]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_compare_arms_records_both_arms_and_prints_them(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    out = tmp_path / "arms"
    assert main(["compare-arms", "--game", str(game), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "with memory" in printed and "without memory" in printed
    assert "score" in printed and "not model performance" in printed
    assert (out / "with-memory.zip").exists() and (out / "without-memory.zip").exists()


def test_compare_arms_json_carries_the_numbers_the_table_shows(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    assert main(["compare-arms", "--game", str(game), "--out", str(tmp_path / "arms"), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True and report["kind"] == "scripted_arms"
    assert report["with_memory"]["score"] > report["without_memory"]["score"]
    assert report["with_memory"]["memory"]["writes"] == 1
    assert report["without_memory"]["memory"]["writes"] == 0
    assert [row["step"] for row in report["difference"]["by_step"]] == [1, 2]


def test_compare_arms_will_not_overwrite_a_recorded_arm(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    out = tmp_path / "arms"
    assert main(["compare-arms", "--game", str(game), "--out", str(out)]) == 0
    capsys.readouterr()
    assert main(["compare-arms", "--game", str(game), "--out", str(out)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and report["problems"]


def test_bench_json_reports_the_numbers_it_measured(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    assert main(["bench", "--game", str(game), "--steps", "5", "--bucket-steps", "4", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True and report["kind"] == "bench"
    assert report["local"]["steps"] == 5 and report["local"]["bundle_bytes"] > 0
    assert report["bucket"]["requests"] >= report["bucket"]["events"]


def test_bench_prints_a_table_by_default(capsys) -> None:  # type: ignore[no-untyped-def]
    game = Path(__file__).resolve().parents[2] / "games" / "fixture"
    assert main(["bench", "--game", str(game), "--steps", "4", "--bucket-steps", "3"]) == 0
    printed = capsys.readouterr().out
    assert "measured by this command" in printed and "per event" in printed


def test_bench_reports_a_game_directory_it_cannot_read(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    """A wrong --game path raised BundleError past the handler that catches every other bad input, so the command
    answered with a traceback instead of the problem it reports everywhere else."""
    code = main(["bench", "--game", str(tmp_path), "--steps", "5"])
    captured = capsys.readouterr()
    assert code == 1
    document = json.loads(captured.out)
    assert document["ok"] is False
    assert "bundle.json" in document["problems"][0]
    assert "Traceback" not in captured.err


def test_compare_arms_reports_a_game_directory_it_cannot_read(tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    """The same wrong --game path raised the same BundleError here, so the second command answered with a traceback
    too."""
    code = main(["compare-arms", "--game", str(tmp_path), "--out", str(tmp_path / "arms")])
    captured = capsys.readouterr()
    assert code == 1
    document = json.loads(captured.out)
    assert document["ok"] is False
    assert "bundle.json" in document["problems"][0]
    assert "Traceback" not in captured.err
