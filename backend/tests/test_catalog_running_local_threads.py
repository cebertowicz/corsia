"""The catalog's ``active_local_threads`` follows running Turns, whatever started them.

Agents read it before sending work to a local model, so an idle chat must not count and a
helper's running reply must. The tests read it as an agent does, through ``model_catalog``.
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
    from tools.model_catalog import ModelCatalogTool

    return json.loads(asyncio.run(ModelCatalogTool().execute()))["active_local_threads"]


def test_a_helpers_running_local_reply_counts_until_it_ends(db):
    _turn(db, "opened-and-idle", "omlx@seat/m1", "completed")
    _turn(db, "helper", "omlx@seat/m1", "running")
    assert _count() == 1

    db.execute("UPDATE active_turns SET status='completed',ended_at='t' WHERE thread_id='helper'")
    db.commit()
    assert _count() == 0


def test_a_local_model_chosen_by_its_catalog_id_counts(db):
    db.execute(
        "INSERT INTO models (id,harness,provider,provider_model_id,litellm_model,display_name,"
        "created_at,updated_at) VALUES ('local-m1','native','omlx','m1','omlx@seat/m1','M1','t','t')"
    )
    _turn(db, "chat", "local-m1", "running")
    assert _count() == 1


@pytest.mark.parametrize("model", ["claude-code/opus", "external@server/m1"])
def test_a_running_reply_on_another_kind_of_model_does_not_count(db, model):
    _turn(db, "chat", model, "running")
    assert _count() == 0


def test_a_local_reply_waiting_to_try_again_does_not_count(db):
    _turn(db, "chat", "omlx@seat/m1", "waiting_retry")
    assert _count() == 0
