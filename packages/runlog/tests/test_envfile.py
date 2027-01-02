import pytest

from runlog.envfile import secret_env


def test_a_plain_value_a_file_and_a_default(tmp_path) -> None:  # type: ignore[no-untyped-def]
    f = tmp_path / "s"
    f.write_text("from-file\n")
    assert secret_env("X", {"X": "plain"}) == "plain"
    assert secret_env("X", {"X_FILE": str(f)}) == "from-file"          # the trailing newline of the file is not part of the secret
    assert secret_env("X", {}, default="d") == "d"
    assert secret_env("X", {"X": ""}, default="d") == ""               # a present empty value is not "missing"


def test_missing_and_ambiguous_fail(tmp_path) -> None:  # type: ignore[no-untyped-def]
    f = tmp_path / "s"
    f.write_text("v")
    with pytest.raises(KeyError):
        secret_env("X", {})
    with pytest.raises(ValueError):
        secret_env("X", {"X": "a", "X_FILE": str(f)})
    with pytest.raises(FileNotFoundError):
        secret_env("X", {"X_FILE": str(tmp_path / "nope")})


def test_an_empty_secret_file_is_a_mount_that_did_not_happen_not_a_secret(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A file that exists and holds nothing would otherwise start the service with no key and no complaint."""
    f = tmp_path / "s"
    f.write_text("\n")
    with pytest.raises(ValueError, match="is empty"):
        secret_env("X", {"X_FILE": str(f)})


def test_a_secret_file_holding_only_whitespace_is_refused_too(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """`rstrip` removes the newline, so a file of spaces is not empty and passed the check while being just as unusable."""
    f = tmp_path / "s"
    f.write_text("   \n")
    with pytest.raises(ValueError, match="is empty"):
        secret_env("X", {"X_FILE": str(f)})


def test_a_secret_file_that_starts_with_a_byte_order_mark_is_refused(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """An editor that saves UTF-8 with a BOM puts an invisible character in front of the key, so every request then
    fails authentication with a key that looks right in the file and on screen."""
    f = tmp_path / "s"
    f.write_text("\ufeffs3cret", encoding="utf-8")
    with pytest.raises(ValueError, match="byte-order mark"):
        secret_env("X", {"X_FILE": str(f)})


def test_a_secret_path_that_is_a_directory_is_refused_with_a_sentence(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A mount that put a directory where a secret file belongs raised IsADirectoryError from deep inside `open`, which
    names a syscall and not the mount."""
    directory = tmp_path / "secrets"
    directory.mkdir()
    with pytest.raises(ValueError, match="is a directory"):
        secret_env("X", {"X_FILE": str(directory)})


def test_a_secret_file_that_cannot_be_read_says_which_file(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A file owned by another user, or one the process is not allowed to read, raised PermissionError naming the path
    and nothing else. The operator needs to know it is the secret they have to fix, not an unrelated permission."""
    f = tmp_path / "s"
    f.write_text("v")
    f.chmod(0o000)
    try:
        with pytest.raises(ValueError, match="cannot be read"):
            secret_env("X", {"X_FILE": str(f)})
    finally:
        f.chmod(0o600)


def test_a_secret_file_that_is_not_utf8_is_refused_with_its_path(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A file written on Windows is often UTF-16, and reading it as UTF-8 raised UnicodeDecodeError, which names a codec
    rather than the mount the operator has to fix."""
    path = tmp_path / "token"
    path.write_text("s3cr3t", encoding="utf-16")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        secret_env("TOKEN", {"TOKEN_FILE": str(path)})
