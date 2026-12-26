"""Schema v51 separates roster concurrency from generic thread writes."""

from __future__ import annotations

from infra.corsia_agent import ensure_corsia_agent, get_corsia_agent, set_corsia_agent
from infra.conductor import (
    ensure_project_conductor, get_project_conductor, get_scope_coordinator,
    set_project_conductor, set_scope_coordinator,
)


from contextlib import closing
import json
import sqlite3

import pytest

from infra.conductor import set_scope_coordinator
from infra.database import get_db
from infra.fresh_threads import create_fresh_thread
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from tests.plan_writer_authorizer import raw_plan_seed
from tests.v041_database import upgraded_v041
from tools.agent_roster_update import AgentRosterEntryTool, AgentRosterUpdateTool


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 235


def test_fresh_threads_start_with_a_roster_revision():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA_SQL)
        db.execute(
            "INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('thread','user','t','t')"
        )
        assert db.execute(
            "SELECT agent_roster_updated_at FROM threads WHERE id='thread'"
        ).fetchone()[0]


@pytest.fixture
def upgraded_install(isolated_db):
    """This install's own database, replaced by an upgraded v0.4.1 one."""
    db = get_db()
    with raw_plan_seed(db):
        upgraded_v041().backup(db._conn)


@pytest.mark.asyncio
async def test_an_upgraded_database_gives_new_threads_a_usable_roster_revision(upgraded_install):
    db = get_db()
    try:
        conductor = create_fresh_thread(user_id="person", thread_id="conductor", db=db)["id"]
        target = create_fresh_thread(user_id="person", thread_id="target", db=db)["id"]
        assert set_corsia_agent(conductor, db=db)
        db.commit()
    finally:
        db.close()

    entry = json.loads(await AgentRosterEntryTool().execute(target, _thread_id=conductor))
    assert entry["updated_at"]
    promoted = json.loads(await AgentRosterUpdateTool().execute(
        target, entry["updated_at"], responsibility="Owns migration coverage.",
        _thread_id=conductor,
    ))
    assert promoted == {"ok": True, "changed": True, "thread_id": target}
