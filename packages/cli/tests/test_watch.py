import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, Self, cast

import pytest
from websockets.exceptions import WebSocketException

from memorylab_cli.app import App
from memorylab_cli.commands import watch as watch_module
from memorylab_cli.commands.watch import Watcher, watch_run
from memorylab_cli.errors import CliError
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


class _Out:
    """Just the two write paths the watcher uses."""

    def __init__(self) -> None:
        self.as_json = False
        self.lines: list[str] = []
        self.notes: list[str] = []

    def line(self, text: str) -> None:
        self.lines.append(text)

    def note(self, text: str) -> None:
        self.notes.append(text)


class _Api:
    """The run's event log behind the two endpoints the watcher reads."""

    def __init__(self, events: list[dict[str, Any]], status: str = "running",
                 ticket_errors: list[Exception] | None = None) -> None:
        self.events, self.status, self.tickets = events, status, 0
        self.ticket_errors = list(ticket_errors or [])
        self.store = SimpleNamespace(load=lambda: None)

    def get(self, path: str, *, params: dict[str, int], auth: bool) -> dict[str, Any]:
        assert auth is False
        if path == "/runs/r/events":
            after = params["after_seq"]
            return {"events": [e for e in self.events if e["seq"] > after][:params["limit"]]}
        assert path == "/runs/r"
        return {"status": self.status}

    def post(self, path: str, *, auth: bool) -> dict[str, str]:
        assert path == "/runs/r/stream-ticket" and auth is False
        if self.ticket_errors:
            raise self.ticket_errors.pop(0)
        self.tickets += 1
        return {"ticket": f"t{self.tickets}"}


class _Socket:
    """A WebSocket that replays scripted messages, then raises whatever is scripted last."""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.sent: list[dict[str, Any]] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def recv(self, timeout: float | None = None) -> str:
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return json.dumps(item)


def _app(api: _Api, out: _Out, sleep: Callable[[float], None]) -> App:
    cfg = SimpleNamespace(ws_base="ws://api.test", web_url="http://web.test")
    return cast(App, SimpleNamespace(api=api, out=out, cfg=cfg))


def _sessions(monkeypatch: pytest.MonkeyPatch, sessions: list[list[Any]]) -> list[_Socket]:
    """Replace the WebSocket dial: each session is a socket script, or an exception the dial itself raises."""
    opened: list[_Socket] = []

    def connect(url: str, **kwargs: object) -> _Socket:
        assert url.startswith("ws://api.test/ws/runs/r?ticket=t")
        script = sessions.pop(0)
        if len(script) == 1 and isinstance(script[0], Exception) and isinstance(script[0], OSError):
            raise script[0]
        socket = _Socket(script)
        opened.append(socket)
        return socket

    monkeypatch.setattr(watch_module, "connect", connect)
    return opened


EVENTS = [
    {"seq": 1, "step": 1, "type": "obs", "data": {"score": 1}},
    {"seq": 2, "step": 1, "type": "run.state", "data": {"state": "completed"}},
]


def test_watch_resumes_from_the_last_seq_after_a_dropped_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    api, out = _Api(EVENTS), _Out()
    sleeps: list[float] = []
    opened = _sessions(monkeypatch, [
        [{"t": "event", **EVENTS[0]}, WebSocketException("connection reset")],
        [{"t": "event", **EVENTS[1]}],
    ])

    assert Watcher(_app(api, out, sleeps.append), "r", sleep=sleeps.append).run(poll_only=False, from_start=True) == 0
    assert len(opened) == 2, "the watcher should reconnect once after a single drop"
    assert opened[0].sent == [], "there is nothing to resume before the first event"
    assert opened[1].sent == [{"t": "resume", "after_seq": 1}], "a reconnect must resume after the last event shown"
    assert [line.split()[0] for line in out.lines] == ["1", "2"], "each event is shown exactly once"
    assert "disconnected; resuming (1/3)" in out.notes
    assert sleeps == [1.1], "one wait between the two attempts"


def test_watch_does_not_repeat_events_the_server_sends_again_on_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    api, out = _Api(EVENTS), _Out()
    sleeps: list[float] = []
    _sessions(monkeypatch, [
        [{"t": "event", **EVENTS[0]}, WebSocketException("connection reset")],
        [{"t": "event", **EVENTS[0]}, {"t": "event", **EVENTS[1]}],
    ])

    assert Watcher(_app(api, out, sleeps.append), "r", sleep=sleeps.append).run(poll_only=False, from_start=True) == 0
    assert [line.split()[0] for line in out.lines] == ["1", "2"], "a replayed event is not shown twice"


