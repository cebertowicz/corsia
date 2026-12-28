"""``corsia_api``'s reads of a scope's lead give an agent the words the chat list gives it, and no more.

Real tool, real routes and the two-project workspace of ``test_chat_calls_project_fence``.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import api.conductor as conductor_routes
from api.conductor import read_designation
from infra.project_fence import WITHHELD_LEFT_LOCAL_ONLY, WITHHELD_LOCAL_ONLY, WITHHELD_PROJECT
from tests.test_artifact_tools_project_fence import _write, two_projects, workspace  # noqa: F401 - fixtures
from tests.test_chat_calls_project_fence import SAID, _local_only
from tests.test_document_calls_project_fence import _call, _corsia_agent, _rows
from tools.conductor_api_policy import registered_routes
from tools.conductor_api_words import READS

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

WORDS = ("title", "bootloader_files", "switch_error")


def _write_the_leads_words(thread_id: str) -> None:
    """Words in every field of a lead's answer that an agent, the person or a failure writes."""
    _write("UPDATE threads SET title=?, bootloader_files=?, switch_operation_id='op', switch_status='failed',"
           " switch_error=? WHERE id=?", SAID, json.dumps([SAID]), SAID, thread_id)
    _write("INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,ended_at,error,boot_epoch)"
           " VALUES (?,?,0,'test-model','error','2026-11-01T00:00:00','2026-11-01T00:01:00',?,'boot')",
           f"{thread_id}-turn", thread_id, SAID)


async def _lead(caller: str, path: str = "/api/conductor", scope: str | None = "beta") -> dict:
    result = json.loads(await _call(caller, "GET", path, query={"scope": scope} if scope else {}))
    assert result["status"] == 200, result
    return result["data"]


async def _listed(caller: str, thread_id: str) -> dict:
    threads = json.loads(await _call(caller, "GET", "/api/threads"))["data"]
    return next(row for row in (*threads["threads"], *threads["coordination"]) if row["id"] == thread_id)


