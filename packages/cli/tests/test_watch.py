from types import SimpleNamespace
from typing import cast

import pytest

from memorylab_cli.app import App
from memorylab_cli.commands.watch import Watcher
from memorylab_cli.exitcodes import EXIT_CODES


@pytest.mark.parametrize("status,exit_code", [("completed", 0), ("failed", EXIT_CODES["run_failed"])])
def test_watch_from_now_exits_for_a_run_already_finished(status: str, exit_code: int) -> None:
    state = {"seq": 5, "type": "run.state", "data": {"state": status}}

    def get(path: str, *, params: dict[str, int], auth: bool) -> dict[str, object]:
        assert path == "/runs/r/events" and auth is False
        return {"events": [state] if params["after_seq"] == 0 else []}

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("a finished run should not open a stream or sleep")

    api = SimpleNamespace(get=get, post=unexpected, store=SimpleNamespace(load=lambda: None))
    app = cast(App, SimpleNamespace(api=api))
    assert Watcher(app, "r", sleep=unexpected).run(poll_only=False, from_start=False) == exit_code
