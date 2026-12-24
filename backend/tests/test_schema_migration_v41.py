"""Schema v41 designates conductors for scopes that predate them (#1940)."""

from __future__ import annotations

from infra.corsia_agent import ensure_corsia_agent, get_corsia_agent, set_corsia_agent
from infra.conductor import (
    ensure_project_conductor, get_project_conductor, get_scope_coordinator,
    set_project_conductor, set_scope_coordinator,
)

from contextlib import closing
import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def test_a_later_start_preserves_a_deliberate_clear(tmp_path):
    """A designation cleared after an upgrade must survive later startups."""
    path = tmp_path / "conductor-clear.db"
    v041_database(path).close()
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        initialize_schema(db)
        assert get_corsia_agent(db=db) is not None
        assert get_project_conductor("project-1", db=db) is not None
        assert set_corsia_agent(None, db=db) is True
        assert set_project_conductor("project-1", None, db=db) is True
        db.commit()
        before = db.execute("SELECT COUNT(*) FROM threads").fetchone()[0]

    # The next startup runs no reconciler: the cleared designations stay
    # cleared and no replacement thread appears.
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        initialize_schema(db)
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
        assert get_corsia_agent(db=db) is None
        assert get_project_conductor("project-1", db=db) is None
        assert db.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == before
