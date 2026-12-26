"""Shared setup for the file cleanup's tests: real files, the real registry, one temporary workspace.

``WHEN`` is late enough that anything a test makes now is due, kept or not; the
cleanup is activated far enough back that the rollout floor has passed. Every entry counts
as listed by an earlier night, so one run can remove it; ``real_listings`` undoes that.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import file_cleanup as cleanup, file_cleanup_listed as listed, file_cleanup_remove as remover
from core.file_cleanup_state import activate
from infra.database import get_db
from registry import models
from registry.holding import has_holding_prefix
from registry.keep_walk import entry_facts
from tests.project_ref_helpers import select_workspace

DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)
AGENT = "cleanup-agent"
STARTED = datetime.now(timezone.utc)
SOON = STARTED + 20 * DAY  # an unkept entry made now is due, a kept one is not
WHEN = STARTED + 200 * DAY


_first_listings = listed.first_listings


def all_listed(_db, leaving, _today) -> dict[Path, date]:
    """Stands in for ``first_listings``: an earlier night listed everything."""
    return dict.fromkeys(leaving, date(2000, 1, 1))


#: Each moment between the night's first walk and the record: (module, function, act after it).
MOMENTS = {
    "before the second walk": (cleanup, "remove_entry", False),
    "after the second walk": (remover, "walk_at", True),
    "before the move": (remover, "_holding_folder", False),
    "after the move": (remover, "_unchanged", False),
    "after the last walk": (remover, "_record", False),
    "as the lock is taken": (remover, "write_transaction", False),
}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = (tmp_path / "workspace").resolve()
    root.mkdir()
    select_workspace(monkeypatch, root)
    monkeypatch.setattr(listed, "first_listings", all_listed)
    return root


@pytest.fixture
def real_listings(workspace, monkeypatch):
    """Only what earlier nights really listed may leave."""
    monkeypatch.setattr(listed, "first_listings", _first_listings)


@pytest.fixture
def db(isolated_db, workspace):
    connection = get_db()
    # A new database carries its own creation as the rollout date, and activating never moves it earlier.
    connection.execute("DELETE FROM file_cleanup_rollout")
    connection.commit()
    activate(connection, STARTED - 30 * DAY, everything=True)
    return connection


@pytest.fixture
def agent(workspace) -> Path:
    folder = workspace / ".threads" / AGENT
    (folder / "working").mkdir(parents=True)
    return folder


def make_file(path: Path, text: str = "work") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_folder(path: Path) -> Path:
    make_file(path / "top.txt")
    make_file(path / "sub" / "result.txt")
    return path


def newest(path: Path) -> datetime:
    return datetime.fromtimestamp(entry_facts(path)[0], timezone.utc)


def register(db, path: Path, owner: str = AGENT, *, retention: str = "ephemeral") -> str:
    artifact = models.register_artifact(
        integration="local", type="document", external_id=str(path), path=str(path),
        parent_thread_id=owner, retention=retention, db=db)
    db.commit()
    return str(artifact["id"])


def state_of(db, artifact_id: str) -> str:
    return db.execute("SELECT state FROM artifact_identities WHERE id=?", (artifact_id,)).fetchone()[0]


def removals(db) -> list[str]:
    return [row[0] for row in db.execute("SELECT path FROM file_removals ORDER BY id")]


def holding_folders(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if has_holding_prefix(path.name)]


def just_before(monkeypatch, module, name: str, action, *, after: bool = False) -> list:
    """Run ``action`` once, at the first call of ``module.name``; the returned list is empty until it has run."""
    real = getattr(module, name)
    done: list[bool] = []

    def once() -> None:
        if not done:
            done.append(True)
            action()

    def wrapped(*args, **kwargs):
        if not after:
            once()
        result = real(*args, **kwargs)
        if after:
            once()
        return result

    monkeypatch.setattr(module, name, wrapped)
    return done


@pytest.fixture
def at(monkeypatch):
    """Run an action once at a named moment of the next removal."""
    def arrange(moment: str, action) -> list:
        module, name, after = MOMENTS[moment]
        return just_before(monkeypatch, module, name, action, after=after)
    return arrange
