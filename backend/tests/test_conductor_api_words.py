"""What ``corsia_api``'s attention and plan reads return for Local only projects and chats.

Real routes, a real registry and the real tool in a fresh workspace. Every text a withheld chat
wrote, or a file in its project is named by, contains SEALED; what the reader may always read
contains PLAIN. The person reads the same routes signed in.
"""
from __future__ import annotations

from datetime import datetime
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from infra.conductor import set_scope_coordinator
from infra.database import get_db
from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT
from llm.locality import set_project_cloud_models_off
from plans import artifact_links, closure, decisions, mutations, service
from plans.boundary import PlanActor, mutate
from tests.auth_fixtures import OWNER_SESSION_TOKEN, OWNER_USER
from tests.event_routing_helpers import mk_thread
from tests.test_instruction_owners import _project, workspace  # noqa: F401 - setup helper and fixture
from tests.test_plan_decisions import _draft_kwargs
from tools.conductor_api_policy import registered_routes, route_class
from tools.conductor_api_words import READS
from tools.corsia_api import CorsiaApiTool

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

USER = OWNER_USER


def _actor(thread, project=None):
    return PlanActor(thread, USER, project)


def _op(db, plan_id, node_id, operation, actor, **params):
    return mutate(plan_id, operation, {
        "node_id": node_id, "expected_revision": service.get_node(node_id, db=db).revision, **params,
    }, actor=actor, provenance="test.words", mutation_id=uuid.uuid4().hex, db=db)


def _title(db, thread, title):
    db.execute("UPDATE threads SET title=? WHERE id=?", (title, thread))


def _document(db, root, owner, slug, name, title):
    """A registered document with its file in that project's folder."""
    from registry import models
    from registry.file_identity import external_identity_for_path

    path = root / "projects" / slug / "shared" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n\nText.\n")
    external_id = external_identity_for_path(str(path), "workspace")
    models.register_artifact(integration="workspace", type="document", external_id=external_id,
                             parent_thread_id=owner, title=title, path=str(path), db=db)
    return str(db.execute("SELECT id FROM artifact_identities WHERE external_id=?", (external_id,)).fetchone()["id"])


def _raise_note(db, owner, followers, name="SEALED"):
    """A raised item no Activity row draws, which these chats follow: the raised and rollup reads list it."""
    from registry import artifact_record, attention, models

    identity = {"integration": "local", "type": "note", "external_id": f"notes/{name}.md"}
    models.register_artifact(**identity, parent_thread_id=owner, title=f"{name} note", db=db)
    for follower in followers:
        artifact_record.subscribe_parent_chain(identity, follower, db=db)
    [note] = db.execute("SELECT id FROM artifact_identities WHERE external_id=?", (identity["external_id"],)).fetchall()
    attention.raise_attention(note["id"], db=db)
    db.commit()


def _ask_review(db, plan_id, node_id, artifact_id, actor, reason):
    _op(db, plan_id, node_id, "block_node", actor, reason_key="review", reason=reason, owner_kind="user",
        ask_artifact_id=artifact_id)


def _ask_to_sign_in(monkeypatch, workspace, thread):
    """A waiting approval to fill a saved login, which names its site and user name."""
    from infra import saved_login_fills, saved_logins

    state = workspace.parent / "words-state"
    state.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", state)
    monkeypatch.setattr(saved_login_fills, "_approvals", {})
    login = {"site": "https://example.com", "username": "SEALED@example.com", "password": uuid.uuid4().hex}
    saved_login_fills.request_fill(thread, saved_logins.save_login(**login, saved_by=USER))


def _reply_to_the_person(db, artifact_id, authors):
    """The person's comment on a document and these chats' unread replies, the last one newest."""
    db.execute("INSERT INTO doc_comments(id,artifact_id,author,author_kind,body,created_at,updated_at)"
               " VALUES ('root',?,'person','user','question','2026-01-01','2026-01-01')", (artifact_id,))
    for day, author in enumerate(authors, start=2):
        at = f"2026-01-0{day}"
        db.execute("INSERT INTO doc_comments(id,artifact_id,parent_id,author,author_kind,author_thread_id,body,"
                   "created_at,updated_at) VALUES (?,?,'root','agent','agent',?,'answer',?,?)",
                   (f"reply-{author}", artifact_id, author, at, at))
    db.commit()


