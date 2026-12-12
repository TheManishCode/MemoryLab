"""Run the documented offline demo through the installed CLI, without services."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "packages" / "games" / "fixture"


def runlog(*args: str) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-m", "runlog", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    result_json: dict[str, Any] = json.loads(result.stdout)
    return result_json


def main() -> None:
    with TemporaryDirectory(prefix="memorylab-replay-smoke-") as scratch:
        enabled, disabled = (str(Path(scratch) / name) for name in ("enabled.zip", "disabled.zip"))
        for path, flags in ((enabled, []), (disabled, ["--no-memory"])):
            generated = runlog("demo", "--game", str(FIXTURE), "--out", path, *flags)
            report = runlog("verify", path, "--game", str(FIXTURE), "--sha256", generated["sha256"])
            if report["reexecution"] != {
                "mismatches": [],
                "ok": True,
                "score": 1,
                "steps_checked": 2,
            }:
                raise SystemExit("offline demo did not reproduce both turns")
        comparison = runlog("compare-demo", enabled, disabled)
        expected = {
            "memory_enabled": {"writes": 1, "reads": 1, "rejections": 0, "score": 1},
            "memory_disabled": {"writes": 0, "reads": 0, "rejections": 2, "score": 1},
        }
        if comparison["kind"] != "scripted_demo" or any(
            comparison[key] != value for key, value in expected.items()
        ):
            raise SystemExit("offline demo did not reproduce the expected memory outcomes")
        print(json.dumps(comparison, sort_keys=True))


if __name__ == "__main__":
    main()
