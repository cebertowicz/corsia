"""A per-document ask holds while its document keeps anything open, and only the person moves their side.

Document replies and reviews: a partial read or one review among several keeps the ask (and its
place) on the same instance; it leaves once, when nothing on the document is open. Every ask is
raised, read and closed by its real producer and settle path, on the real store.
"""

from __future__ import annotations

import json

import pytest

from plans import ask_place, service
from tests.test_later_pile_exits import EXIT, _placed, shared  # noqa: F401
from tests.test_later_pile_places import _activity, _client, _row, db, person  # noqa: F401
from tests.test_ask_pile_journeys import _asked, _withdraw

PLACED = "activity.ask.placed"


def _events(db, name: str, key: str) -> list[dict]:
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name=? AND subject_key=? ORDER BY rowid", (name, key))]


def _place_now(db, user: str, key: str) -> str:
    """Where the Activity read puts the ask now."""
    from plans import ask_place_read

    rows: list[dict] = [{"key": key, "kind": key.split(":", 1)[0], "detail": {}}]
    ask_place_read.annotate(db, user, rows, None)
    return str(rows[0]["place"])


# --- document replies --------------------------------------------------------------------------


def _two_threads(db, user: str) -> tuple[str, list[tuple[dict, dict]]]:
    """A document with two of the person's threads, each with one reply from its owner, oldest first."""
    from doc_feedback_helpers import add_comment, seed_document, seed_thread

    seed_thread(db, "doc-owner")
    db.execute("UPDATE threads SET user_id=? WHERE id='doc-owner'", (user,))
    artifact_id = seed_document(db, "doc-owner")
    threads = []
    for _ in range(2):
        root, _ = add_comment(db, artifact_id, author_kind="user", author="Person")
        reply, _ = add_comment(db, artifact_id, author_id="doc-owner", author="Owner", parent_id=root["id"])
        threads.append((root, reply))
    db.commit()
    assert ask_place.probe(db, user, f"doc:{artifact_id}").instance == threads[0][1]["id"]
    return artifact_id, threads


def _new_reply(db, artifact_id: str, root: dict) -> dict:
    from doc_feedback_helpers import add_comment

    reply, _ = add_comment(db, artifact_id, author_id="doc-owner", author="Owner", parent_id=root["id"],
                           body="One more point.")
    db.commit()
    return reply