@pytest.fixture
def scene(workspace, monkeypatch):  # noqa: F811
    """Two projects, a chat in each, a worker in the sealed one under the plain chat, and asks of every kind."""
    from infra import held_replies
    from tools import action_drafts

    _project(workspace, "alpha", conductor="alpha-lead")
    _project(workspace, "beta", conductor="beta-lead")
    mk_thread("agent")
    mk_thread("plain", project_id="alpha")
    mk_thread("sealed", project_id="alpha")
    mk_thread("worker", project_id="alpha", spawned_by="plain")
    db = get_db()
    assert set_scope_coordinator("workspace", "agent", db=db)
    db.execute("UPDATE projects SET name='SEALED project' WHERE id='beta'")
    for thread, title in (("sealed", "SEALED chat"), ("worker", "SEALED worker"), ("plain", "PLAIN chat"),
                          ("agent", "PLAIN agent"), ("beta-lead", "SEALED lead"), ("alpha-lead", "PLAIN lead")):
        _title(db, thread, title)
    db.execute("UPDATE threads SET user_id=?", (USER,))  # the person who signs in below
    db.commit()

    # The sealed chat's plan: a task for the person, a review, a decision, a held message and a draft.
    sealed, me = service.ensure_plan("thread", "sealed", db=db).id, _actor("sealed", "alpha")
    phase = service.add_node(sealed, kind="phase", title="SEALED phase", acceptance_criteria="SEALED", db=db).id
    task = service.add_node(sealed, kind="task", title="SEALED errand", acceptance_criteria="SEALED done",
                            description="SEALED how", assignee="user", parent_id=phase, db=db).id
    review = service.add_node(sealed, kind="task", title="SEALED review", acceptance_criteria="SEALED", db=db).id
    sealed_doc = _document(db, workspace, "sealed", "beta", "bid.md", "SEALED bid")
    db.commit()
    _ask_review(db, sealed, review, sealed_doc, me, "SEALED please read")
    dropped = service.add_node(sealed, kind="task", title="SEALED dropped", acceptance_criteria="SEALED", db=db).id
    closure.close_node(dropped, reason="SEALED not needed", db=db)
    source = service.add_node(sealed, kind="task", title="SEALED source", acceptance_criteria="SEALED",
                              parent_id=phase, db=db).id
    db.commit()
    common = {"actor": me, "provenance": "test.words", "db": db}
    options = [{**option, "label": f"SEALED {index}"} for index, option in enumerate(_draft_kwargs()["options"])]
    decision = decisions.draft(sealed, source_node_id=source, mutation_id=uuid.uuid4().hex, **common, **_draft_kwargs(
        title="SEALED which?", context="SEALED", tradeoff="SEALED", rationale="SEALED", options=options,
    )).result["decision"]
    for step in (decisions.parent_review, decisions.raise_to_user):
        decision = step(decision["id"], expected_revision=decision["revision"], mutation_id=uuid.uuid4().hex,
                        **common).result["decision"]
    held_replies.hold(user_id=USER, sender_thread_id="sealed", recipient_thread_id="plain", text="SEALED words",
                      via="tool", db=db)
    draft = workspace / "projects" / "beta" / "working" / "SEALED.eml"
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_bytes(b"Subject: SEALED offer\n\nHello")
    action_drafts.create_draft("sealed", "email", "projects/beta/working/SEALED.eml",
                               b"Subject: SEALED offer\n\nHello", db=db)
    _raise_note(db, "sealed", followers=("agent", "beta-lead"))
    _ask_to_sign_in(monkeypatch, workspace, "sealed")
    # A lead's reason for where the errand sits, and a reply beside the plain chat's on its own document.
    db.execute("INSERT INTO ask_places(user_id,ask_key,lead_place,lead_reason,lead_id,lead_set_at)"
               " VALUES (?,?,'today','SEALED reason','alpha-lead','2026-01-01T00:00:00+00:00')", (USER, f"task:{task}"))
    notes = _document(db, workspace, "plain", "alpha", "notes.md", "PLAIN notes")
    _reply_to_the_person(db, notes, ("sealed", "plain"))

    # The plain chat's plan, which quotes the sealed one: a worker, a dependency, a linked document.
    plain, you = service.ensure_plan("thread", "plain", db=db).id, _actor("plain", "alpha")
    errand = service.add_node(plain, kind="task", title="PLAIN errand", acceptance_criteria="PLAIN done",
                              assignee="user", db=db).id
    step = service.add_node(plain, kind="task", title="PLAIN handed over", acceptance_criteria="PLAIN",
                            spawn_kind="claude-code", db=db).id
    service.transition_node(step, "active", db=db)
    mutations.attach_spawned_thread(step, "worker", db=db)
    waits = service.add_node(plain, kind="task", title="PLAIN after", acceptance_criteria="PLAIN", db=db).id
    db.commit()
    _op(db, plain, waits, "add_dependency", you, depends_on_node_id=source)
    linked = service.add_node(plain, kind="task", title="PLAIN linked", acceptance_criteria="PLAIN", db=db).id
    artifact_links.link(linked, sealed_doc, "input", actor_id="plain", provenance="test.words", db=db)
    worker = service.ensure_plan("thread", "worker", db=db).id
    need = service.add_node(worker, kind="task", title="SEALED need", acceptance_criteria="SEALED", db=db).id
    db.commit()
    _op(db, worker, need, "block_node", _actor("worker", "alpha"), reason_key="missing_input",
        reason="SEALED what I need", owner_kind="parent", owner_id=None)
    # Handing over to, or waiting on, another project's chat is refused, so a plan only comes to quote
    # one when that chat moves later.
    db.execute("UPDATE threads SET project_id='beta' WHERE id IN ('sealed','worker')")
    db.commit()
    yield {"db": db, "sealed": sealed, "plain": plain, "worker": worker, "phase": phase, "task": task, "step": step,
           "errand": errand, "waits": waits, "linked": linked, "doc": sealed_doc, "root": workspace,
           "decision": decision["id"]}
    db.close()


