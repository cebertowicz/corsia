"""Where the person's CLI API token lives, and how it is written there.

The token has its own folder at a fixed place under the home folder. The
shell floor closes that folder to every agent route, leases included, so the
location is defined here once, depends on nothing but the home folder it is
given, and never on the environment. The agent CLIs (``scripts/corsia_api.py``)
and ``corsia token create --write-delegate-file`` import it as well.

``CORSIA_API_TOKEN_FILE`` still points the CLIs at another file. That file is
the person's own choice and lies outside the floor.

Standard library only: the CLIs load this module without the backend's
dependencies.
"""

from __future__ import annotations

import os
from pathlib import Path

from infra.fs_durability import fsync_directory

FOLDER_PARTS = (".corsia", "credentials")
FILE_NAME = "api-token"
# Where earlier versions kept the token: the home folder's ``.corsia``, and the
# checkout root, the shell wrapper's old default.
_LEGACY_NAME = ".api-token"
_CHECKOUT = Path(__file__).resolve().parents[2]


def api_token_folder(home: Path) -> Path:
    """The token folder under ``home``: a credential root of the shell floor."""
    return home.joinpath(*FOLDER_PARTS)


def api_token_file(home: Path) -> Path:
    """The token file the CLIs read when no override is set."""
    return api_token_folder(home) / FILE_NAME


def write_secret_file(path: Path, value: str) -> None:
    """Write ``value`` to ``path`` atomically and readable only by its owner.

    A missing folder is created at mode 700. The temporary file is created new
    at mode 600, never through an existing path or link, so the secret is never
    briefly readable by anyone else, and it replaces ``path`` atomically, so a
    reader sees the old credential or the new one and never a half-written file.
    The file and its folder's entries are flushed to disk before this returns,
    so a crash right after cannot leave an empty file or lose a replacement. On
    a first write the new folder's own entry in its parent is not flushed, so a
    crash then can still lose the folder.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def move_legacy_token(home: Path, override: Path | None, checkout: Path = _CHECKOUT) -> None:
    """Move a token left at an earlier location into the token folder, once.

    Afterwards no earlier copy remains. When the folder already holds a token,
    an earlier copy is deleted rather than merged. The new file is always
    written fresh by the hardened writer, never renamed or chmodded in from the
    earlier path, which a leased shell can still swap for a link. Each step
    leaves either the earlier copy or the new file in place, so an interrupted
    move finishes on the next run. A file the person named in
    ``CORSIA_API_TOKEN_FILE`` is theirs and stays where it is. Nothing here
    prints or logs the token.
    """
    target = api_token_file(home)
    for legacy in (home / ".corsia" / _LEGACY_NAME, checkout / _LEGACY_NAME):
        # lexists reads a folder this process cannot reach as empty: a shell
        # that cannot see the earlier copy cannot move it either.
        if not os.path.lexists(legacy) or (override is not None and _same_file(legacy, override)):
            continue
        if not os.path.lexists(target):
            write_secret_file(target, legacy.read_text())
        legacy.unlink()


def _same_file(first: Path, second: Path) -> bool:
    return os.path.realpath(first) == os.path.realpath(second)
