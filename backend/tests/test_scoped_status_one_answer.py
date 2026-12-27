"""Every reader of a scoped model row gives one answer about whether a turn on it would run."""
from __future__ import annotations

import json

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from prompts.cloud_off import NO_LOCAL_READY_TEXT

_LOCAL = "omlx@local/qwen"
_HARNESS = ("claude-code/sonnet", "codex/gpt-5-codex")
_CLAUSE = {"project_cloud_off": "this project uses local models only, so {} can't run here",
           "thread_local_only": "{} can't run here: this chat is set to local models only"}


def _thread(db, *, cloud_off: bool = False, local_only: bool = False, project: str | None = "p") -> None:
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('p',?)",
               (int(cloud_off),))
    db.execute("INSERT INTO threads (id,user_id,model,title,project_id,local_only,created_at,updated_at) "
               "VALUES ('quiet','u-test',?,'Quiet',?,?,'t','t')", (_LOCAL, project, int(local_only)))
    db.commit()


def _scoped(model: str) -> dict:
    from llm.model_status import scoped_status_rows

    return next(row for row in scoped_status_rows(thread_id="quiet") if row["id"] == model)


def _switches(db) -> tuple:
    return tuple(db.execute("SELECT model,pending_model,switch_operation_id FROM threads WHERE id='quiet'").fetchone())


@pytest.mark.parametrize(("policy", "cause"), [
    ({"cloud_off": True}, "project_cloud_off"),
    ({"local_only": True}, "thread_local_only"),
])
@pytest.mark.parametrize("model", _HARNESS)
def test_a_model_the_policy_refuses_is_ready_to_no_reader(deleg_db, model, policy, cause):  # noqa: F811
    from automation.worker_inputs import StartRefused
    from automation.worker_start_wait import check_runs
    from llm.account_catalog import effective_status, turn_entry
    from llm.delegation_model import eligible_delegation_model

    _thread(deleg_db, **policy)
    row = _scoped(model)

    assert turn_entry(row)["status"] == "ready"  # the account itself is fine; the policy refuses the model
    assert effective_status(row) == ("unavailable", cause)
    assert eligible_delegation_model(model, thread_id="quiet") == (
        None, f"local_only_requires_local_model: {_CLAUSE[cause].format(model)}. {NO_LOCAL_READY_TEXT}")
    with pytest.raises(StartRefused):
        check_runs(row, model, "p", deleg_db)


@pytest.mark.parametrize(("policy", "cause"), [
    ({"cloud_off": True}, "project_cloud_off"),
    ({"local_only": True}, "thread_local_only"),
])
@pytest.mark.parametrize("model", (*_HARNESS, "anthropic/claude-3-5-sonnet"))
def test_the_refusal_names_only_local_models_that_are_ready(deleg_db, monkeypatch, model, policy, cause):  # noqa: F811
    """An API cloud model gets the same words, and no cloud model is offered beside the local one."""
    import llm.model_status as model_status
    from llm.delegation_model import eligible_delegation_model

    _thread(deleg_db, **policy)
    base = model_status.catalog_base_rows

    def local_is_ready(**kept):
        return [{**row, "status": "ready", "status_reason": None, "is_local": True} if row["id"] == _LOCAL else row
                for row in base(**kept)]

    monkeypatch.setattr(model_status, "catalog_base_rows", local_is_ready)

    assert eligible_delegation_model(model, thread_id="quiet") == (
        None, f"local_only_requires_local_model: {_CLAUSE[cause].format(model)}. Use a ready local model: {_LOCAL}.")