def _paths(scene, reader="agent") -> dict[str, tuple[str, dict]]:
    """One real call to each guarded route, by its template, plus the variants that carry other words."""
    return {
        "/api/attention/queue": ("/api/attention/queue", {"view": "activity"}),
        "/api/attention/queue (dock)": ("/api/attention/queue", {}),
        "/api/attention/items/{key}": (f"/api/attention/items/task:{scene['task']}", {}),
        "/api/attention/items/{key} (decision)": (f"/api/attention/items/decision:{scene['decision']}", {}),
        "/api/attention/raised": ("/api/attention/raised", {}),
        "/api/attention/rollup": ("/api/attention/rollup", {"parent_thread_id": reader}),
        "/api/plans/activity/scopes/workspace": ("/api/plans/activity/scopes/workspace", {}),
        "/api/plans/activity/scopes/projects/{project_id}": ("/api/plans/activity/scopes/projects/beta", {}),
        "/api/plans/operator/scopes/workspace": ("/api/plans/operator/scopes/workspace", {}),
        "/api/plans/operator/scopes/projects/{project_id}": ("/api/plans/operator/scopes/projects/beta", {}),
        "/api/plans/operator/threads/{thread_id}": ("/api/plans/operator/threads/plain", {}),
        "/api/plans/operator/nodes/{node_id}/child": (f"/api/plans/operator/nodes/{scene['step']}/child", {}),
        "/api/plans/operator/thread-states": ("/api/plans/operator/thread-states", {"ids": "plain,sealed,worker"}),
        "/api/plans/{plan_id}/folded": (f"/api/plans/{scene['sealed']}/folded", {}),
        "/api/plans/{plan_id}/nodes/{node_id}": (f"/api/plans/{scene['sealed']}/nodes/{scene['task']}", {}),
        "/api/plans/{plan_id}/nodes/{node_id} (quoting)": (f"/api/plans/{scene['plain']}/nodes/{scene['step']}", {}),
        "/api/plans/{plan_id}/nodes/{node_id} (waiting)": (f"/api/plans/{scene['plain']}/nodes/{scene['waits']}", {}),
        "/api/plans/{plan_id}/nodes/{node_id} (linking)": (f"/api/plans/{scene['plain']}/nodes/{scene['linked']}", {}),
        "/api/plans/{plan_id}/nodes/{node_id}/path": (f"/api/plans/{scene['sealed']}/nodes/{scene['task']}/path", {}),
    }


#: Clock readings, which move between two calls.
_MOVING = {"as_of", "server_now", "revision_token", "age_seconds", "seconds"}


