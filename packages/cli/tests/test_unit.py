"""CLI units that need no server: exit codes, secrets, session file, terminal safety, the API client's refresh logic."""

import json
import os
import pickle
import stat
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import click
import httpx
import pytest
from click.testing import CliRunner

from memorylab_cli.api import Api
from memorylab_cli.commands.account import _retry_delay, delete_account_when_runs_stop
from memorylab_cli.commands.runs import MAX_PRESET_TEXT_CHARS, _all_events, _read_preset_text, _write_atomic
from memorylab_cli.config import Config, from_env
from memorylab_cli.errors import CliError
from memorylab_cli.exitcodes import EXIT_CODES, exit_code_for
from memorylab_cli.main import cli
from memorylab_cli.render import safe
from memorylab_cli.secrets import Secret, read_secret
from memorylab_cli.session import Session, SessionStore

CANARY = "sk-ant-CANARY-0123456789abcdef"


def test_the_exit_code_table_is_pinned() -> None:
    assert EXIT_CODES == {
        "unauthenticated": 3, "not_logged_in": 3, "not_found": 4, "validation_failed": 5, "caps_required": 5,
        "invalid_runs": 5, "variable_mismatch": 5, "rate_limited": 6, "key_rejected": 7, "benchmark_patch_invalid": 8,
        "capacity_full": 9, "breaker_open": 10, "export_not_ready": 11, "export_refused": 11, "runs_still_active": 12,
        "report_closed": 12, "not_verified": 12, "limit_reached": 12, "internal": 13, "network": 14, "sha_mismatch": 15,
        "fork_disabled": 16, "config": 17, "payload_too_large": 5, "run_failed": 20, "run_killed": 21}
    assert exit_code_for("something_new") == 1 and len(set(EXIT_CODES.values())) >= 12


def test_a_secret_never_shows_itself() -> None:
    s = Secret(CANARY)
    assert CANARY not in repr(s) and CANARY not in str(s) and CANARY not in f"{s!r} {s}" and CANARY not in f"{[s]}"
    with pytest.raises(TypeError):
        pickle.dumps(s)
    import copy
    with pytest.raises(TypeError):
        copy.deepcopy(s)
    assert s.reveal() == CANARY


