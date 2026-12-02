"""A document raised to the person in a review ask is kept once the ask commits."""

from __future__ import annotations

import sqlite3
import uuid

import pytest

from infra.schema import SCHEMA_SQL
from plans import service
from plans.boundary import PlanActor, mutate
from registry import models

AGENT = PlanActor("owner", "user", "project")


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(SCHEMA_SQL)
    connection.execute(
        "INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project','Project','t','t')"
    )
    connection.execute(
        """INSERT INTO threads (id,user_id,project_id,title,model,created_at,updated_at)
           VALUES ('owner','user','project','Owner','test/model','t','t')"""
    )
    connection.commit()
    yield connection
    connection.close()


def _raise_ask(db, tmp_path, *, unowned: bool = False) -> tuple[str, str]:
    path = tmp_path / "proposal.md"
    path.write_text("x")
    models.register_artifact(
        integration="local", type="document", external_id=str(path), path=str(path),
        parent_thread_id="owner", title="Read the proposal", db=db,
    )
    db.commit()
    artifact_id = str(db.execute(
        "SELECT id FROM artifact_identities WHERE external_id=?", (str(path),),
    ).fetchone()["id"])
    plan = service.ensure_plan("thread", "owner", db=db)
    node = service.add_node(plan.id, kind="task", title="Review", acceptance_criteria="Reviewed", db=db)
    if unowned:
        # A caller's own implicit transaction, which no write_transaction owns.
        db.execute("UPDATE threads SET title='Owner' WHERE id='owner'")
        assert db.in_transaction
    mutate(
        plan.id, "block_node",
        {"node_id": node.id, "reason_key": "review", "reason": "Review it", "owner_kind": "user",
         "ask_artifact_id": artifact_id, "expected_revision": service._node_row(db, node.id)["revision"]},
        actor=AGENT, provenance="test.keep_review_ask", mutation_id=uuid.uuid4().hex, db=db,
    )
    return node.id, str(path.resolve())


def _open_holds(db, node_id: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM plan_node_holds WHERE node_id=? AND cleared_at IS NULL", (node_id,),
    ).fetchone()[0]


def test_review_ask_keeps_its_document(db, tmp_path):
    node_id, path = _raise_ask(db, tmp_path)
    assert _open_holds(db, node_id) == 1
    row = db.execute("SELECT kept_by_kind,kept_by_id,source FROM file_keeps WHERE path=?", (path,)).fetchone()
    assert tuple(row) == ("shown", None, "review")


def test_a_failed_keep_never_fails_the_ask(db, tmp_path, monkeypatch):
    from registry import keep_store

    def broken_keep(*args, **kwargs):
        raise sqlite3.OperationalError("keep write failed")

    monkeypatch.setattr(keep_store, "keep_artifact", broken_keep)
    node_id, path = _raise_ask(db, tmp_path)
    assert _open_holds(db, node_id) == 1
    assert db.execute("SELECT COUNT(*) FROM file_keeps WHERE path=?", (path,)).fetchone()[0] == 0


def test_an_ask_inside_an_unowned_transaction_keeps_its_document(db, tmp_path):
    node_id, path = _raise_ask(db, tmp_path, unowned=True)
    db.commit()
    assert _open_holds(db, node_id) == 1
    row = db.execute("SELECT kept_by_kind,source FROM file_keeps WHERE path=?", (path,)).fetchone()
    assert tuple(row) == ("shown", "review")


def test_a_failed_keep_inside_an_unowned_transaction_never_fails_the_ask(db, tmp_path, monkeypatch):
    from registry import keep_store

    def broken_write(*args, **kwargs):
        raise sqlite3.OperationalError("keep write failed")

    monkeypatch.setattr(keep_store, "write_keep", broken_write)
    node_id, path = _raise_ask(db, tmp_path, unowned=True)
    db.commit()
    assert _open_holds(db, node_id) == 1
    assert db.execute("SELECT COUNT(*) FROM file_keeps WHERE path=?", (path,)).fetchone()[0] == 0
