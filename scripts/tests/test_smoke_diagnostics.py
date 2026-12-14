import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import smoke_diagnostics as d

COMPOSE = ["docker", "compose", "-p", "memorylab-smoke", "-f", "compose.yaml"]


def _logs(cmds: list[list[str]]) -> list[str]:
    return next(c for c in cmds if "logs" in c)


def _inspects(cmds: list[list[str]]) -> list[list[str]]:
    return [c for c in cmds if c[:2] == ["docker", "inspect"]]


def test_the_dump_carries_what_distinguishes_a_crash_from_a_stall() -> None:
    """A service's log is only its startup banner (uvicorn runs with --no-access-log), so the dump needs timestamps, a wider
    tail and the container state, or a failed smoke leaves nothing to read."""
    ids = {"api": "id-api", "orchestrator": "id-orch", "ingest": "id-ingest"}
    cmds = d.failure_dump_commands(COMPOSE, ids)
    logs = _logs(cmds)
    assert "--timestamps" in logs
    assert logs[logs.index("--tail") + 1] == d.DUMP_TAIL and int(d.DUMP_TAIL) > 25
    for service in ("api", "orchestrator", "ingest"):
        assert service in logs
    inspects = _inspects(cmds)
    assert [c[-1] for c in inspects] == ["id-api", "id-orch", "id-ingest"]
    fmt = inspects[0][inspects[0].index("--format") + 1]
    assert "OOMKilled" in fmt and "RestartCount" in fmt and "ExitCode" in fmt and "StartedAt" in fmt
    assert any("ps" in c for c in cmds)


def test_a_container_that_is_not_up_is_not_inspected() -> None:
    cmds = d.failure_dump_commands(COMPOSE, {"api": "id-api", "orchestrator": "", "ingest": "id-ingest"})
    assert [c[-1] for c in _inspects(cmds)] == ["id-api", "id-ingest"]
    assert _inspects(d.failure_dump_commands(COMPOSE, {})) == []