def test_the_key_comes_from_stdin_the_environment_or_a_hidden_prompt_in_that_order(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    env_value, stdin_value = "from-env-" + "123456", "from-stdin-" + "123456"
    monkeypatch.setenv("MEMORYLAB_PROVIDER_KEY", env_value)
    assert read_secret("key", from_stdin=True, stdin=io.StringIO(stdin_value + "\n")).reveal() == stdin_value
    assert read_secret("key", from_stdin=False).reveal() == env_value
    assert "MEMORYLAB_PROVIDER_KEY" not in os.environ                    # consumed: child processes do not inherit it
    with pytest.raises(click.UsageError):
        read_secret("key", from_stdin=True, stdin=io.StringIO("\n"))


def test_there_is_no_way_to_pass_the_key_as_an_argument() -> None:
    r = CliRunner().invoke(cli, ["runs", "new", "--api-key", CANARY, "--game", "x"])
    assert r.exit_code == 2 and CANARY not in r.output
    for group in (["runs", "new"], ["fork", "r", "--checkpoint", "c", "--max-steps", "1", "--max-tokens", "1", "--max-wall-s", "1"]):
        r = CliRunner().invoke(cli, [*group, f"--api-key={CANARY}"])
        assert r.exit_code == 2 and CANARY not in r.output
    for name, cmd in (("runs new", cli.commands["runs"].commands["new"]), ("fork", cli.commands["fork"])):  # type: ignore[attr-defined]
        assert not any("api-key" == o.lstrip("-") or o in ("--key", "--provider-key") for p in cmd.params for o in p.opts), name


def test_a_config_file_with_a_key_in_it_is_refused_without_echoing_it(tmp_path: Path) -> None:
    for doc in ({"api_key": CANARY}, {"config": {"apiKey": CANARY}}, {"provider": {"key": CANARY}}, {"x": [{"API_KEY": CANARY}]}):
        f = tmp_path / "c.json"
        f.write_text(json.dumps({"game": "g", **doc}))
        r = CliRunner().invoke(cli, ["runs", "new", "--config", str(f)])
        assert r.exit_code == EXIT_CODES["config"] and CANARY not in r.output and "key field" in r.output
    bad = tmp_path / "bad.json"
    bad.write_text("not json " + CANARY)
    r = CliRunner().invoke(cli, ["runs", "new", "--config", str(bad)])
    assert r.exit_code == EXIT_CODES["config"] and CANARY not in r.output


def test_the_session_file_is_private_and_atomic(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "cfg" / "session.json")
    store.save(Session("a", "r", time.time() + 900, "u", "e@x.test"))
    if os.name != "nt":  # POSIX mode bits; on Windows the file is protected by ACLs, not a mode
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600 and stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    loose = tmp_path / "cfg"
    store.save(Session("a2", "r2", time.time() + 900, "u", "e@x.test"))
    assert store.load().access_token == "a2"  # type: ignore[union-attr]
    assert [p.name for p in loose.iterdir()] == ["session.json"]                # no temp files left behind
    store.path.write_text("{broken")
    assert store.load() is None
    store.clear()
    store.clear()


@pytest.mark.parametrize("text", ["\x1b[2J\x1b[Hhacked", "\x1b]0;title\x07", "a\x9bb", "x\u202ey", "a\x00b", "\r\x08\x08ok", "\x7f"])
def test_terminal_control_sequences_are_neutralised(text: str) -> None:
    out = safe(text)
    assert not any(ord(c) < 32 and c not in "\n\t" or 0x7F <= ord(c) <= 0x9F or c in "\u202a\u202b\u202c\u202d\u202e" for c in out)
    assert safe("plain text\nline two\ttab") == "plain text\nline two\ttab" and safe(None) == "" and safe(7) == "7"


def test_config_defaults_and_overrides(tmp_path: Path) -> None:
    c = from_env({"MEMORYLAB_API_URL": "https://api.example.org/", "MEMORYLAB_CONFIG_DIR": str(tmp_path)})
    assert c.api_base == "https://api.example.org/api/v1" and c.ws_base == "wss://api.example.org"
    assert from_env({}).ws_base == "ws://127.0.0.1:8000" and from_env({}).session_path.name == "session.json"


# ---------------------------------------------------------------- the client: refresh logic against a stub server

def make_api(tmp_path: Path, handler: Any, now: list[float]) -> tuple[Api, SessionStore]:
    cfg = Config("http://api.test", "http://auth.test/auth/v1", "pk-public", "http://web.test", tmp_path)
    store = SessionStore(cfg.session_path)
    return Api(cfg, store, httpx.Client(transport=httpx.MockTransport(handler)), clock=lambda: now[0]), store


def test_an_expiring_token_is_refreshed_before_the_request_and_the_new_refresh_token_is_kept(tmp_path: Path) -> None:
    now, seen = [1000.0], []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.headers.get("authorization")))
        if req.url.path.endswith("/token"):
            assert json.loads(req.content) == {"refresh_token": "r1"} and req.headers["apikey"] == "pk-public"
            return httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2", "expires_in": 900, "user": {"id": "u"}})
        return httpx.Response(200, json={"ok": True})

    api, store = make_api(tmp_path, handler, now)
    store.save(Session("a1", "r1", 1030.0, "u", "e@x.test"))                 # 30 s left: inside the 60 s skew
    assert api.get("/me") == {"ok": True}
    assert seen[-1] == ("/api/v1/me", "Bearer a2")
    saved = store.load()
    assert saved is not None and (saved.access_token, saved.refresh_token, saved.email) == ("a2", "r2", "e@x.test")


def test_a_401_triggers_one_refresh_and_one_retry(tmp_path: Path) -> None:
    now, calls = [1000.0], []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "good", "refresh_token": "r2", "expires_in": 900})
        if req.headers["authorization"] == "Bearer good":
            return httpx.Response(200, json={"v": 1})
        return httpx.Response(401, json={"code": "unauthenticated", "title": "Unauthenticated"})

    api, store = make_api(tmp_path, handler, now)
    store.save(Session("stale", "r1", 99999.0, "u", "e"))
    assert api.get("/me") == {"v": 1}
    assert calls == ["/api/v1/me", "/auth/v1/token", "/api/v1/me"]