def _said(target: dict) -> dict:
    return {**{key: target[key] for key in WORDS}, "last_turn.error": target["last_turn"]["error"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("caller, local_only, withheld", [
    ("alpha-lead", False, WITHHELD_PROJECT), ("alpha-lead", True, WITHHELD_LOCAL_ONLY),
    ("beta-lead", False, None), ("beta-lead", True, None),
    ("corsia-agent", False, None), ("corsia-agent", True, WITHHELD_LOCAL_ONLY),
])
async def test_a_projects_lead_is_read_as_the_chat_list_shows_it(
        two_projects, caller, local_only, withheld):  # noqa: F811
    _corsia_agent()
    _write_the_leads_words("beta-lead")
    if local_only:
        _local_only()

    answer, listed = await _lead(caller), await _listed(caller, "beta-lead")
    target = answer["target"]

    assert {key: target[key] for key in WORDS} == {key: listed[key] for key in WORDS}
    if withheld:
        assert _said(target) == dict.fromkeys((*WORDS, "last_turn.error"), withheld)
        assert SAID not in json.dumps(answer)
    else:
        assert all(SAID in value for value in _said(target).values()), target
    # Which chat leads it, and how it runs, stay for every agent.
    assert (answer["scope"], answer["thread_id"], target["thread_id"]) == ("beta", "beta-lead", "beta-lead")
    assert (target["project_id"], target["switch_status"], target["switch_operation_id"]) == ("beta", "failed", "op")
    assert (target["last_turn"]["id"], target["last_turn"]["status"]) == ("beta-lead-turn", "error")


@pytest.mark.asyncio
async def test_a_lead_that_left_a_local_only_project_keeps_its_errors_back(two_projects):  # noqa: F811
    """From every agent, itself included; its title and instruction files stay, as in the chat list."""
    _write_the_leads_words("beta-lead")
    _write("UPDATE threads SET local_only_cut_seq=1 WHERE id='beta-lead'")

    target, listed = (await _lead("beta-lead"))["target"], await _listed("beta-lead", "beta-lead")

    assert {key: target[key] for key in WORDS} == {key: listed[key] for key in WORDS}
    assert [target["switch_error"], target["last_turn"]["error"]] == [WITHHELD_LEFT_LOCAL_ONLY] * 2
    assert target["title"] == SAID and SAID in target["bootloader_files"]


def _while_the_route_answers(monkeypatch, *, before=lambda: None, after=lambda: None) -> None:
    """Run these around the route's last read, once it holds the lead's row."""
    read = conductor_routes.read_runtime_truth

    async def changed(*args, **kwargs):
        before()
        truth = await read(*args, **kwargs)
        after()
        return truth

    monkeypatch.setattr(conductor_routes, "read_runtime_truth", changed)


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only, withheld", [(False, WITHHELD_PROJECT), (True, WITHHELD_LOCAL_ONLY)])
async def test_a_lead_that_moves_while_the_route_answers_is_judged_by_its_new_project(
        two_projects, monkeypatch, local_only, withheld):  # noqa: F811
    """Its last turn's error is read after the move, so the project it had before can't decide who reads it."""
    _write("UPDATE threads SET project_id='alpha' WHERE id='beta-lead'")
    if local_only:
        _local_only()

    def move():
        _write("UPDATE threads SET project_id='beta' WHERE id='beta-lead'")
        _write_the_leads_words("beta-lead")

    _write("UPDATE threads SET title=? WHERE id='beta-lead'", SAID)
    _while_the_route_answers(monkeypatch, before=move)

    target = (await _lead("alpha-lead"))["target"]

    assert [target["title"], target["last_turn"]["error"]] == [withheld] * 2
    assert SAID not in json.dumps(target)


@pytest.mark.asyncio
async def test_a_lead_deleted_while_the_route_answers_reads_as_no_lead(two_projects, monkeypatch):  # noqa: F811
    _write_the_leads_words("beta-lead")

    def delete():
        _write("UPDATE projects SET conductor_thread_id=NULL WHERE id='beta'")
        _write("DELETE FROM active_turns WHERE thread_id='beta-lead'")
        _write("DELETE FROM threads WHERE id='beta-lead'")

    _while_the_route_answers(monkeypatch, after=delete)

    assert await _lead("alpha-lead") == {
        "scope": "beta", "thread_id": None, "target": None, "first_run_pending": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only", [False, True])
async def test_the_corsia_agent_is_read_as_the_chat_list_shows_it(two_projects, local_only):  # noqa: F811
    """It sits in a project here, so another project's lead is outside of it."""
    _corsia_agent()
    _write("UPDATE threads SET project_id='beta' WHERE id='corsia-agent'")
    _write_the_leads_words("corsia-agent")
    if local_only:
        _local_only()

    answer, listed = await _lead("alpha-lead", "/api/corsia-agent", None), await _listed("alpha-lead", "corsia-agent")

    withheld = WITHHELD_LOCAL_ONLY if local_only else WITHHELD_PROJECT
    assert _said(answer["target"]) == dict.fromkeys((*WORDS, "last_turn.error"), withheld)
    assert {key: answer["target"][key] for key in WORDS} == {key: listed[key] for key in WORDS}
    assert answer["thread_id"] == "corsia-agent"


@pytest.mark.asyncio
async def test_a_lead_with_nothing_written_is_not_shown_as_withheld(two_projects):  # noqa: F811
    _write("UPDATE threads SET title='', bootloader_files='[]' WHERE id='beta-lead'")

    target = (await _lead("alpha-lead"))["target"]

    assert [target[key] for key in (*WORDS, "last_turn")] == ["", "[]", None, None]


@pytest.mark.asyncio
async def test_a_project_with_no_lead_answers_as_before(two_projects):  # noqa: F811
    _write("UPDATE projects SET conductor_thread_id=NULL WHERE id='beta'")

    assert await _lead("alpha-lead") == {
        "scope": "beta", "thread_id": None, "target": None, "first_run_pending": False}


@pytest.mark.asyncio
async def test_the_person_reads_every_word_of_a_local_only_projects_lead(two_projects):  # noqa: F811
    _corsia_agent()
    _write_the_leads_words("beta-lead")
    _local_only()
    [owner] = _rows("SELECT user_id FROM threads WHERE id='beta-lead'")

    target = (await read_designation({"id": owner["user_id"]}, "beta"))["target"]

    assert all(SAID in value for value in _said(target).values()), target


def _uses_of(name: str) -> set[tuple[str, str]]:
    """Every place in the backend, tests aside, that uses ``name``: its module and the function it is in."""
    backend = Path(__file__).resolve().parents[1]
    found = set()
    for path in backend.rglob("*.py"):
        module = path.relative_to(backend)
        if module.parts[0] in {"tests", ".venv", "venv"} or name not in (source := path.read_text(encoding="utf-8")):
            continue
        for outer in ast.parse(source).body:
            if any((isinstance(node, ast.Name) and node.id == name)
                   or (isinstance(node, ast.Attribute) and node.attr == name)
                   or (isinstance(node, ast.alias) and node.name == name and node.asname)
                   for node in ast.walk(outer)):
                found.add((module.with_suffix("").as_posix().replace("/", "."), getattr(outer, "name", "")))
    return found


def test_every_answer_that_holds_a_scopes_lead_is_guarded():
    """Only the two guarded reads may use the lead's answer: a helper, or a write that returns it, fails here."""
    from main import app

    guarded = {(route.endpoint.__module__, route.endpoint.__name__) for route in registered_routes(app)
               if route.path in {"/api/conductor", "/api/corsia-agent"} and route.path in READS
               and route.methods == {"GET"}}
    assert len(guarded) == 2
    assert _uses_of("read_designation") == guarded
