"""The set-model route and ``delegate_set_model`` give one answer to a model choice."""
from __future__ import annotations

import asyncio

import pytest

from delegation_fixtures import _TOKEN, client, deleg_db  # noqa: F401
from prompts.cloud_off import local_only_text

_CLOUD = "anthropic/claude-3-5-sonnet"
_LOCAL = "omlx@local/qwen"
_MODELS = (_CLOUD, "claude-code/sonnet", "codex/gpt-5-codex")


def _quiet_thread(db, *, cloud_off: bool) -> None:
    """A thread on a local model with no history, in a project that may have cloud models off."""
    from infra.config import WORKSPACE_SELECTION

    db.execute("INSERT INTO projects (id,name,path,created_at,updated_at) VALUES ('p','P',?,'t','t')",
               (f"workspace://{WORKSPACE_SELECTION.workspace_id}/projects/p",))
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
def project_folder(monkeypatch, tmp_path):
    """The project's folder: without it a Claude Code or Codex switch fails later, whatever the check says."""
    from infra import config
    from infra.workspace_paths import WorkspaceSelection

    root = (tmp_path / "workspace").resolve()
    context = root / "projects" / "p" / "context"
    context.mkdir(parents=True)
    for name in ("PROJECT.md", "COORDINATION-MODEL.md"):
        (context / name).write_text("Test project.\n")
    monkeypatch.setattr(config, "WORKSPACE", root)
    monkeypatch.setattr(config, "WORKSPACE_SELECTION",
                        WorkspaceSelection(workspace_id="test", root=root, name="Test"))


@pytest.fixture
def quiet_effects(monkeypatch):
    monkeypatch.setattr("subagents.cc_runtime.is_live", lambda _thread_id: False)
    monkeypatch.setattr("infra.state.broadcast_to_thread", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("thread.model_runtime.emit_product_event", lambda *_args, **_kwargs: None)


def _by_route(client, model: str) -> str | None:  # noqa: F811
    """The refusal the route gives, or None when it made the switch."""
    response = client.post(
        "/api/delegation/threads/quiet/set-model",
        params={"token": _TOKEN},
        json={"model": model, "from_thread_id": "sender-self"},
    )
    if response.status_code == 200:
        return None
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "local_only_requires_local_model"
    return response.json()["message"]


def _by_tool(_client, model: str) -> str | None:
    """The refusal the tool gives, or None when it made the switch."""
    from tools.delegation_model import DelegateSetModelTool

    answer = asyncio.run(DelegateSetModelTool().execute("quiet", model, _thread_id="sender-self"))
    return answer.removeprefix("Error: ") if answer.startswith("Error: ") else None


@pytest.mark.parametrize("ask", [_by_route, _by_tool])
@pytest.mark.parametrize("model", _MODELS)
def test_a_model_the_threads_project_cannot_run_is_refused_and_nothing_changes(
    client, deleg_db, project_folder, quiet_effects, model, ask,  # noqa: F811
) -> None:
    _quiet_thread(deleg_db, cloud_off=True)

    # No local model is ready here, so the refusal offers none, and never a cloud model instead.
    assert ask(client, model) == local_only_text(model, [], cause="project_cloud_off")
    assert _thread_models(deleg_db) == (_LOCAL, None, None)


@pytest.mark.parametrize("ask", [_by_route, _by_tool])
@pytest.mark.parametrize("model", _MODELS)
def test_the_same_model_is_accepted_where_the_project_allows_it(
    client, deleg_db, project_folder, quiet_effects, model, ask,  # noqa: F811
) -> None:
    _quiet_thread(deleg_db, cloud_off=False)

    assert ask(client, model) is None
    assert _thread_models(deleg_db) == (model, None, None)


@pytest.mark.parametrize("ask", [_by_route, _by_tool])
@pytest.mark.parametrize("model", _MODELS)
def test_a_held_chat_hears_the_hold_before_that_the_model_is_switched_off(
    client, deleg_db, project_folder, quiet_effects, model, ask,  # noqa: F811
) -> None:
    _quiet_thread(deleg_db, cloud_off=True)
    deleg_db.execute("UPDATE models SET enabled=0 WHERE id=?", (model,))
    deleg_db.commit()

    # "Hidden" would send the agent on to another cloud model, which the hold refuses too.
    assert ask(client, model) == local_only_text(model, [], cause="project_cloud_off")
    assert _thread_models(deleg_db) == (_LOCAL, None, None)


def test_a_held_chat_is_still_told_when_the_tool_is_given_a_name_no_model_has(
    client, deleg_db, project_folder, quiet_effects,  # noqa: F811
) -> None:
    _quiet_thread(deleg_db, cloud_off=True)

    answer = _by_tool(client, "anthropic/never-listed")

    assert answer is not None and answer.startswith("model 'anthropic/never-listed' is unknown")
    assert _thread_models(deleg_db) == (_LOCAL, None, None)


def test_a_chat_deleted_after_the_caller_found_it_is_refused_by_route_and_by_tool(
    client, deleg_db, quiet_effects, monkeypatch,  # noqa: F811
) -> None:
    from tools.delegation_model import DelegateSetModelTool

    # Each caller's own lookup found the chat; it is gone by the time the check reads it.
    monkeypatch.setattr("api.delegation_model._authorize_switch", lambda *_args: {"actor_title": "", "project_id": None})
    monkeypatch.setattr("tools.delegation._delegation_target_exists", lambda *_args: True)

    response = client.post(
        "/api/delegation/threads/gone/set-model",
        params={"token": _TOKEN},
        json={"model": _CLOUD, "from_thread_id": "sender-self"},
    )
    answer = asyncio.run(DelegateSetModelTool().execute("gone", _CLOUD, _thread_id="sender-self"))

    assert response.status_code == 422, response.text
    assert "account_thread_missing" in response.json()["detail"]
    assert answer.startswith("Error: ") and "account_thread_missing" in answer