@pytest.mark.parametrize("model", _HARNESS)
def test_the_same_model_stays_eligible_where_no_policy_refuses_it(deleg_db, model):  # noqa: F811
    from llm.account_catalog import effective_status
    from llm.delegation_model import eligible_delegation_model

    _thread(deleg_db)

    assert effective_status(_scoped(model)) == ("ready", None)
    assert eligible_delegation_model(model, thread_id="quiet") == (model, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("policy", "cause"), [
    ({"cloud_off": True}, "project_cloud_off"),
    ({"local_only": True}, "thread_local_only"),
    ({"local_only": True, "project": None}, "thread_local_only"),
])
@pytest.mark.parametrize("model", _HARNESS)
async def test_the_agent_tools_agree_where_a_policy_refuses_the_model(deleg_db, monkeypatch, model, policy, cause):  # noqa: F811
    from unittest.mock import AsyncMock

    from tools.delegate_task import DelegateTaskTool
    from tools.delegation import DelegateCreateThreadTool
    from tools.delegation_model import DelegateSetModelTool
    from tools.model_catalog import ModelCatalogTool

    launch = AsyncMock(side_effect=OSError("no vendor process starts in this test"))
    monkeypatch.setattr("asyncio.create_subprocess_exec", launch)
    _thread(deleg_db, **policy)
    threads = deleg_db.execute("SELECT COUNT(*) FROM threads").fetchone()[0]

    listed = {line["selector"]: line for line in
              json.loads(await ModelCatalogTool().execute(_thread_id="quiet"))["models"]}
    switched = await DelegateSetModelTool().execute("quiet", model, _thread_id="sender-self")
    created = await DelegateCreateThreadTool().execute(model=model, _thread_id="quiet")
    started = await DelegateTaskTool().execute(task="x", model=model, plan_node_id="none", _thread_id="quiet")

    assert (listed[model]["status"], listed[model]["status_reason"]) == ("unavailable", cause)
    for answer in (switched, created, started):
        assert answer == (f"Error: local_only_requires_local_model: {_CLAUSE[cause].format(model)}. "
                          f"{NO_LOCAL_READY_TEXT}")
    assert _switches(deleg_db) == (_LOCAL, None, None)
    assert deleg_db.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == threads
    launch.assert_not_called()


def test_a_refusal_inside_a_write_keeps_that_write_open(deleg_db):  # noqa: F811
    """The refusal reads which local models are ready; that read must not end the caller's transaction."""
    from infra.database import write_transaction
    from infra.local_only import LocalityRefused, require_local_only_model

    _thread(deleg_db, local_only=True)
    with write_transaction(None, scope="outer") as db:
        db.execute("UPDATE threads SET title='Renamed' WHERE id='quiet'")
        with pytest.raises(LocalityRefused):
            require_local_only_model(_HARNESS[0], thread_local_only=True, db=db, thread_id="quiet")
        assert db.in_transaction
    assert deleg_db.execute("SELECT title FROM threads WHERE id='quiet'").fetchone()[0] == "Renamed"


@pytest.mark.asyncio
@pytest.mark.parametrize("model", _HARNESS)
async def test_creating_a_worker_answers_with_the_local_only_refusal(deleg_db, model):  # noqa: F811
    from infra.fresh_threads import create_visible_fresh_thread
    from infra.local_only import LocalityRefused

    _thread(deleg_db, local_only=True)
    with pytest.raises(LocalityRefused) as refused:
        await create_visible_fresh_thread(user_id="u-test", model=model, project_id="p", spawned_by="quiet",
                                          actor_thread_id="quiet", thread_kind="subagent")
    assert (refused.value.cause, refused.value.selector) == ("thread_local_only", model)


@pytest.mark.asyncio
@pytest.mark.parametrize("model", _HARNESS)
async def test_a_cloud_off_project_goes_with_a_chat_started_in_another_project(deleg_db, model):  # noqa: F811
    from tools.delegation import DelegateCreateThreadTool

    _thread(deleg_db, cloud_off=True)
    deleg_db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('q','Q','t','t')")
    deleg_db.commit()
    before = deleg_db.execute("SELECT COUNT(*) FROM threads").fetchone()[0]

    answer = await DelegateCreateThreadTool().execute(model=model, project_id="q", _thread_id="quiet")

    assert answer.startswith("Error") and "local models only" in answer, answer
    assert deleg_db.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == before