def test_watch_says_which_events_a_reconnect_could_not_recover(monkeypatch: pytest.MonkeyPatch) -> None:
    gap = [EVENTS[0], {"seq": 4, "step": 2, "type": "obs", "data": {"score": 2}},
           {"seq": 5, "step": 2, "type": "run.state", "data": {"state": "completed"}}]
    api, out = _Api(gap), _Out()
    sleeps: list[float] = []
    _sessions(monkeypatch, [
        [{"t": "event", **gap[0]}, WebSocketException("connection reset")],
        [{"t": "event", **gap[1]}, {"t": "event", **gap[2]}],
    ])

    assert Watcher(_app(api, out, sleeps.append), "r", sleep=sleeps.append).run(poll_only=False, from_start=True) == 0
    assert [line.split()[0] for line in out.lines] == ["1", "4", "5"]
    assert "events 2..3 were not delivered" in out.notes, "a hole in the stream must not pass silently"


def test_watch_falls_back_to_polling_after_repeated_stream_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    api, out = _Api(EVENTS), _Out()
    sleeps: list[float] = []
    _sessions(monkeypatch, [[OSError("connection refused")] for _ in range(watch_module.MAX_WS_FAILURES)])

    assert Watcher(_app(api, out, sleeps.append), "r", sleep=sleeps.append).run(poll_only=False, from_start=True) == 0
    assert api.tickets == watch_module.MAX_WS_FAILURES, "one ticket per attempt, no more"
    assert "falling back to polling /events" in out.notes
    assert [line.split()[0] for line in out.lines] == ["1", "2"]
    assert sleeps == [1.1, 2.2], "no wait after the last failure: polling starts straight away"

def test_watch_keeps_streaming_after_drops_that_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    events = [
        {"seq": 1, "step": 1, "type": "obs", "data": {"score": 1}},
        {"seq": 2, "step": 2, "type": "obs", "data": {"score": 2}},
        {"seq": 3, "step": 3, "type": "obs", "data": {"score": 3}},
        {"seq": 4, "step": 3, "type": "run.state", "data": {"state": "completed"}},
    ]
    api, out = _Api(events), _Out()
    sleeps: list[float] = []
    sessions: list[list[Any]] = [[{"t": "event", **e}, WebSocketException("connection reset")] for e in events[:3]]
    sessions.append([{"t": "event", **events[3]}])
    opened = _sessions(monkeypatch, sessions)

    assert Watcher(_app(api, out, sleeps.append), "r", sleep=sleeps.append).run(poll_only=False, from_start=True) == 0
    assert len(opened) == 4, "each drop is retried: every reconnect before this one streamed events"
    assert "falling back to polling /events" not in out.notes, "a stream that keeps recovering is still working"
    assert [line.split()[0] for line in out.lines] == ["1", "2", "3", "4"]


def test_watch_retries_when_the_ticket_request_itself_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    api = _Api(EVENTS, ticket_errors=[CliError("network", "could not reach the API")])
    out = _Out()
    sleeps: list[float] = []
    opened = _sessions(monkeypatch, [[{"t": "event", **EVENTS[0]}, {"t": "event", **EVENTS[1]}]])

    assert Watcher(_app(api, out, sleeps.append), "r", sleep=sleeps.append).run(poll_only=False, from_start=True) == 0
    assert api.tickets == 1 and len(opened) == 1, "the failed ticket is asked for again, then the stream opens"
    assert "disconnected; resuming (1/3)" in out.notes, "a blip asking for a ticket is a disconnect, not a fatal error"
    assert [line.split()[0] for line in out.lines] == ["1", "2"]


def test_watch_surfaces_a_ticket_error_that_is_not_a_network_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    api = _Api(EVENTS, ticket_errors=[CliError("not_found", "no such run", 404)])
    out = _Out()
    _sessions(monkeypatch, [])

    with pytest.raises(CliError) as raised:
        Watcher(_app(api, out, lambda _: None), "r").run(poll_only=False, from_start=True)
    assert raised.value.code == "not_found", "a missing run is reported, not retried"


def test_a_watch_interrupted_by_the_user_keeps_the_usual_interrupt_exit() -> None:
    def interrupt(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt

    api = SimpleNamespace(get=interrupt, post=interrupt, store=SimpleNamespace(load=lambda: None))
    app = cast(App, SimpleNamespace(api=api, out=_Out(),
                                    cfg=SimpleNamespace(ws_base="ws://api.test", web_url="http://web.test")))

    with pytest.raises(KeyboardInterrupt):
        watch_run(app, "r")