def test_a_partial_read_keeps_a_set_aside_document_in_later(shared):
    from doceditor import comment_thread_views

    db, user = shared
    artifact_id, [(root, reply), (_, newer)] = _two_threads(db, user)
    key = f"doc:{artifact_id}"
    _placed(db, user, key)

    comment_thread_views.mark_viewed(user, artifact_id, root["id"], reply["id"])  # the oldest thread only

    assert _place_now(db, user, key) == "later"
    assert db.execute("SELECT ask_instance FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == newer["id"]
    assert _events(db, EXIT, key) == []
    carried = _events(db, PLACED, key)[-1]
    assert (carried["writer"], carried["person_place"], carried["ask_instance"]) == ("platform", "later", newer["id"])


def test_reading_a_thread_that_is_not_the_oldest_writes_nothing(shared):
    from doceditor import comment_thread_views

    db, user = shared
    artifact_id, [(_, reply), (newer_root, newer)] = _two_threads(db, user)
    key = f"doc:{artifact_id}"
    _placed(db, user, key)
    row_before = ask_place._row(db, user, key)
    placed_before = _events(db, PLACED, key)

    comment_thread_views.mark_viewed(user, artifact_id, newer_root["id"], newer["id"])  # the newer thread only

    assert ask_place._row(db, user, key) == row_before and row_before["ask_instance"] == reply["id"]
    assert _events(db, PLACED, key) == placed_before
    assert _events(db, EXIT, key) == []
    assert _place_now(db, user, key) == "later"


def test_a_document_read_through_leaves_once_and_a_new_reply_starts_a_new_ask(shared):
    from doceditor import comment_thread_views

    db, user = shared
    artifact_id, [(root, reply), (_, newer)] = _two_threads(db, user)
    key = f"doc:{artifact_id}"
    _placed(db, user, key)
    comment_thread_views.mark_viewed(user, artifact_id, root["id"], reply["id"])
    comment_thread_views.mark_documents_read(user, [(artifact_id, newer["id"])])

    [left] = _events(db, EXIT, key)
    assert (left["person_place"], left["how"], left["ask_instance"]) == ("later", "acted", newer["id"])
    assert db.execute("SELECT COUNT(*) FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == 0

    fresh = _new_reply(db, artifact_id, root)
    assert ask_place.probe(db, user, key).instance == fresh["id"]
    assert _place_now(db, user, key) == "today"
    assert len(_events(db, EXIT, key)) == 1


def test_a_failed_exit_write_never_fails_the_read_and_its_row_counts_as_none(shared, monkeypatch):
    from doceditor import comment_thread_views
    from plans import ask_place_events

    db, user = shared
    artifact_id, [(root, _), (_, newer)] = _two_threads(db, user)
    key = f"doc:{artifact_id}"
    _placed(db, user, key)

    record_left = ask_place_events.record_left

    def broken(*args, **kwargs):  # only the document's exit write fails
        if kwargs["ask_key"].startswith("doc:"):
            raise RuntimeError("disk full")
        return record_left(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ask_place_events, "record_left", broken)
        comment_thread_views.mark_documents_read(user, [(artifact_id, newer["id"])])  # does not raise
    assert ask_place.probe(db, user, key).open is False  # the read stands
    assert db.execute("SELECT COUNT(*) FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == 1
    assert _events(db, EXIT, key) == []

    fresh = _new_reply(db, artifact_id, root)
    assert _place_now(db, user, key) == "today"  # the leftover row is an earlier stretch's

    comment_thread_views.mark_documents_read(user, [(artifact_id, fresh["id"])])
    [left] = _events(db, EXIT, key)
    assert "person_place" not in left and left["ask_instance"] == fresh["id"]
    assert db.execute("SELECT COUNT(*) FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == 0


# --- reviews -----------------------------------------------------------------------------------


def _second_hold(db, plan_id: str, artifact_id: str) -> str:
    """A second open review on the same document, seeded as legacy duplicates are (below the one-ask rule)."""
    from plans import holds, user_ask

    second = service.add_node(plan_id, kind="task", title="Second review", acceptance_criteria="Reviewed", db=db)
    holds.place_hold(
        second.id, kind="blocked", reason_key="review", reason="Review it", owner_kind="user",
        owner_id=artifact_id, expected_revision=service._node_row(db, second.id)["revision"],
        actor_id="owner", provenance="test.legacy", db=db,
    )
    user_ask.attach(db, second.id, artifact_id, actor_id="owner", provenance="test.legacy")
    db.commit()
    return str(db.execute("SELECT id FROM plan_node_holds WHERE node_id=? AND cleared_at IS NULL",
                          (second.id,)).fetchone()["id"])


def test_a_review_holds_on_the_next_open_hold_and_leaves_once_with_the_last(db, person):
    plan_id, node_id, artifact_id, first = _asked(db)
    second = _second_hold(db, plan_id, artifact_id)
    key = f"review:{artifact_id}"
    assert ask_place.probe(db, person, key).instance == first
    _placed(db, person, key)

    _withdraw(db, plan_id, node_id, first)
    assert db.execute("SELECT ask_instance FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == second
    assert _place_now(db, person, key) == "later"
    assert _events(db, EXIT, key) == []
    assert _events(db, PLACED, key)[-1]["writer"] == "platform"

    second_node = db.execute("SELECT node_id FROM plan_node_holds WHERE id=?", (second,)).fetchone()[0]
    _withdraw(db, plan_id, second_node, second)
    [left] = _events(db, EXIT, key)
    assert (left["person_place"], left["ask_instance"], left["how"]) == ("later", second, "withdrawn")
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0


def test_answering_a_review_that_is_not_the_oldest_carries_nothing(db, person):
    plan_id, _, artifact_id, first = _asked(db)
    second = _second_hold(db, plan_id, artifact_id)
    key = f"review:{artifact_id}"
    _placed(db, person, key)
    placed_before = _events(db, PLACED, key)

    second_node = db.execute("SELECT node_id FROM plan_node_holds WHERE id=?", (second,)).fetchone()[0]
    _withdraw(db, plan_id, second_node, second)

    assert db.execute("SELECT ask_instance FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == first
    assert _events(db, PLACED, key) == placed_before
    assert _events(db, EXIT, key) == []
    assert _place_now(db, person, key) == "later"


def test_the_read_finds_every_placed_documents_instance_in_one_query_not_one_each(db, person, monkeypatch):
    from plans import ask_place_read

    keys = [f"review:{_asked(db, f'doc-{n}.md')[2]}" for n in range(3)]
    for key in keys:
        _placed(db, person, key)
    monkeypatch.setattr(ask_place_read, "probe", lambda *_a, **_k: pytest.fail("a per-row probe in the read"))
    rows = [{"key": key, "kind": "review", "detail": {}} for key in keys]
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        ask_place_read.annotate(db, person, rows, None)
    finally:
        db.set_trace_callback(None)

    assert [row["place"] for row in rows] == ["later"] * 3
    assert sum("plan_node_holds" in sql for sql in statements) == 1


def test_a_row_from_an_earlier_ask_leaves_with_no_sides_on_the_instance_that_left(db, person):
    plan_id, node_id, artifact_id, hold = _asked(db)
    key = f"review:{artifact_id}"
    # Left from an earlier ask on this document whose exit was lost.
    db.execute("INSERT INTO ask_places (user_id,ask_key,person_place,person_set_at,ask_instance)"
               " VALUES (?,?,'later','2026-12-01T00:00:00+00:00','earlier-hold')", (person, key))
    db.commit()
    assert _place_now(db, person, key) == "today"

    _withdraw(db, plan_id, node_id, hold)
    [left] = _events(db, EXIT, key)
    assert "person_place" not in left and left["ask_instance"] == hold
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0


# --- every side filled: nothing dropped --------------------------------------------------------


def _all_sides(db, user: str, key: str) -> None:
    ask_place.asker_due(db, user, key, due="2099-01-05", clear_due=False, asker_id="owner")
    db.execute("UPDATE ask_places SET lead_place='later', lead_until='2099-01-03', lead_id='lead-thread',"
               " lead_set_at='2026-12-18T10:00:00+00:00' WHERE ask_key=?", (key,))
    ask_place.person_move(db, user, key, "later", "2099-01-04")
    db.commit()


def _dropped(db) -> int:
    return db.execute("SELECT COALESCE(SUM(n),0) FROM outcome_event_counters WHERE counter='attribute_dropped'"
                      " AND event_name IN (?,?)", (PLACED, EXIT)).fetchone()[0]


def test_a_placed_event_with_every_side_filled_drops_nothing(db, person):
    from infra.ask_place_event_attributes import SIDE_COLUMNS

    _, _, artifact_id, hold = _asked(db)
    key = f"review:{artifact_id}"
    _all_sides(db, person, key)
    placed = _events(db, PLACED, key)[-1]
    assert set(SIDE_COLUMNS) | {"kind", "ask_instance", "time_zone", "writer", "at"} == set(placed)
    assert placed["ask_instance"] == hold and placed["time_zone"] == "UTC"
    assert _dropped(db) == 0


@pytest.mark.parametrize("kind", ["review", "task"])
def test_a_left_event_with_every_side_filled_drops_nothing(db, person, kind):
    from infra.ask_place_event_attributes import SIDE_COLUMNS
    from tests.test_later_pile_places import _add_user_task

    if kind == "review":
        plan_id, node_id, artifact_id, hold = _asked(db)
        key = f"review:{artifact_id}"
    else:
        plan = service.ensure_plan("thread", "owner", db=db)
        node_id = _add_user_task(db, plan.id)["node"]["id"]
        key = f"task:{node_id}"
    _all_sides(db, person, key)
    if kind == "review":
        _withdraw(db, plan_id, node_id, hold)
        only = {"ask_instance"}
    else:
        service.transition_node(node_id, "active", actor_id="owner", provenance="t", db=db)
        service.transition_node(node_id, "closed", actor_id="owner", provenance="t", db=db)
        only = {"agent_later"}
    [left] = _events(db, EXIT, key)
    common = {"kind", "time_zone", "left_at", "how", "by", "raised_at"}
    assert set(SIDE_COLUMNS) | common | only == set(left)
    assert _dropped(db) == 0


# --- only the person writes the person's side ---------------------------------------------------


@pytest.mark.parametrize("lead", [True, False])
def test_a_parent_deferral_never_sets_the_persons_side(db, person, monkeypatch, lead):
    from infra.conductor import set_scope_coordinator
    from parent_review.disposition import DEFER_UNTIL, dispose

    _, _, artifact_id, hold = _asked(db)
    db.execute("INSERT INTO threads (id,user_id,project_id,title,model,created_at,updated_at)"
               " VALUES ('parent','user','project','Parent','test/model','t','t')")
    db.commit()
    if lead:  # the parent ranks the ask's scope
        assert set_scope_coordinator("project", "parent", db=db)
        db.commit()
    key = f"review:{artifact_id}"
    dispose(artifact_id, DEFER_UNTIL, condition={"type": "deadline", "value": "2099-01-05T16:00:00+00:00"},
            hold_ids=[hold], actor_thread="parent", db=db)

    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    assert _events(db, PLACED, key) == []
    assert _row(_activity(_client(db, monkeypatch)), key)["place"] == "today"


def test_a_watch_expiry_raise_keeps_the_persons_later(db, person):
    from automation import watches
    from registry import attention
    from tests.test_ask_pile_journeys import _plan_op

    plan_id, node_id, artifact_id, _ = _asked(db)
    key = f"review:{artifact_id}"
    ask_place.person_move(db, person, key, "later", "2099-01-04")
    db.commit()
    # The asking agent moves its node to its own Later: the ask's attention reads deferred until a watch re-raises it.
    _plan_op(db, plan_id, "edit", {"node_id": node_id, "later": True, "reason": "Back after the audit"})
    db.commit()
    assert attention.get_attention_state("proposal.md", db=db) == "deferred"
    before = dict(db.execute("SELECT * FROM ask_places WHERE ask_key=?", (key,)).fetchone())

    watches._maybe_reraise({"integration": "workspace", "type": "document", "external_id": "proposal.md"}, db)

    assert dict(db.execute("SELECT * FROM ask_places WHERE ask_key=?", (key,)).fetchone()) == before


@pytest.mark.parametrize(("token_kind", "writes"), [("session", True), ("delegate", False)])
def test_the_persons_own_clear_defers_and_their_place_route_takes_it_back(db, person, monkeypatch, token_kind,
                                                                          writes):
    from api import attention as api_attention

    _, _, artifact_id, hold = _asked(db)
    key = f"review:{artifact_id}"
    client = _client(db, monkeypatch, token_kind)
    from functools import partial

    from registry import attention


    async def signed_in(_token):
        return {"id": "user", "token_kind": token_kind}

    monkeypatch.setattr(api_attention, "authenticate_async", signed_in)
    # The route's write runs on the test's store; what it passes (by_person included) is the route's own.
    monkeypatch.setattr(attention, "clear_attention", partial(attention.clear_attention, db=db))

    deferred = client.post("/api/attention/proposal.md/clear", json={
        "token": "t", "outcome": "defer", "hold_ids": [hold],
        "condition": {"type": "deadline", "value": "2099-01-05T16:00:00+00:00"},
    })
    assert deferred.status_code == 200, deferred.text
    row = db.execute("SELECT person_place, person_until FROM ask_places WHERE ask_key=?", (key,)).fetchone()
    assert (tuple(row) if row else None) == (("later", "2099-01-05") if writes else None)
    assert _row(_activity(client), key)["place"] == ("later" if writes else "today")
    if not writes:
        return
    # /clear has no un-defer outcome; the person takes it back where Activity shows it.
    back = client.post("/api/attention/places", json={"key": key, "place": None})
    assert back.status_code == 200, back.text
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    assert _row(_activity(client), key)["place"] == "today"
