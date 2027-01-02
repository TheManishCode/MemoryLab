"""A secret from the environment, or from a file (a Docker/Compose secret mounted under /run/secrets).

`NAME` holds the value, or `NAME_FILE` holds the path of a file that does. Files are preferred in deployment: an environment variable is
shown by `docker inspect` and readable from /proc/<pid>/environ by anyone with Docker access on the host; a secret file is neither.
Setting both is an error (one of them would silently win), and so is a file that exists and holds nothing: that is a
mount that did not happen, not a secret with no characters. A file that starts with a byte-order mark is refused too,
because that character is invisible and becomes part of the key."""

import os
from collections.abc import Mapping


def secret_env(name: str, env: Mapping[str, str] | None = None, default: str | None = None) -> str:
    e = os.environ if env is None else env
    path = e.get(name + "_FILE")
    if path:
        if name in e:
            raise ValueError(f"set {name} or {name}_FILE, not both")
        if os.path.isdir(path):
            # A mount that put a directory where the secret file belongs reached `open` and raised IsADirectoryError,
            # which names a syscall rather than the mount the operator has to fix.
            raise ValueError(f"{name}_FILE ({path}) is a directory, not a file")
        try:
            with open(path, encoding="utf-8") as f:
                value = f.read().rstrip("\r\n")
        except PermissionError as error:
            # The raw error names the syscall. What the operator has to fix is the mount, so say that.
            raise ValueError(f"{name}_FILE ({path}) cannot be read: {error.strerror or 'permission denied'}") from error
        except UnicodeDecodeError as error:
            # A file written on Windows is often UTF-16, and the decode error names a codec rather than the mount.
            raise ValueError(
                f"{name}_FILE ({path}) is not valid UTF-8 (byte {error.start}: {error.reason})"
            ) from error
        if value.startswith("\ufeff"):
            # An editor that saves UTF-8 with a BOM leaves a character the terminal does not show in front of the key,
            # so every request fails authentication with a secret that looks right in the file and on screen.
            raise ValueError(f"{name}_FILE ({path}) starts with a byte-order mark, which is not part of the secret")
        if not value.strip():
            # A mounted secret file that holds nothing but whitespace is a mount that did not happen: returning it
            # starts the service with a key that cannot work and no complaint, which is the failure this module exists to
            # prevent.
            raise ValueError(f"{name}_FILE ({path}) is empty")
        return value
    if name in e:
        return e[name]
    if default is not None:
        return default
    raise KeyError(name)