def _still(value):
    if isinstance(value, dict):
        return {key: _still(item) for key, item in value.items() if key not in _MOVING}
    return [_still(item) for item in value] if isinstance(value, list) else value


async def _agent(name, path, query):
    result = await CorsiaApiTool().execute("GET", path, query=query, _thread_id=name)
    assert result.startswith("{"), result
    answer = json.loads(result)
    assert answer["status"] == 200, answer
    return _still(answer["data"])


def _person(path, query):
    """The same route, signed in, with the tool's own credential filter so the two compare."""
    from main import app
    from tools.conductor_api_policy import safe_response

    response = TestClient(app).get(path, params=query, headers={"Authorization": f"Bearer {OWNER_SESSION_TOKEN}"})
    assert response.status_code == 200, response.text
    return _still(safe_response(response.json()))


def _app_routes():
    from main import app

    return [route for route in registered_routes(app) if getattr(route, "path", "") in READS]


def _shape(value):
    """Everything but the texts: keys, list lengths, numbers, flags and nulls."""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_shape(item) for item in value]
    return "text" if isinstance(value, str) else value


_STATE_KEYS = {"state", "condition", "liveness", "label_key", "tone_key", "held_by", "status", "assignee", "size"}


def _facts(value, key="", at=""):
    """Each state word and time in an answer, by where it stands."""
    if isinstance(value, dict):
        return {k: v for name, item in value.items() for k, v in _facts(item, name, f"{at}/{name}").items()}
    if isinstance(value, list):
        return {k: v for index, item in enumerate(value) for k, v in _facts(item, key, f"{at}/{index}").items()}
    if not isinstance(value, str):
        return {}
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return {at: value} if key in _STATE_KEYS else {}
    return {at: value}


#: The attention and plan reads; ``test_conductor_api_measurement_words`` has Measurement's.
GUARDED = {path for path in READS if not path.startswith("/api/measurement")}


def _cloud_off(db, on=True):
    set_project_cloud_models_off("beta", cloud_models_off=on, db=db)
    db.commit()


#: Reads that answer the signed-in person only, so no agent's copy exists to withhold words from.
PERSON_ONLY = {"/api/attention/places/nodes/{node_id}"}


@pytest.mark.asyncio
async def test_an_agent_is_refused_a_person_only_read(scene):
    path = f"/api/attention/places/nodes/{scene['task']}"
    assert "SEALED reason" in json.dumps(_person(path, {}))
    result = await CorsiaApiTool().execute("GET", path, query={}, _thread_id="agent")
    assert json.loads(result)["status"] == 403
    assert "SEALED" not in result


def test_every_open_attention_and_plan_read_is_guarded():
    """A new read of asks or plans that agents can call must be added to ``READS``, or ruled out here."""
    from main import app

    words = ("/api/attention", "/api/plans")
    found = {route.path for route in registered_routes(app)
             if getattr(route, "path", "").startswith(words) and "GET" in (getattr(route, "methods", None) or ())
             and route_class(route) == "open"}
    assert found == GUARDED | PERSON_ONLY


def test_the_scene_lists_every_kind_of_activity_row(scene):
    """So a kind whose words no test withholds can't pass unseen."""
    answer = _person(*_paths(scene)["/api/attention/queue"])
    rows = [*answer["items"], *answer["notifications"]["items"]]
    kinds = {"task", "review", "decision", "document", "approval", "message", "draft"}
    assert {row["kind"] for row in rows} == kinds
    assert "SEALED reason" in json.dumps([row["place_reason"] for row in answer["items"]])
    assert ["PLAIN chat", "SEALED chat"] in [row["detail"].get("agents") for row in rows]


def test_the_scene_calls_every_guarded_route_but_the_review_bar(scene):
    called = {template.partition(" (")[0] for template in _paths(scene)}
    assert called == GUARDED - {"/api/attention/{artifact_id}/review"}


