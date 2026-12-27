"""The set-model route answers a model choice the way ``delegate_set_model`` does."""
from __future__ import annotations

import pytest

from delegation_fixtures import _TOKEN, client, deleg_db  # noqa: F401

_CLOUD = "anthropic/claude-3-5-sonnet"
_LOCAL = "omlx@local/qwen"


def _quiet_thread(db, *, cloud_off: bool) -> None:
    """A thread on a local model with no history, in a project that may have cloud models off."""
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    db.execute(
        "INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('p',?)",
        (int(cloud_off),),
    )
    db.execute(
        "INSERT INTO threads (id,user_id,model,title,project_id,created_at,updated_at) "
        "VALUES ('quiet','u-test',?,'Quiet','p','t','t')",
        (_LOCAL,),
    )
    db.commit()


def _thread_models(db) -> tuple:
    row = db.execute("SELECT model, pending_model, switch_operation_id FROM threads WHERE id='quiet'").fetchone()
    return row["model"], row["pending_model"], row["switch_operation_id"]


@pytest.fixture
def quiet_effects(monkeypatch):
    monkeypatch.setattr("subagents.cc_runtime.is_live", lambda _thread_id: False)
    monkeypatch.setattr("infra.state.broadcast_to_thread", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("thread.model_runtime.emit_product_event", lambda *_args, **_kwargs: None)


def test_a_model_the_threads_project_cannot_run_is_refused_and_nothing_changes(
    client, deleg_db, quiet_effects,  # noqa: F811
) -> None:
    _quiet_thread(deleg_db, cloud_off=True)

    response = client.post(
        "/api/delegation/threads/quiet/set-model",
        params={"token": _TOKEN},
        json={"model": _CLOUD, "from_thread_id": "sender-self"},
    )

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert _CLOUD in detail
    assert "choose a ready selector" in detail
    assert _thread_models(deleg_db) == (_LOCAL, None, None)


def test_the_same_model_is_accepted_where_the_project_allows_it(
    client, deleg_db, quiet_effects,  # noqa: F811
) -> None:
    _quiet_thread(deleg_db, cloud_off=False)

    response = client.post(
        "/api/delegation/threads/quiet/set-model",
        params={"token": _TOKEN},
        json={"model": _CLOUD, "from_thread_id": "sender-self"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["new_model"] == _CLOUD
    assert _thread_models(deleg_db) == (_CLOUD, None, None)