def test_a_401_after_the_refresh_is_reported_not_retried_forever(tmp_path: Path) -> None:
    now, calls = [1000.0], []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "still-bad", "refresh_token": "r2", "expires_in": 900})
        return httpx.Response(401, json={"code": "unauthenticated", "title": "Unauthenticated"})

    api, store = make_api(tmp_path, handler, now)
    store.save(Session("x", "r1", 99999.0, "u", "e"))
    with pytest.raises(CliError) as info:
        api.get("/me")
    assert info.value.code == "unauthenticated" and calls.count("/auth/v1/token") == 1 and len(calls) == 3


def test_a_dead_refresh_token_says_to_log_in_again(tmp_path: Path) -> None:
    api, store = make_api(tmp_path, lambda r: httpx.Response(400, json={"error_code": "refresh_token_not_found"}), [1000.0])
    store.save(Session("x", "dead", 0.0, "u", "e"))
    with pytest.raises(CliError) as info:
        api.get("/me")
    assert info.value.code == "not_logged_in" and info.value.exit_code == 3 and "login" in info.value.title


def test_no_session_means_not_logged_in_and_public_calls_send_no_credentials(tmp_path: Path) -> None:
    seen: list[str | None] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers.get("authorization"))
        return httpx.Response(200, json=[])

    api, _ = make_api(tmp_path, handler, [1.0])
    with pytest.raises(CliError) as info:
        api.get("/me")
    assert info.value.code == "not_logged_in" and seen == []
    assert api.get("/games", auth=False) == [] and seen == [None]


def test_error_bodies_map_to_stable_codes_without_echoing_the_request(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        assert "api_key" in body
        return httpx.Response(422, json={"code": "key_rejected", "title": "The key was not accepted", "status": 422},
                              headers={"retry-after": "30"})

    api, store = make_api(tmp_path, handler, [1.0])
    store.save(Session("a", "r", 99999.0, "u", "e"))
    with pytest.raises(CliError) as info:
        api.post("/runs", {"api_key": CANARY})
    e = info.value
    assert (e.code, e.exit_code, e.status, e.retry_after) == ("key_rejected", 7, 422, "30") and CANARY not in str(e) + repr(e)


def test_a_non_json_error_and_a_dead_server_are_reported_cleanly(tmp_path: Path) -> None:
    api, store = make_api(tmp_path, lambda r: httpx.Response(502, text="<html>bad gateway</html>"), [1.0])
    store.save(Session("a", "r", 99999.0, "u", "e"))
    with pytest.raises(CliError) as info:
        api.get("/me")
    assert info.value.code == "internal" and "<html>" not in info.value.title

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused {CANARY}")

    api2, store2 = make_api(tmp_path, boom, [1.0])
    store2.save(Session("a", "r", 99999.0, "u", "e"))
    with pytest.raises(CliError) as info2:
        api2.get("/me")
    assert info2.value.code == "network" and CANARY not in info2.value.title


def test_downloads_carry_no_credentials(tmp_path: Path) -> None:
    seen: list[dict[str, str]] = []
    api, store = make_api(tmp_path, lambda r: (seen.append(dict(r.headers)), httpx.Response(200, content=b"x"))[1], [1.0])
    store.save(Session("secret-token", "r", 99999.0, "u", "e"))
    assert api.download("http://files.test/x?sig=1") == b"x"
    assert "authorization" not in seen[0] and "apikey" not in seen[0]


def test_an_unexpected_exception_prints_only_its_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from memorylab_cli.commands import catalogue

    def explode(*a: Any, **k: Any) -> Any:
        raise RuntimeError(f"internal detail {CANARY}")

    monkeypatch.setattr(catalogue, "build", explode)
    r = CliRunner().invoke(cli, ["games"])
    assert r.exit_code == 1 and CANARY not in r.output and "RuntimeError" in r.output


def test_the_cli_has_no_database_or_service_key_code() -> None:
    import memorylab_cli
    root = Path(memorylab_cli.__file__).parent
    for path in root.rglob("*.py"):
        text = path.read_text().lower()
        assert "psycopg" not in text and "service_role" not in text and "secret_key" not in text and "service_key" not in text, path.name


def test_verify_accepts_a_six_digit_code_or_the_pasted_link(tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"access_token": "a", "refresh_token": "r", "expires_in": 900, "user": {"id": "u", "email": "e@x.test"}})

    api, store = make_api(tmp_path, handler, [1000.0])
    api.verify_code("e@x.test", " 123456 ")
    api.verify_code("e@x.test", "http://auth/auth/v1/verify?token=abc123&type=magiclink&redirect_to=http://x")
    assert sent == [{"type": "email", "email": "e@x.test", "token": "123456"},
                    {"type": "magiclink", "token_hash": "abc123"}]
    assert store.load() is not None


