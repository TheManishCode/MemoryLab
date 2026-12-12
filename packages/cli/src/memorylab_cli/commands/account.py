"""login, logout, signup, me, delete-account."""

import os
import sys
import time
from collections.abc import Callable

import click

from ..app import App, build, json_option
from ..errors import CliError

RETRY_AFTER_MIN_S = 1.0
RETRY_AFTER_MAX_S = 5.0
DELETE_DEADLINE_S = 60.0


def _retry_delay(header: str | None) -> float:
    """How long to wait before asking again. Retry-After is usually seconds, but the header also allows an HTTP date,
    and a value we cannot read must not turn a retry into a crash."""
    try:
        wait = float(header) if header else RETRY_AFTER_MAX_S
    except ValueError:
        wait = RETRY_AFTER_MAX_S
    return min(RETRY_AFTER_MAX_S, max(RETRY_AFTER_MIN_S, wait))


def delete_account_when_runs_stop(app: App, *, sleep: Callable[[float], None] = time.sleep,
                                  now: Callable[[], float] = time.monotonic) -> None:
    """Delete the account, waiting while the API says runs are still stopping. Gives up at the deadline."""
    deadline = now() + DELETE_DEADLINE_S
    while True:
        try:
            app.api.delete("/me", {"confirm": "DELETE"})
            return
        except CliError as exc:
            if exc.code != "runs_still_active" or now() > deadline:
                raise
            app.out.note("your runs are still stopping; retrying…")
            sleep(_retry_delay(exc.retry_after))


def _password(prompt: str, from_stdin: bool, confirm: bool = False) -> str:
    if from_stdin:
        line = sys.stdin.readline().rstrip("\n")
        if not line:
            raise click.UsageError("no password on stdin")
        return line
    env = os.environ.pop("MEMORYLAB_PASSWORD", "")
    if env:
        return env
    return str(click.prompt(prompt, hide_input=True, confirmation_prompt=confirm, err=True))


@click.command()
@click.option("--email", prompt=True, help="Your account email.")
@click.option("--password-stdin", is_flag=True, help="Read the password from one line on stdin.")
@click.option("--magic-link", is_flag=True, help="Email a one-time code instead of using a password.")
@click.option("--code-stdin", is_flag=True, help="Read the code or sign-in link from one line on stdin (it is a credential: never an argument).")
@json_option
def login(email: str, password_stdin: bool, magic_link: bool, code_stdin: bool, as_json: bool) -> None:
    """Sign in and store the session (mode 0600)."""
    app = build(as_json)
    if magic_link:
        if code_stdin:                                    # you already have the mail: send nothing
            code = sys.stdin.readline().strip()
            if not code:
                raise click.UsageError("no code on stdin")
        else:
            app.out.note(app.api.send_magic_link(email))
            code = click.prompt("code or sign-in link from the email", hide_input=True, err=True).strip()
        session = app.api.verify_code(email, code)
    else:
        session = app.api.sign_in(email, _password("password", password_stdin))
    app.out.data({"user_id": session.user_id, "email": session.email},
                 lambda: app.out.line(f"logged in as {session.email}"))


@click.command()
@click.option("--everywhere", is_flag=True, help="Sign out of every device (revokes all refresh tokens).")
@json_option
def logout(everywhere: bool, as_json: bool) -> None:
    """Sign out and delete the stored session."""
    app = build(as_json)
    app.api.sign_out(everywhere)
    app.out.data({"logged_out": True, "everywhere": everywhere}, lambda: app.out.line("logged out"))


@click.command()
@click.option("--email", prompt=True)
@json_option
def recover(email: str, as_json: bool) -> None:
    """Email a password-recovery link (the answer is the same whether or not the address has an account)."""
    app = build(as_json)
    message = app.api.send_recovery(email)
    app.out.data({"message": message}, lambda: app.out.line(message))


@click.command()
@click.option("--email", prompt=True)
@click.option("--password-stdin", is_flag=True)
@json_option
def signup(email: str, password_stdin: bool, as_json: bool) -> None:
    """Create an account (through the API, which answers the same whether or not the address exists)."""
    app = build(as_json)
    password = _password("password (12+ characters)", password_stdin, confirm=not password_stdin)
    body = app.api.post("/auth/signup", {"email": email, "password": password}, auth=False)
    app.out.data(body, lambda: app.out.line(str(body.get("message", "ok"))))


@click.command()
@json_option
def me(as_json: bool) -> None:
    """Your profile and limits."""
    app = build(as_json)
    data = app.api.get("/me")
    app.out.data(data, lambda: app.out.table("", ["field", "value"], [
        ["id", data["id"]], ["handle", data.get("handle")], ["role", data["role"]], ["active runs", data["active_runs"]],
        ["runs/hour", data["limits"]["runs_per_hour"]], ["reads/min", data["limits"]["reads_per_minute"]]]))


@click.command("delete-account")
@click.option("--confirm", default=None, help="Type DELETE to skip the prompt.")
@json_option
def delete_account(confirm: str | None, as_json: bool) -> None:
    """Erase your account: private runs are deleted, verified public benchmark runs are anonymised."""
    app = build(as_json)
    if confirm is None:
        confirm = click.prompt("This cannot be undone. Type DELETE to confirm", err=True)
    if confirm != "DELETE":
        raise CliError("validation_failed", "not confirmed: nothing was deleted")
    delete_account_when_runs_stop(app)
    app.api.store.clear()
    app.out.data({"deleted": True}, lambda: app.out.line("account deleted"))
