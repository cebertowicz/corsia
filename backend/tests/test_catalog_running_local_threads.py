"""The catalog's ``active_local_threads`` follows running Turns, whatever started them.

Agents read it before sending work to a local model, so an idle chat must not count and a
helper's running reply must. The tests read it both ways an agent can: the ``model_catalog``
tool, and ``GET /api/models`` without a scope.
"""

from __future__ import annotations

import asyncio
import json

import pytest


@pytest.fixture
def db(isolated_db, monkeypatch):
    import llm.model_status as model_status
    from infra.database import get_db

    monkeypatch.setattr(model_status, "get_model_status_rows", lambda: [])
    connection = get_db()
    connection.execute(
        "INSERT INTO models (id,harness,provider,provider_model_id,litellm_model,display_name,"
        "created_at,updated_at) VALUES ('local-m1','native','omlx','m1','omlx@seat/m1','M1','t','t')"
    )
    connection.commit()
    yield connection
    connection.close()


def _turn(db, thread_id: str, model: str, status: str) -> None:
    db.execute("INSERT OR IGNORE INTO users (id,password_hash,created_at,password_changed_at) VALUES ('u','x','t','t')")
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,'u',?,'t','t')",
        (thread_id, model),
    )
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch,retry_at) "
        "VALUES (?,?,0,?,?,'t','test',?)",
        (f"turn-{thread_id}", thread_id, model, status, "t" if status == "waiting_retry" else None),
    )
    db.commit()


def _count() -> int:
    from api.models import list_models
    from tools.model_catalog import ModelCatalogTool

    async def read() -> tuple[int, int]:
        tool = json.loads(await ModelCatalogTool().execute())
        return tool["active_local_threads"], (await list_models())["active_local_threads"]

    tool, route = asyncio.run(read())
    assert tool == route
    return tool


def test_a_helpers_running_local_reply_counts_until_it_ends(db):
    _turn(db, "opened-and-idle", "omlx@seat/m1", "completed")
    _turn(db, "helper", "omlx@seat/m1", "running")
    assert _count() == 1

    db.execute("UPDATE active_turns SET status='completed',ended_at='t' WHERE thread_id='helper'")
    db.commit()
    assert _count() == 0


@pytest.mark.parametrize("model", ["omlx@seat/m1", "local-m1"])
def test_a_running_reply_counts_while_the_catalog_lists_its_model(db, model):
    """A chat names its model by selector or by row id; both follow the same rule."""
    _turn(db, "chat", model, "running")
    assert _count() == 1

    db.execute("DELETE FROM models WHERE id='local-m1'")  # its server stopped listing it
    db.commit()
    assert _count() == 0


def test_a_scoped_catalog_read_leaves_the_count_out(db):
    """The app reads the catalog scoped and unscoped together; one of them counts."""
    from llm.model_catalog_projection import model_catalog_projection

    _turn(db, "chat", "omlx@seat/m1", "running")
    assert "active_local_threads" not in model_catalog_projection(thread_id="chat")


@pytest.mark.parametrize("model", ["claude-code/opus", "external@server/m1"])
def test_a_running_reply_on_another_kind_of_model_does_not_count(db, model):
    _turn(db, "chat", model, "running")
    assert _count() == 0


def test_a_local_reply_waiting_to_try_again_does_not_count(db):
    _turn(db, "chat", "omlx@seat/m1", "waiting_retry")
    assert _count() == 0