# ---------------------------------------------------------------- the directory is only re-moded when the CLI created it

@pytest.mark.skipif(os.name == "nt", reason="POSIX file-mode/umask semantics; Windows access control is ACL-based")
def test_a_directory_the_cli_creates_is_private_whatever_the_umask(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        store = SessionStore(tmp_path / "new" / "deeper" / "session.json")
        store.save(Session("a", "r", 1e12, "u", "e"))
    finally:
        os.umask(old)
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700 and stat.S_IMODE(store.path.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX file-mode semantics; Windows access control is ACL-based")
@pytest.mark.parametrize("mode", [0o755, 0o750, 0o700, 0o755 | 0o1000])
def test_an_existing_directory_keeps_its_mode(tmp_path: Path, mode: int) -> None:
    d = tmp_path / "shared"
    d.mkdir()
    os.chmod(d, mode)
    SessionStore(d / "session.json").save(Session("a", "r", 1e12, "u", "e"))
    assert stat.S_IMODE(d.stat().st_mode) == mode                                # not changed
    assert stat.S_IMODE((d / "session.json").stat().st_mode) == 0o600            # the file is private regardless


@pytest.mark.skipif(os.name == "nt", reason="POSIX world-writable detection; Windows access control is ACL-based")
@pytest.mark.parametrize("mode", [0o775, 0o777, 0o757, 0o722])
def test_a_group_or_world_writable_directory_is_refused_and_left_alone(tmp_path: Path, mode: int) -> None:
    d = tmp_path / "open"
    d.mkdir()
    os.chmod(d, mode)
    with pytest.raises(CliError) as info:
        SessionStore(d / "session.json").save(Session("a", "r", 1e12, "u", "e"))
    assert info.value.code == "config" and info.value.exit_code == 17
    assert stat.S_IMODE(d.stat().st_mode) == mode and not (d / "session.json").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX world-writable detection; Windows access control is ACL-based")
def test_the_cli_exits_17_for_an_unsafe_session_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = tmp_path / "open"
    d.mkdir()
    os.chmod(d, 0o777)
    monkeypatch.setenv("MEMORYLAB_CONFIG_DIR", str(d))
    monkeypatch.setenv("MEMORYLAB_PUBLISHABLE_KEY", "pk")
    monkeypatch.setattr(httpx.Client, "request", lambda self, *a, **k: httpx.Response(
        200, json={"access_token": "a", "refresh_token": "r", "expires_in": 900, "user": {"id": "u", "email": "e"}}))
    r = CliRunner().invoke(cli, ["login", "--email", "e@x.test", "--password-stdin"], input="pw-pw-pw-pw-1\n")
    assert r.exit_code == 17 and "writable by other users" in r.output and not (d / "session.json").exists()


# ---------------------------------------------------------------- credentials never cross a network in clear text

@pytest.mark.parametrize("url", ["http://api.example.com", "http://10.0.0.5:8000", "http://192.168.1.2", "http://[2001:db8::1]:8000",
                                 "http://localhost.evil.com", "http://127.0.0.1.evil.com", "ftp://127.0.0.1", "ws://127.0.0.1", "api.example.com"])
@pytest.mark.parametrize("which", ["MEMORYLAB_API_URL", "MEMORYLAB_AUTH_URL"])
def test_a_remote_http_url_is_refused_before_any_network_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, which: str, url: str) -> None:
    hits: list[str] = []
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: hits.append(str(req.url)) or httpx.Response(200))
    monkeypatch.setenv("MEMORYLAB_CONFIG_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("MEMORYLAB_PUBLISHABLE_KEY", "pk")
    monkeypatch.delenv("MEMORYLAB_ALLOW_INSECURE", raising=False)
    monkeypatch.setenv(which, url)
    for args in (["login", "--email", "e@x.test", "--password-stdin"], ["signup", "--email", "e@x.test", "--password-stdin"], ["games"]):
        r = CliRunner().invoke(cli, args, input="a-long-password-1\n")
        assert r.exit_code == 17, (args, r.output)
        assert "a-long-password-1" not in r.output
    assert hits == []                                                            # nothing was sent anywhere


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000", "http://127.9.9.9", "http://localhost:8000", "http://[::1]:8000",
                                 "https://api.example.com", "https://10.0.0.5"])
