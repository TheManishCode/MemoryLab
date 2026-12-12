"""`python -m runlog verify bundle.zip [--game DIR]`: check an export bundle offline."""

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

from labharness.bundle import GameBundle, load_bundle
from labharness.constants import semantics_sha256
from labharness.errors import BundleError

from .bundle import verify_bundle
from .events import parse_line
from .replay import reexecute


def _game_mismatches(manifest: dict[str, Any], game: GameBundle) -> list[str]:
    recorded = manifest.get("game")
    if not isinstance(recorded, dict):
        return ["manifest has no replay game details"]
    fields = (
        ("game ID", recorded.get("id"), game.game_id),
        ("ROM hash", recorded.get("rom_sha256"), game.rom_info.sha256),
        ("state map hash", recorded.get("state_map_sha256"), game.state_map.sha256),
        ("start state hash", manifest.get("start_state_sha256"), game.start_state_sha256),
        ("PyBoy version", manifest.get("pyboy_version"), game.pyboy_version),
        ("input release timing", manifest.get("release_frames"), game.release_frames),
        (
            "input semantics hash",
            manifest.get("semantics_sha256"),
            semantics_sha256(game.release_frames),
        ),
    )
    return [
        f"supplied game's {name} does not match the manifest"
        for name, expected, actual in fields
        if expected != actual
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runlog")
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify", help="verify an export bundle")
    v.add_argument("bundle")
    v.add_argument(
        "--game", help="game bundle directory: also re-execute the run and compare every step"
    )
    args = parser.parse_args(argv)
    blob = Path(args.bundle).read_bytes()
    report = verify_bundle(blob)
    out: dict[str, object] = {"problems": report.problems, "summary": report.summary}
    if args.game and report.ok:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            events = [
                parse_line(line) for line in archive.read("events.jsonl").decode().splitlines()
            ]
            if manifest.get("parent") is not None or any(
                event.type == "fork.start" for event in events
            ):
                report.problems.append(
                    "cannot re-execute a fork from the default start; its parent checkpoint is required"
                )
            else:
                try:
                    game = load_bundle(args.game)
                except BundleError, OSError:
                    report.problems.append("could not load the supplied game bundle")
                else:
                    report.problems.extend(_game_mismatches(manifest, game))
                    if not report.problems:
                        rex = reexecute(events, game)
                        out["reexecution"] = rex
                        report.ok = rex["ok"]
    report.ok = report.ok and not report.problems
    out["ok"] = report.ok
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0 if report.ok else 1