@pytest.mark.asyncio
async def test_a_fenced_agent_keeps_the_facts_and_loses_the_words(scene):
    before = {name: _person(*call) for name, call in _paths(scene).items()}
    sealed = {name for name, answer in before.items() if "SEALED" in json.dumps(answer)}
    _cloud_off(scene["db"])
    for name, call in _paths(scene).items():
        answer = await _agent("agent", *call)
        text = json.dumps(answer)
        assert "SEALED" not in text, name
        assert (WITHHELD_LOCAL_ONLY in text) == (name in sealed), name
        assert _shape(answer) == _shape(before[name]), name
        # A sealed worker's plan is withheld whole, the intent its open parent gave it included.
        if "PLAIN" in json.dumps(before[name]) and name != "/api/plans/operator/nodes/{node_id}/child":
            assert "PLAIN" in text, name
    assert sealed == set(before)  # the scene puts withheld words in every answer, so none passed by being empty


@pytest.mark.asyncio
async def test_a_withheld_plan_keeps_its_states_and_times(scene):
    before = {name: _facts(_person(*call)) for name, call in _paths(scene).items()}
    _cloud_off(scene["db"])
    for name, call in _paths(scene).items():
        assert _facts(await _agent("agent", *call)) == before[name], name
    seen = {(at.rpartition("/")[2], value) for facts in before.values() for at, value in facts.items()}
    assert {("condition", "terminal"), ("liveness", "needs-review"), ("held_by", "user"),
            ("status", "in_progress")} <= seen
    assert any("/open_starts/" in at for facts in before.values() for at in facts)


@pytest.mark.asyncio
async def test_a_plain_tasks_own_wait_stays_beside_a_withheld_one(scene):
    """Only the withheld task, the branch over it and the plan's header lose what they wait for."""
    db, plan, you = scene["db"], scene["plain"], _actor("plain", "alpha")
    made = {}
    for name, year, reason in (("open", 2030, "PLAIN supplier"), ("mixed", 2031, "PLAIN printer")):
        branch = service.add_node(plan, kind="phase", title=f"PLAIN {name}", acceptance_criteria="PLAIN", db=db).id
        leaf = service.add_node(plan, kind="task", title="PLAIN wait", acceptance_criteria="PLAIN", parent_id=branch,
                                db=db).id
        db.commit()
        _op(db, plan, leaf, "arm_watch", you, expected_event=reason,
            condition={"type": "deadline", "value": f"{year}-01-01T00:00:00+00:00"})
        made[name], made[f"{name} leaf"] = branch, leaf
    _op(db, plan, scene["waits"], "edit", you, parent_id=made["mixed"])
    call = ("/api/plans/operator/threads/plain", {})
    [before] = _person(*call)["plans"]
    db.execute("UPDATE threads SET local_only=1 WHERE id IN ('sealed','worker')")
    db.commit()
    [after] = (await _agent("agent", *call))["plans"]
    was, now = ({node["id"]: node.get("wait") for node in entry["nodes"]} for entry in (before, after))
    for name in ("open", "open leaf", "mixed leaf"):
        assert was[made[name]] and now[made[name]] == was[made[name]], name
    for seen, kept in ((was[made["mixed"]], now[made["mixed"]]), (before["display"]["wait"], after["display"]["wait"])):
        assert kept == {**seen, "label": WITHHELD_LOCAL_ONLY_CHAT}


@pytest.mark.asyncio
async def test_the_person_reads_every_word_while_the_project_is_local_only(scene):
    before = {name: _person(*call) for name, call in _paths(scene).items()}
    _cloud_off(scene["db"])
    assert {name: _person(*call) for name, call in _paths(scene).items()} == before


@pytest.mark.asyncio
async def test_an_agent_that_is_itself_local_only_reads_what_the_person_does(scene):
    _cloud_off(scene["db"])
    scene["db"].execute("UPDATE threads SET local_only=1 WHERE id='agent'")
    scene["db"].commit()
    for name, call in _paths(scene).items():
        assert await _agent("agent", *call) == _person(*call), name


@pytest.mark.asyncio
async def test_the_projects_own_lead_reads_it_unchanged(scene):
    _cloud_off(scene["db"])
    for name in ("/api/plans/activity/scopes/projects/{project_id}", "/api/plans/operator/scopes/projects/{project_id}",
                 "/api/plans/{plan_id}/nodes/{node_id}", "/api/plans/{plan_id}/nodes/{node_id}/path"):
        call = _paths(scene)[name]
        assert await _agent("beta-lead", *call) == _person(*call), name


