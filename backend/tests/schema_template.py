"""A schema-only database for a test, copied from one built once in this process.

Running ``SCHEMA_SQL`` per test writes several times the finished database to disk,
because each of its statements commits on its own. The script therefore runs once
per process, and each test gets a copy: an APFS clone on macOS, which writes no
data until a page changes, and an ordinary copy elsewhere. Seeds are not part of
the template: each fixture still runs its own, so a test's patches reach them.
"""

from __future__ import annotations

import atexit
import ctypes
import errno
import hashlib
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

_templates: dict[str, Path] = {}  # by script hash, so a changed SCHEMA_SQL is rebuilt
_clonefile = getattr(ctypes.CDLL(None, use_errno=True), "clonefile", None)  # macOS only


def new_database(path: Path) -> None:
    """Make ``path``, which must not exist, the database ``SCHEMA_SQL`` makes in an empty file.

    It is in the default journal mode; a caller that wants WAL sets it, as it would
    have before running the script.
    """
    from infra import schema

    _copy(_template(schema.SCHEMA_SQL), path)
    with closing(sqlite3.connect(path)) as conn:
        # The one row the script stamps with the time it ran: stamp this test's time,
        # not the template's. The same expression as ``infra.keep_schema``.
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("UPDATE file_cleanup_rollout SET rolled_out_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')")
        conn.commit()


def _template(script: str) -> Path:
    key = hashlib.sha256(script.encode()).hexdigest()
    built = _templates.get(key)
    if built is None or not built.exists():
        folder = Path(tempfile.mkdtemp(prefix="corsia-schema-template-"))
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        built = folder / "schema.db"
        with closing(sqlite3.connect(built)) as conn:
            # Neither setting is stored in the file, and a half-built template is never used.
            conn.execute("PRAGMA journal_mode=MEMORY")
            conn.execute("PRAGMA synchronous=OFF")
            conn.executescript(script)
            conn.commit()
        _templates[key] = built
    return built


def _copy(source: Path, target: Path) -> None:
    if target.exists():
        raise FileExistsError(errno.EEXIST, "the test database already exists", str(target))
    if _clonefile is not None:
        if _clonefile(os.fsencode(source), os.fsencode(target), 0) == 0:
            return
        error = ctypes.get_errno()
        if error not in (errno.ENOTSUP, errno.EXDEV):  # a volume that cannot clone
            raise OSError(error, os.strerror(error), str(target))
    shutil.copyfile(source, target)
