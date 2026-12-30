"""R14: fenced plan text never reaches the receiving thread."""

import ast
import inspect
import json
import uuid

import pytest

from infra.project_fence import WITHHELD_LOCAL_ONLY
from plans import holds, service, status
from plans.withheld_projection import for_thread, project
from tests.test_plan_read_other_thread import _reader_tool, _threads, db  # noqa: F401


def _cloud_reader(db):
    db.execute(
        "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id',?,'t')",
        (json.dumps({"thread_id": "reader"}),),
    )
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('project-b',1)")
    db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["status", "full", "node"])
async def test_foreign_plan_read_withholds_text(db, monkeypatch, mode):
    _threads(db, owner_project="project-b")
    _cloud_reader(db)
    plan = service.ensure_plan("thread", "owner", db=db)
    node = service.add_node(plan.id, kind="task", title="Private title", description="Private body",
                            acceptance_criteria="Private criteria", db=db)
    tools, _ = _reader_tool(db, monkeypatch)
    args = {"thread_id": "owner"}
    if mode == "full":
        args["mode"] = "full"
    if mode == "node":
        args["node_id"] = node.id
    result = json.loads(await tools.PlanReadTool().execute(**args))
    serialized = json.dumps(result)
    assert "Private" not in serialized
    assert WITHHELD_LOCAL_ONLY in serialized
    assert node.id in serialized
    if mode == "node":
        assert result["title"] == result["description"] == result["acceptance_criteria"] == WITHHELD_LOCAL_ONLY
        assert result["state"] == "pending"
        assert result["created_at"]
    elif mode == "full":
        assert result["nodes"][0]["id"] == node.id
        assert result["nodes"][0]["kind"] == "task"
    else:
        assert result["current"]["rows"][0]["id"] == node.id
        assert result["current"]["rows"][0]["label"] == "waiting"
        assert result["progress"]["total"] == 1


@pytest.mark.asyncio
async def test_same_project_read_is_unchanged(db, monkeypatch):
    _threads(db)
    plan = service.ensure_plan("thread", "owner", db=db)
    node = service.add_node(plan.id, kind="task", title="Visible", acceptance_criteria="Done", db=db)
    tools, _ = _reader_tool(db, monkeypatch)
    result = json.loads(await tools.PlanReadTool().execute(thread_id="owner", node_id=node.id))
    assert result["title"] == "Visible"
    assert result["acceptance_criteria"] == "Done"


@pytest.mark.asyncio
async def test_fenced_status_read_pages_with_its_cursor(db, monkeypatch):
    _threads(db, owner_project="project-b")
    _cloud_reader(db)
    plan = service.ensure_plan("thread", "owner", db=db)
    nodes = [service.add_node(plan.id, kind="task", title=f"Private {i}", acceptance_criteria="Done", db=db)
             for i in range(6)]
    tools, _ = _reader_tool(db, monkeypatch)
    first = json.loads(await tools.PlanReadTool().execute(thread_id="owner"))
    page = first["current"]
    assert page["omitted_count"] > 0
    assert page["continue_read"] == (
        f"plan_read(thread_id='owner', section='current', cursor='{page['cursor']}')"
    )
    rest = json.loads(await tools.PlanReadTool().execute(thread_id="owner", section="current", cursor=page["cursor"]))
    served = [row["id"] for row in page["rows"]] + [row["id"] for row in rest["rows"]]
    assert sorted(served) == sorted(node.id for node in nodes)
    assert "Private" not in json.dumps(rest)


@pytest.mark.asyncio
async def test_ordinary_project_text_is_not_marked_local_only(db, monkeypatch):
    _threads(db, owner_project="project-b")
    plan = service.ensure_plan("thread", "owner", db=db)
    node = service.add_node(plan.id, kind="task", title="Visible", acceptance_criteria="Done", db=db)
    assert for_thread({"title": "Visible", "id": node.id}, recipient="reader", owner="owner", db=db) == {
        "title": "Visible", "id": node.id,
    }


def test_unknown_text_and_forged_enum_are_withheld():
    assert project({"new_field": "secret", "kind": "secret", "state": "active", "item_id": "abc", "count": 2}) == {
        "new_field": WITHHELD_LOCAL_ONLY, "kind": WITHHELD_LOCAL_ONLY, "state": "active", "item_id": "abc", "count": 2,
    }


def test_every_word_a_plans_status_can_say_is_kept():
    """Read from the one function that writes them, so a new word can't be left out here."""
    returned = [node for node in ast.walk(ast.parse(inspect.getsource(status._severity))) if isinstance(node, ast.Return)]
    words = {leaf.value for node in returned for leaf in ast.walk(node) if isinstance(leaf, ast.Constant)}
    assert {"not_moving", "needs_input", "paused", "ready"} <= words
    assert {word: project({"severity": word})["severity"] for word in words} == {word: word for word in words}


def test_a_conflict_keeps_its_condition_and_state_but_not_the_other_tasks_title():
    conflict = {"condition": "executor_selected", "selected_node_id": "abc", "selected_node_state": "active"}
    assert project({**conflict, "selected_node_title": "secret"}) == {
        **conflict, "selected_node_title": WITHHELD_LOCAL_ONLY,
    }


@pytest.mark.parametrize("key", ["severity", "condition", "selected_node_state", "label"])
def test_a_state_field_holds_only_a_fixed_word(key):
    assert project({key: "Count the till"}) == {key: WITHHELD_LOCAL_ONLY}


@pytest.mark.parametrize("made", ["1a2b3c4d", "1a2b3c4d-5e6", uuid.uuid4().hex, str(uuid.uuid4())])
def test_an_owner_id_corsia_made_is_kept(made):
    assert project({"owner_id": made}) == {"owner_id": made}


