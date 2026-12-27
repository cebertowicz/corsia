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


async def _create(model):
    from infra.fresh_threads import create_visible_fresh_thread

    await create_visible_fresh_thread(user_id="u-test", model=model, project_id="p", spawned_by="quiet",
                                      actor_thread_id="quiet", thread_kind="subagent")


async def _create_claude_code_worker(model):
    from types import SimpleNamespace

    from subagents.cc_spawn_prepare import _register_lineage

    request = SimpleNamespace(parent_thread_id="quiet", target=SimpleNamespace(catalog_id=model), project_id="p",
                              account_id=None, effort=None, confinement="none", read_dirs=())
    _register_lineage(request, user_id="u-test", child_id="worker", name="Worker")


async def _switch(model):
    from thread.model import switch_model

    await switch_model("quiet", model, user_id="u-test", actor_kind="user", actor_id="u-test", reason="test")


async def _choose_first(model):
    from infra.database import write_transaction

    with write_transaction(None, scope="no_model_yet") as db:
        db.execute("UPDATE threads SET model=NULL WHERE id='quiet'")
    await _switch(model)


async def _turn_on(model):
    from api.thread_mutations import _write_local_only
    from infra.database import write_transaction

    with write_transaction(None, scope="on_a_cloud_model") as db:
        db.execute("UPDATE threads SET local_only=0,model=? WHERE id='quiet'", (model,))
    _write_local_only("quiet", "u-test", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("write", [_create, _create_claude_code_worker, _switch, _choose_first, _turn_on])
@pytest.mark.parametrize("model", _HARNESS)
async def test_a_refused_write_has_ended_before_the_ready_models_are_read(deleg_db, monkeypatch, model, write):  # noqa: F811
    """Building the model list holds no write lock, and the refusal still names what it found."""
    import sqlite3

    import llm.model_status as model_status
    from infra import database
    from infra.local_only import LocalityRefused

    _thread(deleg_db, local_only=True)
    reads = []

    def ready_rows():
        assert not database.get_db().in_transaction
        other = sqlite3.connect(str(database.DB_PATH), timeout=0, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")  # raises "database is locked" while any write is open
        other.execute("ROLLBACK")
        other.close()
        reads.append(1)
        return [{"litellm_model": _LOCAL, "is_local": True, "status": "ready"}]

    monkeypatch.setattr(model_status, "catalog_base_rows", ready_rows)
    before = deleg_db.execute("SELECT COUNT(*) FROM threads").fetchone()[0]

    with pytest.raises(LocalityRefused) as refused:
        await write(model)

    assert (refused.value.cause, refused.value.selector) == ("thread_local_only", model)
    assert refused.value.ready_local_selectors == (_LOCAL,)
    assert reads == [1]
    assert database.get_db().execute("SELECT COUNT(*) FROM threads").fetchone()[0] == before


@pytest.mark.asyncio
@pytest.mark.parametrize(("policy", "kwargs", "cause"), [
    ({"cloud_off": True}, {}, "project_cloud_off"),
    ({"local_only": True}, {}, "thread_local_only"),
    ({"cloud_off": True, "local_only": True}, {}, "thread_local_only"),
    ({}, {"parent_thread_id": "held"}, "thread_local_only"),
])
@pytest.mark.parametrize("model", _HARNESS)
async def test_a_chat_started_in_another_project_gets_the_same_answer(  # noqa: F811
        deleg_db, model, policy, kwargs, cause):  # noqa: F811
    """What holds the starting chat to local models goes with the new one, under its own name."""
    from infra.fresh_threads import create_visible_fresh_thread
    from infra.local_only import LocalityRefused
    from tools.delegation import DelegateCreateThreadTool

    _thread(deleg_db, **policy)
    deleg_db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('q','Q','t','t')")
    deleg_db.execute("INSERT INTO threads (id,user_id,model,title,project_id,local_only,created_at,updated_at) "
                     "VALUES ('held','u-test',?,'Held','p',1,'t','t')", (_LOCAL,))
    deleg_db.commit()
    before = deleg_db.execute("SELECT COUNT(*) FROM threads").fetchone()[0]

    answer = await DelegateCreateThreadTool().execute(model=model, project_id="q", _thread_id="quiet", **kwargs)
    unknown = await DelegateCreateThreadTool().execute(model="nobody/none", project_id="q", _thread_id="quiet", **kwargs)
    with pytest.raises(LocalityRefused) as refused:  # creation itself, for a caller with no model check before it
        await create_visible_fresh_thread(user_id="u-test", model=model, project_id="q", actor_thread_id="quiet",
                                          **kwargs)

    assert answer == f"Error: local_only_requires_local_model: {_CLAUSE[cause].format(model)}. {NO_LOCAL_READY_TEXT}"
    assert unknown == "Error: model 'nobody/none' is unknown; choose a ready selector: none."
    assert refused.value.cause == cause
    assert deleg_db.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == before
