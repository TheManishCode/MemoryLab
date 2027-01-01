"""`python -m runlog verify bundle.zip [--game DIR]`: check an export bundle offline."""

import argparse
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

from labharness.bundle import GameBundle, load_bundle
from labharness.constants import semantics_sha256
from labharness.errors import BundleError, HarnessError

from .bench import BUCKET_STEPS, LONG_STEPS, run_bench
from .bench import render as render_bench
from .bundle import BundleReport, verify_bundle
from .compare_arms import ComparisonError, compare_arms, record_arms, render
from .compare_demo import DemoComparisonError, compare_demos
from .demo import make_demo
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
    v.add_argument("--sha256", help="expected SHA-256 of the ZIP, from a trusted source")
    v.add_argument(
        "--game", help="game bundle directory: also re-execute the run and compare every step"
    )
    demo = sub.add_parser("demo", help="create a scripted export without a server or provider key")
    demo.add_argument(
        "--game", type=Path, required=True, help="bundled MemoryLab fixture directory"
    )
    demo.add_argument("--out", type=Path, required=True, help="new ZIP file to write")
    demo.add_argument(
        "--no-memory", action="store_true", help="run the same script with memory disabled"
    )
    compare = sub.add_parser("compare-demo", help="compare memory behaviour in two scripted demos")
    compare.add_argument("first", type=Path)
    compare.add_argument("second", type=Path)
    arms = sub.add_parser(
        "compare-arms", help="record the same scripted scenario with and without memory, and compare"
    )
    arms.add_argument("--game", type=Path, required=True, help="bundled MemoryLab fixture directory")
    arms.add_argument("--out", type=Path, required=True, help="directory to write both exports into")
    arms.add_argument("--json", action="store_true", help="machine-readable report instead of the table")
    bench = sub.add_parser("bench", help="measure what a recorded run costs: requests, bundle size, append")
    bench.add_argument("--game", type=Path, required=True, help="bundled MemoryLab fixture directory")
    bench.add_argument("--steps", type=int, default=LONG_STEPS, help="steps for the local run")
    bench.add_argument("--bucket-steps", type=int, default=BUCKET_STEPS, help="steps for the bucket run")
    bench.add_argument("--json", action="store_true", help="machine-readable report instead of the table")
    args = parser.parse_args(argv)
    if args.cmd == "bench":
        try:
            result = run_bench(args.game, steps=args.steps, bucket_steps=args.bucket_steps)
        except ImportError:
            result = {
                "ok": False,
                "problems": ["the bucket arm needs the development dependencies: uv sync --all-packages --all-groups"],
            }
        except (OSError, ValueError, HarnessError) as exc:
            # A wrong --game path raises BundleError, which is neither of the two above: it escaped the handler and the
            # command answered with a traceback.
            result = {"ok": False, "problems": [str(exc)]}
        if result["ok"] and not args.json:
            print(render_bench(result))
        else:
            print(json.dumps(result, indent=1, sort_keys=True))
        return 0 if result["ok"] else 1
    if args.cmd == "compare-arms":
        try:
            paths = record_arms(args.game, args.out)
            comparison = compare_arms(paths["with_memory"], paths["without_memory"])
        except OSError as exc:
            comparison = {"ok": False, "problems": [f"could not write both arms ({type(exc).__name__})"]}
        except (ComparisonError, ValueError, HarnessError) as exc:
            comparison = {"ok": False, "problems": [str(exc)]}
        if comparison["ok"] and not args.json:
            print(render(comparison))
            print()
            print(f"wrote {paths['with_memory']} and {paths['without_memory']}")
        else:
            print(json.dumps(comparison, indent=1, sort_keys=True))
        return 0 if comparison["ok"] else 1
    if args.cmd == "compare-demo":
        try:
            comparison = compare_demos(args.first, args.second)
        except OSError:
            comparison = {"ok": False, "problems": ["could not read both demo archives"]}
        except DemoComparisonError as exc:
            comparison = {"ok": False, "problems": [str(exc)]}
        except KeyError, TypeError, AttributeError, zipfile.BadZipFile:
            comparison = {"ok": False, "problems": ["malformed demo archive"]}
        print(json.dumps(comparison, indent=1, sort_keys=True))
        return 0 if comparison["ok"] else 1
    if args.cmd == "demo":
        try:
            result = make_demo(args.game, args.out, memory_enabled=not args.no_memory)
        except (OSError, HarnessError, ValueError) as exc:
            print(f"could not create demo: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    expected = args.sha256
    if expected is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        v.error("--sha256 must be 64 hexadecimal characters")
    try:
        blob = Path(args.bundle).read_bytes()
    except OSError:
        blob = None
    checks: dict[str, bool | None] = {"expected_sha256": None, "archive": None, "emulator": None}
    if blob is None:
        report = BundleReport(False, ["could not read the export bundle"])
    else:
        if expected is not None:
            checks["expected_sha256"] = hashlib.sha256(blob).hexdigest() == expected.lower()
        if checks["expected_sha256"] is False:
            report = BundleReport(False, ["archive SHA-256 does not match the expected digest"])
        else:
            report = verify_bundle(blob)
            checks["archive"] = report.ok
    out: dict[str, object] = {
        "problems": report.problems,
        "summary": report.summary,
        "checks": checks,
    }
    if args.game and blob is not None and report.ok:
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
                        checks["emulator"] = report.ok
    report.ok = report.ok and not report.problems
    out["ok"] = report.ok
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0 if report.ok else 1
