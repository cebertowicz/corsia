"""Schema v59 turns pauses an agent placed on its own plan into scheduled tasks."""

from __future__ import annotations


from contextlib import closing
import sqlite3

import pytest

from infra.schema import SCHEMA_VERSION
from plans import holds, service
from tests.v041_database import fresh_database, upgraded_v041


def _node(db, plan_id: str, title: str) -> str:
    return service.add_node(
        plan_id, kind="task", title=title, acceptance_criteria=f"{title} done", db=db,
    ).id


def _pause(db, node_id: str, actor_id: str, reason: str) -> str:
    """A pause hold as ``pause_node`` placed it before agents lost pause."""
    holds.pause_hold(
        node_id, reason, expected_revision=service._node_row(db, node_id)["revision"],
        actor_id=actor_id, provenance="tool.plans", db=db,
    )
    return db.execute(
        "SELECT id FROM plan_node_holds WHERE node_id=? AND cleared_at IS NULL",
        (node_id,),
    ).fetchone()["id"]


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 231


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_a_user_pause_is_recorded_as_the_users_and_stays_so(build):
    """One reading of a user pause: owner_kind='user'."""
    with closing(build()) as db:
        db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('owner','user','T','t','t')")
        plan = service.ensure_plan("thread", "owner", db=db)
        hold = _pause(db, _node(db, plan.id, "user"), "user:user", "Hold on")

        owners = db.execute("SELECT owner_kind, owner_id FROM plan_node_holds WHERE id=?", (hold,)).fetchone()
        assert tuple(owners) == ("user", "user:user")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE plan_node_holds SET owner_kind='thread' WHERE id=?", (hold,))


def test_an_upgrade_keeps_an_open_hold():
    with closing(upgraded_v041()) as db:
        rows = db.execute("SELECT id, node_id, kind, owner_kind, cleared_at FROM plan_node_holds").fetchall()
        assert [tuple(row) for row in rows] == [("hold-1", "node-2", "blocked", "external", None)]
