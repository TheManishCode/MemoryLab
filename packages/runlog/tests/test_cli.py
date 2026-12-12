import json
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
