"""Each kind of ask the person moved leaves with its source: no row stays and one exit is recorded.

Every ask is raised and closed by its real producer and settle path, on the real store; nothing
on either side is mocked. Task and review exits are covered in ``test_later_pile_places`` and
``test_ask_pile_journeys``.
"""

from __future__ import annotations

import json
import uuid

import pytest

from plans import ask_place, service
from plans.boundary import PlanActor
from tests.test_later_pile_places import AGENT, _draft_decision, db, person  # noqa: F401

PERSON_ACTOR = PlanActor(None, "user", None, kind="user")
EXIT = "activity.ask.left"


def _left(db, key: str) -> dict:
    """The ask's one exit; and no row left behind."""
    assert db.execute("SELECT COUNT(*) FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == 0
    [event] = db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name=? AND subject_key=?", (EXIT, key),
    ).fetchall()
    return json.loads(event[0])


def _zoned(stored: str) -> str:
    """A source's stored raise time as the exit event carries it: with its zone (naive is UTC)."""
    from infra.time import utc_storage_datetime

    return utc_storage_datetime(stored).isoformat()


def _placed(db, user_id: str, key: str) -> None:
    ask_place.person_move(db, user_id, key, "later", "2099-02-01")
    db.commit()
    assert db.execute("SELECT person_place FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == "later"


# --- in-memory store: decision, held reply, email draft ----------------------------------------


def test_an_answered_decision_leaves_once(db, person):
    from plans import decisions

    plan = service.ensure_plan("thread", "owner", db=db)
    source = service.add_node(plan.id, kind="task", title="Choose", acceptance_criteria="Chosen", db=db)
    draft = _draft_decision(db, plan.id, source.id)["decision"]
    op = dict(mutation_id=uuid.uuid4().hex, actor=AGENT, provenance="test", db=db)
    reviewed = decisions.parent_review(draft["id"], expected_revision=draft["revision"], **op).result["decision"]
    raised = decisions.raise_to_user(draft["id"], expected_revision=reviewed["revision"],
                                     **{**op, "mutation_id": uuid.uuid4().hex}).result["decision"]
    key = f"decision:{draft['id']}"
    _placed(db, person, key)
    decisions.answer(draft["id"], option_id="A", expected_revision=raised["revision"], mutation_id=uuid.uuid4().hex,
                     actor=PERSON_ACTOR, provenance="test", db=db)
    attributes = _left(db, key)
    assert (attributes["person_place"], attributes["how"], attributes["by"]) == ("later", "acted", "person")
    assert attributes["raised_at"] == _zoned(raised["raised_at"])


@pytest.mark.parametrize(("state", "how", "by"), [("declined", "acted", "person"),
                                                   ("not_sent", "settled_elsewhere", "platform")])
def test_a_held_reply_leaves_once_with_its_raise_time(db, person, state, how, by):
    from infra import held_replies

    db.execute("INSERT INTO threads (id,user_id,title,model,created_at,updated_at)"
               " VALUES ('asker','user','Asker','test/model','t','t')")
    held = held_replies.hold(user_id=person, sender_thread_id="owner", recipient_thread_id="asker",
                             text="Done.", via="tool", db=db)
    key = f"held-reply:{held['id']}"
    _placed(db, person, key)
    assert held_replies.settle(held["id"], expect="held", state=state, db=db)
    attributes = _left(db, key)
    assert (attributes["how"], attributes["by"], attributes["raised_at"]) == (how, by, _zoned(held["created_at"]))


@pytest.mark.parametrize(("close", "how", "by"), [("discard", "acted", "person"), ("withdraw", "withdrawn", "agent"),
                                                  ("send", "acted", "person")])
def test_an_email_draft_leaves_once_with_its_raise_time(db, person, close, how, by):
    from tools import action_drafts

    draft = action_drafts.create_draft("owner", "email", "drafts/note.eml", b"Subject: Hi\n\nHello", db=db)
    created = db.execute("SELECT created_at FROM action_drafts WHERE id=?", (draft["draft_id"],)).fetchone()[0]
    key = f"draft:{draft['draft_id']}"
    _placed(db, person, key)
    if close == "discard":
        action_drafts.discard_draft(draft["draft_id"], db=db)
    elif close == "withdraw":
        action_drafts.withdraw_draft(draft["draft_id"], "owner", db=db)
    else:
        row = db.execute(
            "SELECT id, recorded_revision, target_json FROM action_drafts WHERE id=?", (draft["draft_id"],),
        ).fetchone()
        action_drafts.claim_for_send(
            {"id": row[0], "recorded_revision": row[1], "target_json": row[2]}, b"Subject: Hi\n\nHello", db=db)
        action_drafts.mark_sent(draft["draft_id"], "provider-1", db=db)
    attributes = _left(db, key)
    assert (attributes["how"], attributes["by"], attributes["raised_at"]) == (how, by, _zoned(created))


# --- the shared store: fill approvals and document replies -------------------------------------


@pytest.fixture
def shared(isolated_db, tmp_path, monkeypatch):
    from auth_fixtures import OWNER_USER
    from infra import saved_login_fills as fills
    from infra.database import get_db
    from infra.state import ws

    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    monkeypatch.setattr(fills, "_approvals", {})
    monkeypatch.setattr(ws, "broadcast_to_user", lambda *_a, **_k: None)
    db = get_db()
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p1','Books','t','t')")
    db.execute("INSERT INTO threads (id,user_id,title,project_id,created_at,updated_at)"
               " VALUES ('agent-thread',?,'Bookkeeper','p1','t','t')", (OWNER_USER,))
    db.execute("INSERT OR IGNORE INTO person_settings (user_id,time_zone,updated_at) VALUES (?,'UTC','t')",
               (OWNER_USER,))
    db.commit()
    yield db, OWNER_USER
    db.close()


@pytest.mark.parametrize(("close", "how", "by"), [("approve", "acted", "person"), ("deny", "acted", "person"),
                                                  ("login deleted", "settled_elsewhere", "platform"),
                                                  ("replaced", "settled_elsewhere", "platform")])
def test_a_fill_approval_leaves_once_with_its_raise_time(shared, close, how, by):
    from infra import saved_login_fills as fills, saved_logins

    db, user = shared
    login = saved_logins.save_login(site="https://example.com", username="me@example.com",
                                    password="fill-sentinel", saved_by=user)
    request = fills.request_fill("agent-thread", login)
    key = f"approval:fill:{request['id']}"
    _placed(db, user, key)
    answer = dict(user_id=user, revision=request["revision"], application_hash=request["application_hash"])
    if close == "approve":
        fills.approve_fill(request["id"], duration_seconds=600, **answer)
    elif close == "deny":
        fills.deny_fill(request["id"], **answer)
    elif close == "login deleted":
        saved_logins.delete_login(login)
    else:  # the login's choice of agents changed, so the agent's next ask replaces the waiting one
        from infra import credential_scope
        from infra.database import write_transaction

        with write_transaction(None, scope="test_scope") as conn:
            credential_scope.set_selection(conn, "login", login, {"everyone": True, "projects": [],
                                                                  "outside": False, "agents": []},
                                           expected_revision=0)
        assert fills.request_fill("agent-thread", login)["id"] != request["id"]
    attributes = _left(db, key)
    assert (attributes["how"], attributes["by"], attributes["raised_at"]) == (how, by, _zoned(request["created_at"]))


def _replied(db, user: str) -> tuple[str, dict, dict]:
    from doc_feedback_helpers import add_comment, seed_document, seed_thread

    seed_thread(db, "doc-owner")
    db.execute("UPDATE threads SET user_id=? WHERE id='doc-owner'", (user,))
    artifact_id = seed_document(db, "doc-owner")
    root, _ = add_comment(db, artifact_id, author_kind="user", author="Person")
    reply, _ = add_comment(db, artifact_id, author_id="doc-owner", author="Owner", parent_id=root["id"])
    db.commit()
    return artifact_id, root, reply


@pytest.mark.parametrize("close", ["thread viewed", "documents read", "dismissed"])
def test_a_document_reply_ask_leaves_once_when_it_is_read(shared, close):
    from doceditor import comment_thread_views

    db, user = shared
    artifact_id, root, reply = _replied(db, user)
    key = f"doc:{artifact_id}"
    _placed(db, user, key)
    if close == "thread viewed":
        assert comment_thread_views.mark_viewed(user, artifact_id, root["id"], reply["id"]) == []
    elif close == "documents read":
        comment_thread_views.mark_documents_read(user, [(artifact_id, reply["id"])])
    else:
        comment_thread_views.dismiss_all(user, artifact_id)
    attributes = _left(db, key)
    assert (attributes["person_place"], attributes["how"], attributes["by"]) == ("later", "acted", "person")
    assert attributes["raised_at"] == _zoned(reply["created_at"])


# --- rows whose ask left without an exit ------------------------------------------------------


def test_a_full_read_counts_left_behind_rows_per_kind_and_a_project_read_counts_none(db, person, monkeypatch):
    from loguru import logger

    from plans import ask_place_read
    from tests.test_later_pile_places import _activity, _add_user_task, _client

    plan = service.ensure_plan("thread", "owner", db=db)
    listed = f"task:{_add_user_task(db, plan.id, due='2099-01-05')['node']['id']}"
    left_behind = ["task:gone", "review:gone", "decision:gone", "held-reply:gone", "approval:fill:gone",
                   "draft:gone", "doc:gone"]  # e.g. a fill dropped by a restart, a released document
    db.executemany("INSERT INTO ask_places (user_id,ask_key,person_place,person_set_at) VALUES (?,?,'later',?)",
                   [(person, key, "2026-12-18T00:00:00+00:00") for key in left_behind])
    db.commit()
    monkeypatch.setattr(ask_place_read, "ORPHANS", type(ask_place_read.ORPHANS)())
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="INFO")
    try:
        client = _client(db, monkeypatch)
        response = client.get("/api/attention/queue?view=activity&project_id=project")
        assert response.status_code == 200, response.text
        assert [row["place"] for row in response.json()["items"] if row["key"] == listed] == ["later"]
        assert ask_place_read.ORPHANS == {} and not [line for line in lines if "orphan" in line]

        read = _activity(client)
    finally:
        logger.remove(sink)
    assert any(row["key"] == listed for row in read["items"])
    assert ask_place_read.ORPHANS == dict.fromkeys(("task", "review", "decision", "held-reply", "approval",
                                                     "draft", "doc"), 1)
    [line] = [line for line in lines if "orphan" in line]
    assert "'approval': 1" in line
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == len(left_behind) + 1  # nothing removed