@pytest.mark.parametrize("typed", ["Ada Moss", "user:ada", "ada@example.com", "5550100199", "1A2B3C4D", ""])
def test_a_typed_owner_id_is_withheld(typed):
    assert project({"owner_id": typed}) == {"owner_id": WITHHELD_LOCAL_ONLY}


def test_an_outside_owners_id_is_withheld_whatever_its_form():
    """An account number can have the form of an id CORSIA makes."""
    blocker = {"owner_kind": "external", "owner_id": "20261226"}
    assert project(blocker) == {**blocker, "owner_id": WITHHELD_LOCAL_ONLY}
    assert project({**blocker, "owner_id": None}) == {**blocker, "owner_id": None}


@pytest.mark.asyncio
async def test_a_fenced_plan_read_says_its_state_and_not_who_a_blocker_names(db, monkeypatch):
    _threads(db, owner_project="project-b")
    _cloud_reader(db)
    plan = service.ensure_plan("thread", "owner", db=db)
    service.add_node(plan.id, kind="task", title="Private next", acceptance_criteria="Done", db=db)
    node = service.add_node(plan.id, kind="task", title="Private call", acceptance_criteria="Done", db=db)
    holds.place_hold(node.id, kind="blocked", reason_key="vendor", reason="Private reason", owner_kind="external",
                     owner_id="Ada Moss", expected_revision=node.revision, actor_id="owner", provenance="test.words",
                     db=db)
    db.commit()
    tools, _ = _reader_tool(db, monkeypatch)

    whole = json.loads(await tools.PlanReadTool().execute(thread_id="owner"))
    assert whole["severity"] == "ready"
    read = await tools.PlanReadTool().execute(thread_id="owner", node_id=node.id)
    assert "Ada Moss" not in read and "Private" not in read
    assert "external" in read


def test_unreadable_recipient_fails_closed(db):
    _threads(db, owner_project="project-b")
    _cloud_reader(db)
    assert for_thread({"title": "secret", "id": "abc"}, recipient="missing", owner="owner", db=db) == {
        "title": WITHHELD_LOCAL_ONLY, "id": "abc",
    }
    assert for_thread("visible", recipient=None, owner="owner", db=db) == "visible"


def test_own_plan_text_reads_no_caller_facts(db, monkeypatch):
    _threads(db, owner_project="project-b")
    monkeypatch.setattr("infra.corsia_agent.get_corsia_agent", lambda **_kwargs: pytest.fail("caller read"))
    assert for_thread({"title": "mine"}, recipient="owner", owner="owner", db=db) == {"title": "mine"}


def test_a_chat_in_an_open_project_costs_two_reads_beside_a_local_only_one(db):  # noqa: F811
    from plans.withheld_projection import fences_thread

    _threads(db, owner_project="project-a")
    _cloud_reader(db)
    reads = []
    db.set_trace_callback(reads.append)
    try:
        assert not fences_thread(db, "reader", "owner")
    finally:
        db.set_trace_callback(None)
    assert len(reads) == 2, reads


@pytest.mark.parametrize("archived", [False, True], ids=["open-chat", "archived-chat"])
@pytest.mark.parametrize("local_only", [True, False], ids=["local-only", "open-project"])
def test_wakes_and_notices_find_the_chat_behind_a_plan(db, local_only, archived):  # noqa: F811
    from plans.withheld_projection import for_plan, notice, wake_content

    _threads(db, owner_project="project-b")
    if local_only:
        _cloud_reader(db)
    mine, theirs = (service.ensure_plan("thread", chat, db=db) for chat in ("reader", "owner"))
    node = service.add_node(theirs.id, kind="task", title="Private title", acceptance_criteria="Done", db=db)
    if archived:
        db.execute("UPDATE threads SET archived_at='t' WHERE id='owner'")
    db.commit()
    facts = {"node_id": node.id, "title": "Private title"}

    told = {
        "wake": wake_content(f"Private line\n{json.dumps(facts)}", recipient="reader", plan_id=theirs.id, db=db),
        "by plan": for_plan(facts, recipient="reader", plan_id=theirs.id, db=db),
        "by task": for_plan(facts, recipient="reader", plan_id=None, node_id=node.id, db=db),
        "notice": notice("Private line", {**facts, "worker_thread_id": "owner"}, parent_plan_id=mine.id, db=db),
    }

    for name, words in told.items():
        text = json.dumps(words)
        assert node.id in text, name
        assert ("Private" in text) is not local_only, name
        assert (WITHHELD_LOCAL_ONLY in text) is local_only, name


@pytest.mark.parametrize("caller", [
    {"thread_id": None},
    {"thread_id": "gone", "known": False},
    {"thread_id": "reader", "project_id": "project-a"},
    {"thread_id": "reader", "project_id": "project-b"},
    {"thread_id": "reader"},
    {"thread_id": "reader", "designated_agent": "reader"},
    {"thread_id": "reader", "designated_agent": "reader", "local_only": True},
], ids=["person", "unreadable", "outside", "inside", "no-project", "corsia-agent", "corsia-agent-local-only"])
def test_asking_about_some_projects_answers_as_asking_about_all_does(db, caller):  # noqa: F811
    from infra.project_fence import ALL, Caller, fenced_project_ids

    _threads(db, owner_project="project-b")
    _cloud_reader(db)
    every = fenced_project_ids(Caller(**caller), db=db)
    for among in (frozenset(), frozenset({"project-a"}), frozenset({"project-b"}), frozenset({"project-a", "project-b"})):
        some = fenced_project_ids(Caller(**caller), db=db, among=among)
        assert some is ALL if every is ALL else some == every & among