@pytest.mark.asyncio
async def test_a_chat_marked_local_only_is_withheld_where_its_project_is_not(scene, monkeypatch):
    from infra import local_only

    db = scene["db"]
    db.execute("UPDATE projects SET name='PLAIN project' WHERE id='beta'")
    db.execute("UPDATE threads SET title='PLAIN lead' WHERE id='beta-lead'")
    # A document's name follows its project, which is not marked here.
    db.execute("UPDATE artifact_identities SET title='PLAIN bid' WHERE id=?", (scene["doc"],))
    db.commit()
    before = {name: _person(*call) for name, call in _paths(scene).items()}
    db.execute("UPDATE threads SET local_only=1 WHERE id IN ('sealed','worker')")
    db.commit()
    # The person has no model for the rule to judge, so nothing of theirs may pass through it.
    assert {name: _person(*call) for name, call in _paths(scene).items()} == before
    assert "SEALED errand" in json.dumps(before["/api/attention/queue"])
    for reader in ("agent", "beta-lead"):  # the project's own lead on a cloud model is a cloud reader too
        for name, call in _paths(scene, reader).items():
            text = json.dumps(await _agent(reader, *call))
            assert "SEALED" not in text, (reader, name)
            assert WITHHELD_LOCAL_ONLY not in text, (reader, name)
        text = json.dumps(await _agent(reader, *_paths(scene)["/api/attention/queue"]))
        assert WITHHELD_LOCAL_ONLY_CHAT in text
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: False)
    for name, call in _paths(scene).items():
        assert await _agent("agent", *call) == _person(*call), name


@pytest.mark.asyncio
async def test_a_plain_plan_loses_only_what_it_quotes(scene):
    path = ("/api/plans/operator/threads/plain", {})
    before = {node["id"]: node for node in _person(*path)["plans"][0]["nodes"]}
    _cloud_off(scene["db"])
    after = {node["id"]: node for node in (await _agent("agent", *path))["plans"][0]["nodes"]}
    assert after[scene["errand"]] == before[scene["errand"]]
    for key in ("step", "waits", "linked"):
        was, now = before[scene[key]], after[scene[key]]
        assert (now["title"], now["state"]) == (was["title"], was["state"])
        assert now["acceptance_criteria"] == "PLAIN"
    [link] = after[scene["linked"]]["artifacts"]
    assert (link["id"], link["title"]) == (scene["doc"], WITHHELD_LOCAL_ONLY)
    assert after[scene["waits"]]["unmet_dependencies"] == before[scene["waits"]]["unmet_dependencies"]


@pytest.mark.asyncio
async def test_a_review_bar_withholds_the_asks_of_a_sealed_chat(scene):
    """The document is in the reader's reach; one of its two askers is not, and neither is its step.

    The other asker holds two asks on it, and the bar lists that asker once.
    """
    from plans import holds, user_ask, user_step_instructions

    db, root = scene["db"], scene["root"]
    shared = _document(db, root, "plain", "alpha", "plan.md", "PLAIN plan")
    db.commit()
    for thread, reason in (("plain", "PLAIN older"), ("plain", "PLAIN look"), ("sealed", "SEALED look")):
        plan = service.ensure_plan("thread", thread, db=db).id
        node = service.add_node(plan, kind="task", title=reason, acceptance_criteria="Read", db=db).id
        db.commit()
        # Placed directly: a second open ask on one document is refused today, but older ones are still read.
        user_ask.attach(db, node, shared, actor_id=thread, provenance="test.words")
        holds.place_hold(node, kind="blocked", reason_key="review", reason=reason, owner_kind="user", owner_id=shared,
                         expected_revision=service.get_node(node, db=db).revision, actor_id=thread,
                         provenance="test.words", db=db)
    unasked = _document(db, root, "plain", "alpha", "steps.md", "PLAIN steps")
    for document in (shared, unasked):
        artifact_links.link(scene["task"], document, "input", actor_id="sealed",
                            provenance=user_step_instructions.PROVENANCE, db=db)
    db.commit()
    call = (f"/api/attention/{shared}/review", {})
    before = _person(*call)
    assert before["person_step"]["node_title"] == "SEALED errand"
    assert {before["ask_reason"], *(ask["reason"] for ask in before["other_asks"])} == {"PLAIN look", "SEALED look"}
    _cloud_off(db)
    after = await _agent("agent", *call)
    text = json.dumps(after)
    assert "SEALED" not in text and "PLAIN look" in text and WITHHELD_LOCAL_ONLY in text
    assert after["hold_ids"] == before["hold_ids"] and _shape(after) == _shape(before)
    assert len(after["hold_ids"]) == 3 and len(after["other_askers"]) == len(after["other_asks"]) == 1
    assert after["person_step"]["node_id"] == before["person_step"]["node_id"]
    assert _person(*call) == before
    # The step is withheld on a document nobody asks about, too.
    call = (f"/api/attention/{unasked}/review", {})
    assert _person(*call)["ask_raised"] is False and "SEALED" in json.dumps(_person(*call))
    text = json.dumps(await _agent("agent", *call))
    assert "SEALED" not in text and WITHHELD_LOCAL_ONLY in text


