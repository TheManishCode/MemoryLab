"""What the launch smoke captures when a step fails.

Every service runs uvicorn with `--no-access-log`, so a service's log holds only its startup banner: a 25-line tail of a
healthy stack shows "Started server process" and says nothing about the failure, and the lines carry no timestamp of their
own. A run that stalls (a fork that never leaves `queued`) therefore leaves no evidence of whether a container crashed,
was OOM-killed, restarted, or simply never started the work.

The dump is built from these commands: the compose state, a timestamped tail of the services that decide a run's fate,
and each container's own state (exit code, OOMKilled, RestartCount, start time) so those facts are read rather than
inferred. Kept free of third-party imports so the isolated test run can check it.
"""

DUMP_SERVICES = ("api", "orchestrator", "ingest")
DUMP_TAIL = "200"
DUMP_LIMIT = 12_000
INSPECT_FORMAT = ("{{.Name}} status={{.State.Status}} exit={{.State.ExitCode}} "
                  "oom={{.State.OOMKilled}} restarts={{.RestartCount}} started={{.State.StartedAt}}")


def failure_dump_commands(compose: list[str], ids: dict[str, str]) -> list[list[str]]:
    """The commands to run when a step fails, in order. `ids` maps a service to its container id, empty when it is not up."""
    cmds = [[*compose, "ps", "-a"],
            [*compose, "logs", "--no-color", "--timestamps", "--tail", DUMP_TAIL, *DUMP_SERVICES]]
    cmds.extend(["docker", "inspect", "--format", INSPECT_FORMAT, ids[service]] for service in DUMP_SERVICES if ids.get(service))
    return cmds
