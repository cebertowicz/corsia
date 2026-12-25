"""Setup shared by the tests of comments on a task or a decision."""

from __future__ import annotations

import asyncio
import json

from auth_fixtures import OWNER_USER
from doc_feedback_helpers import seed_thread
from infra.database import write_transaction
from infra.queries import insert_message
from plans import decision_writes, decisions, review_evidence, service
from plans.boundary import PlanActor

THREAD = "thread"
USER = {"id": OWNER_USER}
AGENT = PlanActor(THREAD, OWNER_USER, None)
PERSON = PlanActor(None, OWNER_USER, None, kind="user")
CONTENT = {
    "title": "Which bank to use", "context": "The lease needs one account.",
    "tradeoff": "A new account takes a week.", "recommendation": "A", "rationale": "It is open already.",
    "options": [{"id": "A", "label": "Keep the joint account", "detail": "Nothing to do."},
                {"id": "B", "label": "Open a new one", "detail": "Takes a week."}],
    "other_enabled": True,
}


def own_thread(db, thread_id: str = THREAD, user_id: str = OWNER_USER) -> str:
    seed_thread(db, thread_id)
    db.execute("UPDATE threads SET user_id=? WHERE id=?", (user_id, thread_id))
    db.commit()
    return thread_id


def add_task(db, title="Sign the lease", thread_id=THREAD, **fields) -> str:
    with write_transaction(db, scope="test_task") as conn:
        plan = service.ensure_plan("thread", thread_id, db=conn)
        return service.add_node(plan.id, kind=fields.pop("kind", "task"), title=title, acceptance_criteria="Signed",
                                assignee=fields.pop("assignee", "user"), actor_id=None, provenance="test",
                                db=conn, **fields).id


def close_task(db, node_id: str, state: str = "closed") -> None:
    with write_transaction(db, scope="test_close") as conn:
        if state == "closed":
            from plans.closure import close_node

            close_node(node_id, reason="Not needed", db=conn)
            return
        service.transition_node(node_id, "active", actor_id=None, provenance="test", db=conn)
        review_evidence.submit(node_id, evidence="They signed it.", expected_revision=None, actor_id=None,
                               provenance="test", db=conn)
        service.transition_node(node_id, "accepted", actor_id=None, provenance="test", verification_result="passed",
                                verified_by="test", db=conn)


def add_decision(db, thread_id=THREAD) -> dict:
    """One decision already raised to the person."""
    source = add_task(db, "Pay the deposit", thread_id, assignee=None)
    with write_transaction(db, scope="test_decision") as conn:
        plan = service.ensure_plan("thread", thread_id, db=conn)
        return decision_writes.create_raised(conn, plan.id, source, CONTENT, "test")["decision"]


def draft_decision(db) -> dict:
    source = add_task(db, "Pay the deposit", assignee=None)
    with write_transaction(db, scope="test_draft") as conn:
        plan = service.ensure_plan("thread", THREAD, db=conn)
        return decisions.draft(plan.id, source_node_id=source, mutation_id="draft-1", actor=AGENT, provenance="test",
                               db=conn, **CONTENT).result["decision"]


def item_comment(item, quote="the joint account", note="what happens to the card?", **changes) -> dict:
    return {"id": "key-1", "item": item, "from_off": 5, "to_off": 5 + len(quote), "quote": quote,
            "anchor_prefix": "Keep ", "anchor_suffix": "", "note": note, **changes}


def post(item, input_id="box-1", thread_id=THREAD, effort=None, **changes) -> dict:
    from api.chat_comment_views import PostRequest, post_chat_comment

    body = PostRequest(input_id=input_id, comment=item_comment(item, **changes), reasoning_effort=effort)
    return asyncio.run(post_chat_comment(thread_id, body, user=USER))


def stored(db, input_id="box-1") -> dict:
    row = db.execute("SELECT metadata FROM messages WHERE id=?", (input_id,)).fetchone()
    return json.loads(row[0])["reply_context"]


def deliver(db, input_id="box-1") -> str:
    """Put the input in the transcript, as a Turn taking it does; returns its first comment's id."""
    seq = db.execute("SELECT next_message_seq FROM threads WHERE id=?", (THREAD,)).fetchone()[0]
    db.execute("INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
               "VALUES (?,?,0,'m','completed','2026-01-02','test')", (f"turn-{input_id}", THREAD))
    db.execute("UPDATE messages SET delivery_state='delivered', seq=?, active_turn_id=? WHERE id=?",
               (seq, f"turn-{input_id}", input_id))
    db.execute("UPDATE threads SET next_message_seq=? WHERE id=?", (seq + 1, THREAD))
    db.commit()
    return stored(db, input_id)["comments"][0]["cid"]


def answer(db, text: str, message_id="answer", at="2099-01-02T00:00:00") -> str:
    """An agent update, saved with its place in the update index as ``post_update`` saves one."""
    from infra import thread_updates

    with write_transaction(db, scope="test_answer") as conn:
        insert_message(THREAD, "assistant", text, {"turn_unbound_reason": "legacy_import", "for_user": True},
                       msg_id=message_id, db=conn, created_at=at)
        thread_updates.record_marked(conn, thread_id=THREAD, message_id=message_id, node_id=None, created_at=at)
    return message_id


def activity(db) -> dict:
    from api.attention import _queue_response

    db.commit()
    return _queue_response(OWNER_USER, None, "activity")