def test_loopback_http_and_any_https_are_accepted(url: str, tmp_path: Path) -> None:
    c = from_env({"MEMORYLAB_API_URL": url, "MEMORYLAB_AUTH_URL": url, "MEMORYLAB_CONFIG_DIR": str(tmp_path)})
    assert c.warnings == ()


def test_allow_insecure_is_explicit_and_warns(tmp_path: Path) -> None:
    c = from_env({"MEMORYLAB_API_URL": "http://dev.example.com", "MEMORYLAB_ALLOW_INSECURE": "1", "MEMORYLAB_CONFIG_DIR": str(tmp_path)})
    assert len(c.warnings) == 1 and "unencrypted" in c.warnings[0]
    for flag in ("0", "true", "yes", ""):
        with pytest.raises(CliError):
            from_env({"MEMORYLAB_API_URL": "http://dev.example.com", "MEMORYLAB_ALLOW_INSECURE": flag, "MEMORYLAB_CONFIG_DIR": str(tmp_path)})


def test_the_warning_is_printed_on_stderr_when_insecure_is_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORYLAB_API_URL", "http://dev.example.com")
    monkeypatch.setenv("MEMORYLAB_ALLOW_INSECURE", "1")
    monkeypatch.setenv("MEMORYLAB_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(httpx.Client, "request", lambda self, *a, **k: httpx.Response(200, json=[]))
    r = CliRunner().invoke(cli, ["games", "--json"])
    assert r.exit_code == 0 and "WARNING" in r.stderr and r.stdout.strip() == "[]"


def test_the_code_is_never_an_argument(tmp_path: Path) -> None:
    for args in (["login", "--email", "e@x.test", "--magic-link", "--code", "123456"],
                 ["login", "--email", "e@x.test", "--magic-link", "--code=123456"]):
        r = CliRunner().invoke(cli, args)
        assert r.exit_code == 2 and "123456" not in r.output
    cmd = cli.commands["login"]  # type: ignore[attr-defined]
    assert not any(o == "--code" for p in cmd.params for o in p.opts) and any("--code-stdin" in p.opts for p in cmd.params)


def test_dream_changes_pair_each_change_with_the_previous_file() -> None:
    from memorylab_cli.dream import dream_changes

    def ev(type_: str, step: int, **data: Any) -> dict[str, Any]:
        return {"seq": 1, "step": step, "type": type_, "data": data}

    log = [ev("mem.write", 2, path="a.md", version=1, content="one\nwrong\n"), ev("mem.write", 2, path="b.md", version=1, content="dup\n"),
           ev("dream.start", 4, session=1),
           ev("dream.write", 4, path="a.md", version=2, content="one\nmerged\n", kind="correct"), ev("dream.delete", 4, path="b.md", version=2, kind="prune"),
           ev("dream.write", 4, path="global.md", version=1, content="pin", kind="promote"),
           ev("mem.write", 5, path="a.md", version=3, content="agent"), ev("dream.start", 8, session=2),
           ev("dream.write", 8, path="a.md", version=4, content="two", kind="correct")]
    got = [(c.session, c.path, c.kind, c.before, c.after) for c in dream_changes(log)]
    assert got == [(1, "a.md", "correct", "one\nwrong\n", "one\nmerged\n"), (1, "b.md", "prune", "dup\n", None),
                   (1, "global.md", "promote", None, "pin"), (2, "a.md", "correct", "agent", "two")]
    assert len(dream_changes(log, at_step=4)) == 3 and dream_changes(log, at_step=3) == [] and dream_changes([]) == []


def test_dream_changes_at_a_step_survive_a_fork_that_starts_at_a_later_step() -> None:
    """A fork's log is not in step order: fork.start carries the parent's checkpoint step, and the child's own events
    follow from a lower step. Filtering by step must therefore skip out-of-range events, not stop at the first one."""
    from memorylab_cli.dream import dream_changes

    def ev(type_: str, step: int, **data: Any) -> dict[str, Any]:
        return {"seq": 1, "step": step, "type": type_, "data": data}

    log = [ev("fork.start", 300, parent_run_id="p", parent_step=300),
           ev("mem.write", 4, path="a.md", version=1, content="one"),
           ev("dream.start", 5, session=1),
           ev("dream.write", 5, path="a.md", version=2, content="two", kind="correct")]
    assert [(c.step, c.path) for c in dream_changes(log, at_step=6)] == [(5, "a.md")]


def test_a_file_that_cannot_be_written_names_the_path_and_leaves_nothing_behind(tmp_path: Path) -> None:
    target = tmp_path / "missing" / "run.zip"
    with pytest.raises(CliError) as raised:
        _write_atomic(target, b"PK\x03\x04")
    assert raised.value.code == "config", "a bad -o path is the user's own setting, not an internal fault"
    assert str(target) in raised.value.title
    assert not target.parent.exists(), "no directory is invented for a download"


def test_a_written_download_leaves_no_part_file(tmp_path: Path) -> None:
    target = tmp_path / "run.zip"
    _write_atomic(target, b"PK\x03\x04")
    assert target.read_bytes() == b"PK\x03\x04"
    assert [p.name for p in tmp_path.iterdir()] == ["run.zip"]


def test_a_failed_replace_does_not_leave_the_part_file(tmp_path: Path) -> None:
    target = tmp_path / "run.zip"
    target.mkdir()                                     # replacing a directory with a file fails
    with pytest.raises(CliError):
        _write_atomic(target, b"PK\x03\x04")
    assert [p.name for p in tmp_path.iterdir()] == ["run.zip"], "the temporary copy is cleaned up"


def test_preset_text_comes_from_the_file_unchanged(tmp_path: Path) -> None:
    f = tmp_path / "preset.txt"
    f.write_text("Play to win. Remember: café ✓\n", encoding="utf-8")
    assert _read_preset_text(str(f)) == "Play to win. Remember: café ✓\n"


def test_preset_text_that_is_not_utf8_names_the_file(tmp_path: Path) -> None:
    f = tmp_path / "preset.pdf"
    f.write_bytes(b"%PDF-1.7\xff\xfe not text")
    with pytest.raises(CliError) as raised:
        _read_preset_text(str(f))
    assert raised.value.code == "config" and str(f) in raised.value.title


def test_preset_text_over_the_server_limit_is_refused_before_the_request(tmp_path: Path) -> None:
    f = tmp_path / "long.txt"
    f.write_text("x" * (MAX_PRESET_TEXT_CHARS + 1), encoding="utf-8")
    with pytest.raises(CliError) as raised:
        _read_preset_text(str(f))
    assert raised.value.code == "validation_failed", "the same code the API would answer with"
    assert str(MAX_PRESET_TEXT_CHARS) in raised.value.title and str(f) in raised.value.title


def test_a_preset_text_file_that_vanished_says_so(tmp_path: Path) -> None:
    with pytest.raises(CliError) as raised:
        _read_preset_text(str(tmp_path / "gone.txt"))
    assert raised.value.code == "config" and "gone.txt" in raised.value.title


@pytest.mark.parametrize("header,expected", [("2", 2.0), ("0", 1.0), ("99", 5.0), (None, 5.0),
                                             ("Wed, 21 Oct 2026 07:28:00 GMT", 5.0), ("", 5.0)])
def test_a_retry_after_that_is_not_a_number_still_gives_a_wait(header: str | None, expected: float) -> None:
    assert _retry_delay(header) == expected, "an HTTP-date or junk value must not stop the retry"


class _Stubborn:
    """An API that answers runs_still_active a fixed number of times, then deletes."""

    def __init__(self, failures: int, retry_after: str | None) -> None:
        self.failures, self.retry_after, self.calls = failures, retry_after, 0

    def delete(self, path: str, body: dict[str, str]) -> None:
        assert path == "/me" and body == {"confirm": "DELETE"}
        self.calls += 1
        if self.calls <= self.failures:
            raise CliError("runs_still_active", "your runs are still stopping", 409, self.retry_after)


class _Notes:
    def __init__(self) -> None:
        self.notes: list[str] = []

    def note(self, text: str) -> None:
        self.notes.append(text)


def test_deleting_an_account_waits_for_stopping_runs_and_then_deletes() -> None:
    api, out, slept = _Stubborn(2, "Wed, 21 Oct 2026 07:28:00 GMT"), _Notes(), []
    app = SimpleNamespace(api=api, out=out)

    delete_account_when_runs_stop(app, sleep=slept.append, now=lambda: 0.0)
    assert api.calls == 3, "it keeps asking while the runs are stopping"
    assert slept == [5.0, 5.0], "a date-shaped Retry-After falls back to the default wait"
    assert len(out.notes) == 2


def test_deleting_an_account_gives_up_after_a_minute() -> None:
    api, out, clock = _Stubborn(99, "5"), _Notes(), [0.0]
    app = SimpleNamespace(api=api, out=out)

    with pytest.raises(CliError) as raised:
        delete_account_when_runs_stop(app, sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
    assert raised.value.code == "runs_still_active", "a run that never stops is reported, not retried forever"
    assert 10 <= api.calls <= 20


class _Paged:
    """An API whose event log is served page by page, with a cursor the test controls."""

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages, self.asked = list(pages), []

    def get(self, path: str, *, params: dict[str, Any], auth: bool = True) -> dict[str, Any]:
        self.asked.append(params.get("after_seq", params.get("before")))
        return self.pages.pop(0)

    @property
    def store(self) -> Any:
        return SimpleNamespace(load=lambda: None)


def _event(seq: int) -> dict[str, Any]:
    return {"seq": seq, "step": 1, "type": "obs", "data": {}}


def test_the_whole_event_log_is_read_page_by_page() -> None:
    api = _Paged([{"events": [_event(1), _event(2)], "next_after_seq": 2},
                  {"events": [_event(3)], "next_after_seq": 3},
                  {"events": [], "next_after_seq": 3}])
    app = SimpleNamespace(api=api, out=SimpleNamespace())

    assert [e["seq"] for e in _all_events(app, "r")] == [1, 2, 3]
    assert api.asked == [0, 2, 3], "each request continues after the last event it saw"


def test_a_missing_value_shows_as_a_dash_in_the_tables() -> None:
    """The comparison table already prints "-" for a missing value; the run tables printed None."""
    from memorylab_cli.commands.runs import _list_rows, _show_rows
    from memorylab_cli.render import cell

    listed = _list_rows([{"id": "r1", "status": "completed", "visibility": "private", "model_id": None,
                          "steps": 3, "title": None}])
    assert listed == [["r1", "completed", "private", "-", 3, "-"]]
    assert _show_rows({"id": "r1", "title": None, "config": {"mode": "demo"}, "steps": 3}) == \
        [["id", "r1"], ["title", "-"], ["config", '{"mode": "demo"}'], ["steps", 3]]
    assert (cell(None), cell(0), cell(False), cell("x")) == ("-", 0, False, "x"), "only a missing value becomes a dash"


def test_the_whole_run_list_is_read_page_by_page_and_stops_on_a_stuck_cursor() -> None:
    from memorylab_cli.commands.runs import _all_runs

    rows = lambda n: {"id": f"r{n}", "status": "completed", "visibility": "private", "steps": 1}
    api = _Paged([{"runs": [rows(1), rows(2)], "next": "c2"},
                  {"runs": [rows(3)], "next": None}])
    app = SimpleNamespace(api=api, out=SimpleNamespace())

    assert [r["id"] for r in _all_runs(app, 2)] == ["r1", "r2", "r3"]
    assert api.asked == [None, "c2"], "each page asks for the one after the last row it saw"

    stuck = _Paged([{"runs": [rows(1)], "next": "c1"}, {"runs": [rows(1)], "next": "c1"}])
    with pytest.raises(CliError) as raised:
        _all_runs(SimpleNamespace(api=stuck, out=SimpleNamespace()), 1)
    assert raised.value.code == "internal" and "did not advance" in raised.value.title
    assert len(stuck.asked) == 2, "it stops instead of asking for the same page forever"


def test_a_log_that_stops_advancing_is_reported_not_asked_for_again() -> None:
    api = _Paged([{"events": [_event(1)], "next_after_seq": 0}])
    app = SimpleNamespace(api=api, out=SimpleNamespace())

    with pytest.raises(CliError) as raised:
        _all_events(app, "r")
    assert raised.value.code == "internal" and "did not advance" in raised.value.title
    assert api.asked == [0], "it asks once and stops instead of looping forever"