def test_withholding_reads_no_more_for_more_plans_rows_or_nodes(scene):
    """The reads withholding adds depend on the route, never on how much it answered with."""
    from tools import conductor_api_words

    db = scene["db"]
    routes = {route.path: route for route in _app_routes()}

    def added(name):
        template = name.partition(" (")[0]
        path, query = _paths(scene)[name]
        answer = _person(path, query)
        statements = []
        connection = get_db()
        connection.set_trace_callback(statements.append)
        try:
            _, matched = routes[template].matches({"type": "http", "method": "GET", "path": path, "root_path": ""})
            READS[template](conductor_api_words._Reader("agent", matched["path_params"], connection), answer)
        finally:
            connection.close()
        return len(statements), len(json.dumps(answer))

    names = ("/api/attention/queue", "/api/attention/raised", "/api/plans/activity/scopes/workspace",
             "/api/plans/operator/scopes/workspace", "/api/plans/operator/threads/{thread_id}",
             "/api/plans/operator/thread-states")
    _cloud_off(db)
    before = {name: added(name) for name in names}
    for index in range(4):
        thread = f"more-{index}"
        mk_thread(thread, project_id="beta" if index % 2 else "alpha")
        db.execute("UPDATE threads SET user_id=? WHERE id=?", (USER, thread))
        db.commit()
        for plan in (service.ensure_plan("thread", thread, db=db).id, scene["plain"]):
            service.add_node(plan, kind="task", title="More", acceptance_criteria="More", assignee="user", db=db)
        _raise_note(db, thread, followers=("agent",), name=f"more-{index}")
        db.commit()
    after = {name: added(name) for name in names}
    assert {name: count for name, (count, _) in after.items()} == {name: count for name, (count, _) in before.items()}
    assert all(after[name][1] > before[name][1] for name in names)


@pytest.mark.asyncio
async def test_a_mixed_list_keeps_every_row_and_one_rows_failure_sends_none(scene, monkeypatch):
    from plans import withheld_projection

    call = _paths(scene)["/api/attention/queue"]
    before = _person(*call)["items"]
    _cloud_off(scene["db"])
    after = (await _agent("agent", *call))["items"]
    assert [row["key"] for row in after] == [row["key"] for row in before]
    opened = [row for row in before if "SEALED" not in json.dumps(row)]
    withheld = [row for row in after if WITHHELD_LOCAL_ONLY in json.dumps(row)]
    assert opened and len(withheld) > 1 and len(opened) + len(withheld) == len(before)
    assert [row for row in after if row not in withheld] == opened

    real, last = withheld_projection._withheld_row, withheld[-1]["key"]

    def broken(row, words):
        if row["key"] == last:
            raise RuntimeError("no answer")
        return real(row, words)

    monkeypatch.setattr(withheld_projection, "_withheld_row", broken)
    result = await CorsiaApiTool().execute("GET", call[0], query=call[1], _thread_id="agent")
    assert result.startswith("Error:") and "SEALED" not in result and "PLAIN" not in result


@pytest.mark.asyncio
async def test_a_failure_to_withhold_fails_the_call(scene, monkeypatch):
    from tools import conductor_api_words

    def broken(*_args, **_kwargs):
        raise RuntimeError("no answer")

    _cloud_off(scene["db"])
    monkeypatch.setattr(conductor_api_words, "withhold_for_activity", broken)
    result = await CorsiaApiTool().execute("GET", "/api/attention/queue", query={"view": "activity"}, _thread_id="agent")
    assert result.startswith("Error:") and "SEALED" not in result
