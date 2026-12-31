"""Longer histories before an accept, played on the real paths.

Each case is a scenario that can be built with real calls: a document, suggestions
through the real comment tool (or, where the agent's tool refuses and the page has
no such check, through the page's own create), decisions through the real routes
(accept, accept all, decide, reopen, move, the suggestion-history undo and redo,
the positions request), files written from outside through an ordinary file call,
and failures injected at the one named function ``doceditor.comment_actions.
record_decision``.

For each case: what it is about, what would make it come out right under the rule
(a replacement or deletion is right when it changes exactly the characters it was
made on, or is refused when those characters are gone; an insertion is right when
it lands after its own quoted words and after older accepted insertions on the
same quoted words that still stand), and what dev does today. Where today is
wrong, the test is a strict expected failure.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401 (fixture)
from test_accept_one_after_another import (
    _document, _expect, _page_listing, _route_accept, _tool_accept, _wrong_reason)
from test_doc_accept_all_open import _accept_all
from tools.artifacts import ArtifactRegisterTool
from tools.documents import DocCommentCreateTool, DocCommentUpdateTool


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _decisions(*ids):
    from doceditor import comments as store
    return tuple(store.get_comment(i)["decision"] for i in ids)


def _route_reject(integration_client, comment_id):
    return integration_client.post(
        f"/api/comments/{comment_id}/decision?token={_OWNER}", json={"decision": "reject"})


async def _person_replace(integration_client, moved, artifact_id, quote, replacement):
    """The page's own create: a replacement at exact offsets.

    The agent's tool refuses a suggestion that overlaps an open one; the page's
    create has no such check, so an overlapping suggestion is made this way.
    """
    text = moved.read_text(encoding="utf-8")
    at = text.index(quote)
    response = integration_client.post(
        f"/api/artifacts/{artifact_id}/comments?token={_OWNER}",
        json={"body": "Review pass.", "replacement": replacement, "anchor_text": quote,
              "from_off": at, "to_off": at + len(quote), "delivery_policy": "document-held"})
    if response.status_code not in (200, 201):
        pytest.fail(f"the page's create was refused: {response.status_code} {response.text[:200]}")
    return response.json()["comment"]


async def _positions(integration_client, artifact_id, updates):
    response = integration_client.post(
        f"/api/artifacts/{artifact_id}/comments/positions?token={_OWNER}",
        json={"updates": updates})
    if response.status_code != 200:
        pytest.fail(f"the positions request was refused: {response.status_code} {response.text[:200]}")


# --- 1. bytes restored from outside ---------------------------------------------
# About: suggestions are accepted, then the bytes around the target come back from
# outside through ordinary file calls, then the target is accepted. Right and today
# both give "H x Z !": the target replaces exactly its quote characters, which still
# stand where the quote put them.

RESTORED_TEXT = "H x x !"


async def _restored_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, RESTORED_TEXT, [])
    first = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x ", near="H", replacement="")
    if first.startswith("Error"):
        pytest.fail(f"setup create failed: {first}")
    first = json.loads(first)["comment"]
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="x", near="!", replacement="Z")
    if target.startswith("Error"):
        pytest.fail(f"setup create failed: {target}")
    target = json.loads(target)["comment"]
    if await _tool_accept(owner, first["id"]) is None:
        pytest.fail("the first accept was refused")
    inserted = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="x", near="H", replacement=" x",
                                                    insert_after=True)
    if inserted.startswith("Error"):
        pytest.fail(f"setup create failed: {inserted}")
    inserted = json.loads(inserted)["comment"]
    if await _tool_accept(owner, inserted["id"]) is None:
        pytest.fail("the insertion accept was refused")
    question = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="!", replacement="?", insert_after=True)
    if question.startswith("Error"):
        pytest.fail(f"setup create failed: {question}")
    question = json.loads(question)["comment"]
    if await _tool_accept(owner, question["id"]) is None:
        pytest.fail("the question accept was refused")
    # The bytes come back from outside, one ordinary file call at a time.
    for start, end, addition in ((3, 5, ""), (2, 2, "x "), (7, 8, "")):
        current = moved.read_text(encoding="utf-8")
        moved.write_text(current[:start] + addition + current[end:], encoding="utf-8")
    return moved, owner, (first, inserted, question, target)


RESTORED_RIGHT = ("H x Z !", ("accepted", "accepted", "accepted", "accepted"))


async def test_restored_bytes_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _restored_setup(integration_client, doc)
    if await _tool_accept(owner, created[3]["id"]) is None:
        pytest.fail("the target accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != RESTORED_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == RESTORED_RIGHT


async def test_restored_bytes_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _restored_setup(integration_client, doc)
    response = _accept_all(integration_client, created[3]["artifact_id"])
    assert response.status_code == 200, response.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != RESTORED_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == RESTORED_RIGHT


# --- 2. the bytes come back through the history route's undo ---------------------
# About: two accepts, then the last one undone and the first undone through the
# suggestion-history route, then the target accepted. Right and today both give
# "H x Z !".

async def test_undo_through_history_then_accept_the_target(integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, "H x x !", [])
    first = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x ", near="H", replacement="")
    first = json.loads(first)["comment"]
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", near="!", replacement="Z")
    target = json.loads(target)["comment"]
    first_accept = await DocCommentUpdateTool().execute(
        comment_id=first["id"], decision="accept", _thread_id=owner)
    if first_accept.startswith("Error"):
        pytest.fail(f"the first accept was refused: {first_accept}")
    first_event = json.loads(first_accept)["comment"]["decision_event_id"]
    inserted = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="x", near="H", replacement=" x",
                                                    insert_after=True)
    inserted = json.loads(inserted)["comment"]
    inserted_accept = await DocCommentUpdateTool().execute(
        comment_id=inserted["id"], decision="accept", _thread_id=owner)
    if inserted_accept.startswith("Error"):
        pytest.fail(f"the insertion accept was refused: {inserted_accept}")
    assert moved.read_text(encoding="utf-8") == "H x x !"
    url = f"/api/artifacts/{first['artifact_id']}/suggestions/history?token={_OWNER}"
    insert_event = json.loads(inserted_accept)["comment"]["decision_event_id"]
    undone = integration_client.post(url, json={
        "event_id": insert_event, "ids": [inserted["id"]], "direction": "undo",
        "expected_sha256": digest("H x x !"), "text": "H x !"})
    if undone.status_code != 200:
        pytest.fail(f"the undo was refused: {undone.status_code} {undone.text[:200]}")
    assert moved.read_text(encoding="utf-8") == "H x !"
    # Undo the first accept too, so both decisions are open again.
    undone_first = integration_client.post(url, json={
        "event_id": first_event, "ids": [first["id"]], "direction": "undo",
        "expected_sha256": digest("H x !"), "text": "H x x !"})
    if undone_first.status_code != 200:
        pytest.fail(f"the first undo was refused: {undone_first.status_code} {undone_first.text[:200]}")
    assert moved.read_text(encoding="utf-8") == "H x x !"
    if await _tool_accept(owner, target["id"]) is None:
        pytest.fail("the target accept was refused")
    assert moved.read_text(encoding="utf-8") == "H x Z !"
    assert _decisions(target["id"]) == ("accepted",)


# --- 3. undo and redo of one decision, one at a time and through Accept all ------
# About: the suggestion-history route restores the bytes and the recorded decision
# in both directions. Right and today both restore.

HISTORY_TEXT = "H hello world!"


async def _history_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, HISTORY_TEXT, [])
    specs = [{"quote": "hello", "replacement": "hi"}, {"quote": "world", "replacement": "there"}]
    made = []
    for spec in specs:
        result = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner, **spec)
        if result.startswith("Error"):
            pytest.fail(f"setup create failed: {result}")
        made.append(json.loads(result)["comment"])
    return moved, owner, made


async def test_undo_and_redo_restore_bytes_and_decision(integration_client, doc, _registrable_roots):
    moved, owner, made = await _history_setup(integration_client, doc)
    if await _tool_accept(owner, made[0]["id"]) is None:
        pytest.fail("the first accept was refused")
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    second = _route_accept(integration_client, made[1]["id"])
    assert second.status_code == 200, second.text
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    event = second.json()["comment"]["decision_event_id"]
    url = f"/api/artifacts/{made[0]['artifact_id']}/suggestions/history?token={_OWNER}"
    undone = integration_client.post(url, json={
        "event_id": event, "ids": [made[1]["id"]], "direction": "undo",
        "expected_sha256": digest("H hi there!"), "text": "H hi world!"})
    assert undone.status_code == 200, undone.text
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    assert _decisions(made[1]["id"]) == (None,)
    redone = integration_client.post(url, json={
        "event_id": event, "ids": [made[1]["id"]], "direction": "redo",
        "expected_sha256": digest("H hi world!"), "text": "H hi there!"})
    assert redone.status_code == 200, redone.text
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    assert _decisions(made[1]["id"]) == ("accepted",)


async def test_undo_and_redo_after_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, made = await _history_setup(integration_client, doc)
    if await _tool_accept(owner, made[0]["id"]) is None:
        pytest.fail("the first accept was refused")
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    batch = _accept_all(integration_client, made[0]["artifact_id"])
    assert batch.status_code == 200, batch.text
    assert batch.json()["accepted"] == [made[1]["id"]]
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    event = batch.json()["decision_event_id"]
    url = f"/api/artifacts/{made[0]['artifact_id']}/suggestions/history?token={_OWNER}"
    undone = integration_client.post(url, json={
        "event_id": event, "ids": [made[1]["id"]], "direction": "undo",
        "expected_sha256": digest("H hi there!"), "text": "H hi world!"})
    assert undone.status_code == 200, undone.text
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    assert _decisions(made[1]["id"]) == (None,)
    redone = integration_client.post(url, json={
        "event_id": event, "ids": [made[1]["id"]], "direction": "redo",
        "expected_sha256": digest("H hi world!"), "text": "H hi there!"})
    assert redone.status_code == 200, redone.text
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    assert _decisions(made[1]["id"]) == ("accepted",)


# --- 4. moved by hand, rejected, re-opened, accepted ------------------------------
# About: a suggestion is moved to a new place by hand through the page's patch,
# rejected, other suggestions go in around it, it is re-opened, and then accepted
# at its new place. Right and today both give "H Z !  x !".

MOVED_TEXT = "H x x !?"


async def _moved_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, MOVED_TEXT, [])
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="x", near="H", replacement="Z")
    if target.startswith("Error"):
        pytest.fail(f"setup create failed: {target}")
    target = json.loads(target)["comment"]
    question = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="?", replacement="")
    if question.startswith("Error"):
        pytest.fail(f"setup create failed: {question}")
    question = json.loads(question)["comment"]
    if await _tool_accept(owner, question["id"]) is None:
        pytest.fail("the question accept was refused")
    # Move the target by hand to the second x, through the page's patch.
    patch = integration_client.patch(f"/api/comments/{target['id']}?token={_OWNER}",
                                     json={"from_off": 4, "to_off": 5, "anchor_text": "x",
                                           "delivery_policy": "document-held"})
    if patch.status_code != 200:
        pytest.fail(f"the move was refused: {patch.status_code} {patch.text[:200]}")
    reject = _route_reject(integration_client, target["id"])
    if reject.status_code != 200:
        pytest.fail(f"the reject was refused: {reject.status_code} {reject.text[:200]}")
    first = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x ", near="H", replacement="")
    first = json.loads(first)["comment"]
    if await _tool_accept(owner, first["id"]) is None:
        pytest.fail("the first accept was refused")
    spaced = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="x", near="H", replacement=" ! ",
                                                  insert_after=True)
    if spaced.startswith("Error"):
        pytest.fail(f"setup create failed: {spaced}")
    spaced = json.loads(spaced)["comment"]
    inserted = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="x", near="H", replacement=" x",
                                                    insert_after=True)
    if inserted.startswith("Error"):
        pytest.fail(f"setup create failed: {inserted}")
    inserted = json.loads(inserted)["comment"]
    if await _tool_accept(owner, inserted["id"]) is None:
        pytest.fail("the insertion accept was refused")
    reopen = integration_client.patch(f"/api/comments/{target['id']}?token={_OWNER}",
                                      json={"resolved": False, "delivery_policy": "document-held"})
    if reopen.status_code != 200:
        pytest.fail(f"the re-open was refused: {reopen.status_code} {reopen.text[:200]}")
    if await _tool_accept(owner, spaced["id"]) is None:
        pytest.fail("the spaced accept was refused")
    return moved, owner, (first, inserted, spaced, target)


MOVED_RIGHT = ("H Z !  x !", ("accepted", "accepted", "accepted", "accepted"))


async def test_moved_by_hand_then_accepted(integration_client, doc, _registrable_roots):
    moved, owner, created = await _moved_setup(integration_client, doc)
    if await _tool_accept(owner, created[3]["id"]) is None:
        pytest.fail("the target accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != MOVED_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == MOVED_RIGHT


async def test_moved_by_hand_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _moved_setup(integration_client, doc)
    response = _accept_all(integration_client, created[3]["artifact_id"])
    assert response.status_code == 200, response.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != MOVED_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == MOVED_RIGHT


# --- 5. the older insertion was deleted, equal text stands there ------------------
# About: an older insertion on the same quote goes in, then a second suggestion deletes
# exactly the text it inserted. The document's own " amber" still stands beside the
# quote. A later insertion on the same quote takes that text for the older insertion
# and lands after it instead of after its own quote. Today: "x amber blue!", recorded
# as accepted. Right: "x blue amber!".

LEFT_TEXT = "x amber!"
LEFT_RIGHT = ("x blue amber!", ("accepted", "accepted", "accepted"))
LEFT_TODAY = ("x amber blue!", ("accepted", "accepted", "accepted"))


async def _left_setup(integration_client, doc):
    moved, owner, (older, later) = await _document(integration_client, doc, LEFT_TEXT, [
        {"quote": "x", "replacement": " amber", "insert_after": True},
        {"quote": "x", "replacement": " blue", "insert_after": True}])
    if await _tool_accept(owner, older["id"]) is None:
        pytest.fail("the older accept was refused")
    # The first " amber" is the inserted one; the page's create takes exact offsets.
    deletion = await _person_replace(integration_client, moved, older["artifact_id"], " amber", "")
    if deletion["from_off"] != 1 or await _tool_accept(owner, deletion["id"]) is None:
        pytest.fail("the inserted text was not deleted")
    if moved.read_text(encoding="utf-8") != LEFT_TEXT:
        pytest.fail("the setup did not reach the expected text")
    return moved, owner, (older, deletion, later)


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "the later insertion lands after equal text it wasn't made on instead of after its own quote"))
async def test_deleted_insertion_then_accept(integration_client, doc, _registrable_roots, listed):
    moved, owner, created = await _left_setup(integration_client, doc)
    if listed:
        _page_listing(integration_client, created[2]["artifact_id"])
    # Not judged here: the outcome below says whether it went in, and where.
    _route_accept(integration_client, created[2]["id"])
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    _expect(result, LEFT_RIGHT, LEFT_TODAY)


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "the batch lands the later insertion after equal text it wasn't made on instead of after its own quote"))
async def test_deleted_insertion_then_accept_all(integration_client, doc, _registrable_roots, listed):
    moved, owner, created = await _left_setup(integration_client, doc)
    if listed:
        _page_listing(integration_client, created[2]["artifact_id"])
    response = _accept_all(integration_client, created[2]["artifact_id"])
    if response.status_code != 200:
        pytest.fail(f"the batch was refused: {response.status_code} {response.text[:200]}")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    _expect(result, LEFT_RIGHT, LEFT_TODAY)


# --- 6. two older insertions, then an unrelated deletion, then the later one ------
# About: two insertions go in after the second x. A deletion then takes away that x and
# the words before it, so the two insertions stand right after the first x. A later
# insertion made on the first x lands directly after it: the two older ones were made
# on other words. Right and today both give "H x blue amber green!".

UNRELATED_TEXT = "H x + x!"
UNRELATED_RIGHT = ("H x blue amber green!", ("accepted", "accepted", "accepted", "accepted"))


async def _unrelated_setup(integration_client, doc, near="H"):
    moved, owner, created = await _document(integration_client, doc, UNRELATED_TEXT, [])
    amber = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                quote="x", near="!", replacement=" amber",
                                                insert_after=True)
    green = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                quote="x", near="!", replacement=" green",
                                                insert_after=True)
    if amber.startswith("Error") or green.startswith("Error"):
        pytest.fail(f"setup create failed: {amber}{green}")
    amber, green = json.loads(amber)["comment"], json.loads(green)["comment"]
    if await _tool_accept(owner, amber["id"]) is None:
        pytest.fail("the amber accept was refused")
    if await _tool_accept(owner, green["id"]) is None:
        pytest.fail("the green accept was refused")
    later = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                quote="x", near=near, replacement=" blue",
                                                insert_after=True)
    if later.startswith("Error"):
        pytest.fail(f"setup create failed: {later}")
    later = json.loads(later)["comment"]
    if later["from_off"] != (2 if near == "H" else 6):
        pytest.fail("the later insertion was not stored after the intended x")
    # The page's create, because the agent's tool refuses a suggestion that overlaps an
    # open one, and this one does when the later insertion is on the second x.
    middle = await _person_replace(integration_client, moved, later["artifact_id"], " + x", "")
    if await _tool_accept(owner, middle["id"]) is None:
        pytest.fail("the middle accept was refused")
    if moved.read_text(encoding="utf-8") != "H x amber green!":
        pytest.fail("the setup did not reach the expected text")
    return moved, owner, (amber, green, middle, later)


async def test_two_older_insertions_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _unrelated_setup(integration_client, doc)
    if await _tool_accept(owner, created[3]["id"]) is None:
        pytest.fail("the later accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != UNRELATED_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == UNRELATED_RIGHT


async def test_two_older_insertions_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _unrelated_setup(integration_client, doc)
    response = _accept_all(integration_client, created[3]["artifact_id"])
    assert response.status_code == 200, response.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != UNRELATED_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == UNRELATED_RIGHT


# --- 6b. the words an insertion follows were deleted -------------------------------
# About: the same steps, with the later insertion made on the second x, which the
# deletion takes away. Right: refused, because its own quoted words are gone. Today it
# lands after the first x, which it was never made on, and is recorded as accepted.

GONE_RIGHT = ("H x amber green!", ("accepted", "accepted", "accepted", None))
GONE_TODAY = ("H x blue amber green!", ("accepted", "accepted", "accepted", "accepted"))


async def _gone_setup(integration_client, doc):
    return await _unrelated_setup(integration_client, doc, near="!")


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "an insertion whose quoted words were deleted lands after another copy of them"))
async def test_insertion_whose_words_were_deleted_then_accept(integration_client, doc, _registrable_roots, listed):
    moved, owner, created = await _gone_setup(integration_client, doc)
    if listed:
        _page_listing(integration_client, created[3]["artifact_id"])
    # Not judged here: the outcome below says whether it went in, and where.
    _route_accept(integration_client, created[3]["id"])
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    _expect(result, GONE_RIGHT, GONE_TODAY)


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "Accept all lands an insertion whose quoted words were deleted after another copy of them"))
async def test_insertion_whose_words_were_deleted_then_accept_all(integration_client, doc, _registrable_roots, listed):
    moved, owner, created = await _gone_setup(integration_client, doc)
    if listed:
        _page_listing(integration_client, created[3]["artifact_id"])
    response = _accept_all(integration_client, created[3]["artifact_id"])
    if response.status_code != 200:
        pytest.fail(f"the batch was refused: {response.status_code} {response.text[:200]}")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    _expect(result, GONE_RIGHT, GONE_TODAY)


# --- 7. a decision that could not be recorded ------------------------------------
# About: the accept applies the edit but the decision write fails, injected at the
# one named function ``doceditor.comment_actions.record_decision``. The bytes are
# in and the suggestion stays open; a further step — an insertion overlapping
# the open suggestion — is refused by the agent's tool, and the page's create has
# no insertion, so the case stops there; the retry records the first
# decision.

async def test_failed_decision_write_leaves_the_suggestion_open(
        integration_client, doc, _registrable_roots, monkeypatch):
    from doceditor import comment_actions

    moved, owner, created = await _document(integration_client, doc, "H x x !", [])
    first = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x ", near="H", replacement="")
    first = json.loads(first)["comment"]
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", near="!", replacement="Z")
    target = json.loads(target)["comment"]

    def boom(*args, **kwargs):
        raise sqlite3.DatabaseError("the disk is full")

    real_record = comment_actions.record_decision
    monkeypatch.setattr(comment_actions, "record_decision", boom)
    failed = await DocCommentUpdateTool().execute(
        comment_id=first["id"], decision="accept", _thread_id=owner)
    assert failed.startswith("Error"), failed
    # The edit is in the file; the decision was not recorded.
    assert moved.read_text(encoding="utf-8") == "H x !"
    assert _decisions(first["id"]) == (None,)
    # A further insertion would overlap the open suggestion;
    # the agent's tool refuses it, and the page's create makes no insertions.
    overlapping = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                       quote="x", near="H", replacement=" x",
                                                       insert_after=True)
    assert "overlaps an open suggestion" in overlapping, overlapping
    monkeypatch.setattr(comment_actions, "record_decision", real_record)
    again = await DocCommentUpdateTool().execute(
        comment_id=first["id"], decision="accept", _thread_id=owner)
    assert not again.startswith("Error"), again
    assert _decisions(first["id"]) == ("accepted",)


async def test_failed_decision_write_under_accept_all_does_not_reach_the_batch_writer(
        integration_client, doc, _registrable_roots, monkeypatch):
    """The injected failure names the one-suggestion decision writer.

    Accept all records its decisions through its own batch writer, so the failure
    never reaches it: the batch accepts, the bytes are in, and the decision is
    recorded.
    """
    from doceditor import comment_actions

    moved, owner, created = await _document(integration_client, doc, "H x x !", [])
    first = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x ", near="H", replacement="")
    first = json.loads(first)["comment"]

    def boom(*args, **kwargs):
        raise sqlite3.DatabaseError("the disk is full")

    monkeypatch.setattr(comment_actions, "record_decision", boom)
    batch = _accept_all(integration_client, first["artifact_id"])
    assert batch.status_code == 200, batch.text
    assert batch.json()["accepted"] == [first["id"]]
    assert moved.read_text(encoding="utf-8") == "H x !"
    assert _decisions(first["id"]) == ("accepted",)


# --- 8. the server stops after writing the file -----------------------------------
# About: a deletion and a replacement of the same x, with another x beside it. The
# deletion's accept writes the file and then the process dies before the decision
# is recorded — injected as a crash the tool lets through. On the next accept the
# target's own quote characters are gone and it lands on the other copy instead.
# Today: "H Z countingtail!", recorded as accepted. Right: refused, because its
# characters are gone. Accept all takes the deletion again and removes the other x too.

STOPPED_RIGHT = ("H x countingtail!", (None, None))
STOPPED_TODAY = ("H Z countingtail!", (None, "accepted"))
STOPPED_ALL_TODAY = ("H  countingtail!", ("accepted", None))


async def _stopped_setup(integration_client, doc, monkeypatch):
    from doceditor import comment_actions

    moved, owner, created = await _document(integration_client, doc, "H xx countingtail!", [])
    first = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", near="H", replacement="")
    first = json.loads(first)["comment"]
    # Both suggestions are on the first x; the agent's tool refuses the overlap, so the
    # second is made through the page's create.
    target = await _person_replace(integration_client, moved, first["artifact_id"], "x", "Z")
    if first["from_off"] != 2 or target["from_off"] != 2:
        pytest.fail("the two suggestions were not both stored on the first x")

    def crash(*args, **kwargs):
        raise RuntimeError("the process died")

    real_record = comment_actions.record_decision
    monkeypatch.setattr(comment_actions, "record_decision", crash)
    with pytest.raises(RuntimeError):
        await DocCommentUpdateTool().execute(
            comment_id=first["id"], decision="accept", _thread_id=owner)
    monkeypatch.setattr(comment_actions, "record_decision", real_record)
    if moved.read_text(encoding="utf-8") != "H x countingtail!":
        pytest.fail("the crashed accept left a different file")
    if _decisions(first["id"], target["id"]) != (None, None):
        pytest.fail("the crashed accept recorded a decision")
    return moved, owner, (first, target)


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "the target lands on the other copy although its own quote characters are gone"))
async def test_stopped_server_then_the_target_lands_on_the_wrong_copy(
        integration_client, doc, _registrable_roots, monkeypatch):
    moved, owner, created = await _stopped_setup(integration_client, doc, monkeypatch)
    # Right is that the accept is refused, because the target's own quote
    # characters are gone; a refusal therefore lands the result on right, not on
    # a failure here.
    await _tool_accept(owner, created[1]["id"])
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != STOPPED_RIGHT and result != STOPPED_TODAY:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == STOPPED_RIGHT


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "Accept all deletes the other copy, because the deletion already in the file was not recorded"))
async def test_stopped_server_then_accept_all_deletes_the_other_copy(
        integration_client, doc, _registrable_roots, monkeypatch):
    moved, owner, created = await _stopped_setup(integration_client, doc, monkeypatch)
    response = _accept_all(integration_client, created[1]["artifact_id"])
    if response.status_code != 200:
        pytest.fail(f"the batch was refused: {response.status_code} {response.text[:200]}")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    _expect(result, STOPPED_RIGHT, STOPPED_ALL_TODAY)


# --- 9. its words became whole again ----------------------------------------------
# About: an insertion goes in, its text is deleted again, and the replacement made
# before the insertion is accepted on the words that came back. Right and today
# both give "H Z !". The overlapping replacement is made through the page's create.

async def _whole_again_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, "H ab !", [])
    inserted = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="a", replacement="X", insert_after=True)
    if inserted.startswith("Error"):
        pytest.fail(f"setup create failed: {inserted}")
    inserted = json.loads(inserted)["comment"]
    target = await _person_replace(integration_client, moved, inserted["artifact_id"], "ab", "Z")
    if await _tool_accept(owner, inserted["id"]) is None:
        pytest.fail("the insertion accept was refused")
    assert moved.read_text(encoding="utf-8") == "H aXb !"
    deletion = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="X", replacement="")
    if deletion.startswith("Error"):
        pytest.fail(f"setup create failed: {deletion}")
    deletion = json.loads(deletion)["comment"]
    if await _tool_accept(owner, deletion["id"]) is None:
        pytest.fail("the deletion accept was refused")
    assert moved.read_text(encoding="utf-8") == "H ab !"
    return moved, owner, (inserted, deletion, target)


WHOLE_AGAIN_RIGHT = ("H Z !", ("accepted", "accepted", "accepted"))


async def test_whole_again_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _whole_again_setup(integration_client, doc)
    accepted = _route_accept(integration_client, created[2]["id"])
    assert accepted.status_code == 200, accepted.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != WHOLE_AGAIN_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == WHOLE_AGAIN_RIGHT


async def test_whole_again_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _whole_again_setup(integration_client, doc)
    response = _accept_all(integration_client, created[2]["artifact_id"])
    assert response.status_code == 200, response.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != WHOLE_AGAIN_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == WHOLE_AGAIN_RIGHT


# --- 11. a stale suggestion against a valid-looking one ------------------------------
# About: a suggestion is made on the words "cat"; a longer replacement then merges
# them into "bobcat"; another suggestion is made on the "cat" now inside "bobcat".
# The first suggestion's own characters are gone, so it is refused — right and
# today both refuse. The overlapping replacement is made through the page's create.

async def _stale_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, "H bob cat.", [])
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="cat", replacement="dog")
    if target.startswith("Error"):
        pytest.fail(f"setup create failed: {target}")
    target = json.loads(target)["comment"]
    merge = await _person_replace(integration_client, moved, target["artifact_id"], "bob cat.", "bobcat")
    if await _tool_accept(owner, merge["id"]) is None:
        pytest.fail("the merge accept was refused")
    assert moved.read_text(encoding="utf-8") == "H bobcat"
    # The agent's tool refuses the suggestion on the "cat" inside "bobcat" (it
    # overlaps the accepted merge's characters), so it is made through the page's
    # create, which has no such check.
    inside = await _person_replace(integration_client, moved, target["artifact_id"], "cat", "CAT")
    return moved, owner, (merge, target, inside)


STALE_RIGHT = ("H bobcat", ("accepted", None))


async def test_stale_suggestion_is_refused(integration_client, doc, _registrable_roots):
    moved, owner, created = await _stale_setup(integration_client, doc)
    refused = await DocCommentUpdateTool().execute(
        comment_id=created[1]["id"], decision="accept", _thread_id=owner)
    assert refused.startswith("Error"), refused
    result = (moved.read_text(encoding="utf-8"), _decisions(created[0]["id"], created[1]["id"]))
    if result != STALE_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == STALE_RIGHT


async def test_stale_suggestion_is_skipped_by_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _stale_setup(integration_client, doc)
    merge, target, inside = created
    response = _accept_all(integration_client, target["artifact_id"])
    assert response.status_code == 200, response.text
    body = response.json()
    # The suggestion on the "cat" inside "bobcat" is valid and goes in; the stale
    # target is skipped with the reason that its text is no longer in the document.
    assert body["accepted"] == [inside["id"]], body["accepted"]
    assert [item["id"] for item in body["skipped"]] == [target["id"]]
    assert "no longer in the document" in body["skipped"][0]["reason"], body["skipped"]
    assert moved.read_text(encoding="utf-8") == "H bobCAT"
    assert _decisions(merge["id"], target["id"]) == ("accepted", None)
    assert _decisions(inside["id"]) == ("accepted",)


# --- 12. rejected, re-opened on a copy ----------------------------------------------
# About: the target is rejected, the first x is deleted, two insertions go in around
# the rest, the target is re-opened, and then accepted. Through the agent's tool it
# lands right, "H Z !  x !". After one listing before its accept — a listing a page
# that is open sends — it lands on the wrong copy and is recorded as accepted, one
# at a time and by Accept all; so does a listing after every step.

REOPENED_TEXT = "H x x !"
REOPENED_RIGHT = ("H Z !  x !", ("accepted", "accepted", "accepted", "accepted"))
REOPENED_TODAY = ("H x !  Z !", ("accepted", "accepted", "accepted", "accepted"))


async def _reopened_setup(integration_client, doc, listing="none"):
    moved, owner, created = await _document(integration_client, doc, REOPENED_TEXT, [])
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="x", near="!", replacement="Z")
    if target.startswith("Error"):
        pytest.fail(f"setup create failed: {target}")
    target = json.loads(target)["comment"]
    artifact_id = target["artifact_id"]
    reject = _route_reject(integration_client, target["id"])
    if reject.status_code != 200:
        pytest.fail(f"the reject was refused: {reject.text[:200]}")
    first = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x ", near="H", replacement="")
    first = json.loads(first)["comment"]
    if await _tool_accept(owner, first["id"]) is None:
        pytest.fail("the first accept was refused")
    if listing == "every":
        _page_listing(integration_client, artifact_id)
    spaced = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="x", replacement=" ! ", insert_after=True)
    if spaced.startswith("Error"):
        pytest.fail(f"setup create failed: {spaced}")
    spaced = json.loads(spaced)["comment"]
    if listing == "every":
        _page_listing(integration_client, artifact_id)
    inserted = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote="x", replacement=" x", insert_after=True)
    if inserted.startswith("Error"):
        pytest.fail(f"setup create failed: {inserted}")
    inserted = json.loads(inserted)["comment"]
    if await _tool_accept(owner, inserted["id"]) is None:
        pytest.fail("the insertion accept was refused")
    if listing == "every":
        _page_listing(integration_client, artifact_id)
    reopen = integration_client.patch(f"/api/comments/{target['id']}?token={_OWNER}",
                                      json={"resolved": False, "delivery_policy": "document-held"})
    if reopen.status_code != 200:
        pytest.fail(f"the re-open was refused: {reopen.text[:200]}")
    if listing == "every":
        _page_listing(integration_client, artifact_id)
    if await _tool_accept(owner, spaced["id"]) is None:
        pytest.fail("the spaced accept was refused")
    if listing == "every":
        _page_listing(integration_client, artifact_id)
    return moved, owner, (first, inserted, spaced, target), artifact_id


async def test_reopened_accepted_through_the_tool_lands_right(integration_client, doc, _registrable_roots):
    moved, owner, created, artifact_id = await _reopened_setup(integration_client, doc)
    if await _tool_accept(owner, created[3]["id"]) is None:
        pytest.fail("the target accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != REOPENED_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == REOPENED_RIGHT


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "after one listing the re-opened suggestion lands on the wrong copy and is recorded as accepted"))
async def test_reopened_after_a_listing_lands_on_the_wrong_copy(integration_client, doc, _registrable_roots):
    moved, owner, created, artifact_id = await _reopened_setup(integration_client, doc, listing="before")
    _page_listing(integration_client, artifact_id)
    accepted = _route_accept(integration_client, created[3]["id"])
    if accepted.status_code != 200:
        pytest.fail(f"the accept was refused: {accepted.status_code} {accepted.text[:200]}")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != REOPENED_RIGHT and result != REOPENED_TODAY:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == REOPENED_RIGHT


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "after one listing Accept all lands the re-opened suggestion on the wrong copy and records it as accepted"))
async def test_reopened_after_a_listing_accept_all_lands_on_the_wrong_copy(
        integration_client, doc, _registrable_roots):
    moved, owner, created, artifact_id = await _reopened_setup(integration_client, doc, listing="before")
    _page_listing(integration_client, artifact_id)
    response = _accept_all(integration_client, artifact_id)
    if response.status_code != 200:
        pytest.fail(f"the batch was refused: {response.status_code} {response.text[:200]}")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != REOPENED_RIGHT and result != REOPENED_TODAY:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == REOPENED_RIGHT


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=_wrong_reason(
    "a listing after every step lands the re-opened suggestion on the wrong copy and records it as accepted"))
async def test_reopened_with_a_listing_after_every_step_lands_on_the_wrong_copy(
        integration_client, doc, _registrable_roots):
    moved, owner, created, artifact_id = await _reopened_setup(integration_client, doc, listing="every")
    accepted = _route_accept(integration_client, created[3]["id"])
    if accepted.status_code != 200:
        pytest.fail(f"the accept was refused: {accepted.status_code} {accepted.text[:200]}")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != REOPENED_RIGHT and result != REOPENED_TODAY:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == REOPENED_RIGHT


# --- 13. the older insertion is gone, equal text is there ----------------------------
# About: two insertions on one quote go in and both are deleted again, while equal text
# of the document's own stands beside the quote. A fresh insertion on the same quote is
# then made and accepted. Right and today both give "H x blue green!".

LOST_TEXT = "H x green!"
LOST_RIGHT = ("H x blue green!", ("accepted", "accepted", "accepted", "accepted"))


async def _lost_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, LOST_TEXT, [])
    amber = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", replacement=" amber", insert_after=True)
    green = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", replacement=" green", insert_after=True)
    if amber.startswith("Error") or green.startswith("Error"):
        pytest.fail(f"setup create failed: {amber}{green}")
    amber, green = json.loads(amber)["comment"], json.loads(green)["comment"]
    if await _tool_accept(owner, green["id"]) is None:
        pytest.fail("the green accept was refused")
    # The inserted " green" is the first one; the document's own stands after it.
    undo = await _person_replace(integration_client, moved, green["artifact_id"], " green", "")
    if undo["from_off"] != 3 or await _tool_accept(owner, undo["id"]) is None:
        pytest.fail("the inserted text was not deleted")
    if await _tool_accept(owner, amber["id"]) is None:
        pytest.fail("the amber accept was refused")
    deletion = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                    quote=" amber", replacement="")
    if deletion.startswith("Error"):
        pytest.fail(f"setup create failed: {deletion}")
    deletion = json.loads(deletion)["comment"]
    if await _tool_accept(owner, deletion["id"]) is None:
        pytest.fail("the deletion accept was refused")
    assert moved.read_text(encoding="utf-8") == "H x green!"
    later = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", replacement=" blue", insert_after=True)
    if later.startswith("Error"):
        pytest.fail(f"setup create failed: {later}")
    later = json.loads(later)["comment"]
    return moved, owner, (amber, green, deletion, later)


async def test_lost_insertion_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _lost_setup(integration_client, doc)
    if await _tool_accept(owner, created[3]["id"]) is None:
        pytest.fail("the later accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != LOST_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == LOST_RIGHT


async def test_lost_insertion_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _lost_setup(integration_client, doc)
    response = _accept_all(integration_client, created[3]["artifact_id"])
    assert response.status_code == 200, response.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != LOST_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == LOST_RIGHT


# --- 14. an older insertion unknown, order ------------------------------------------
# About: an insertion goes in and a second one is made on the same quote. Two more
# accepts then change the words on both sides of that quote. The quote itself still
# stands, so right is that the second insertion goes in after the first one. Today it
# is refused as no longer following anything in the document, or, when the page listed
# the comments first, it goes in before the first one.

ORDER_RIGHT = ("Heading x OLD NEW ?", ("accepted", "accepted", "accepted", "accepted"))
ORDER_TODAY = [
    pytest.param(False, ("Heading x OLD ?", ("accepted", None, "accepted", "accepted")), marks=pytest.mark.xfail(
        strict=True, raises=AssertionError, reason=_wrong_reason(
            "the second insertion is refused although the words it follows still stand"))),
    pytest.param(True, ("Heading x NEW OLD ?", ("accepted", "accepted", "accepted", "accepted")), marks=pytest.mark.xfail(
        strict=True, raises=AssertionError, reason=_wrong_reason(
            "after a listing the second insertion lands before the first one"))),
]


async def _order_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, "H x !", [])
    older = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", replacement=" OLD", insert_after=True)
    if older.startswith("Error"):
        pytest.fail(f"setup create failed: {older}")
    older = json.loads(older)["comment"]
    if await _tool_accept(owner, older["id"]) is None:
        pytest.fail("the older accept was refused")
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", replacement=" NEW", insert_after=True)
    if target.startswith("Error"):
        pytest.fail(f"setup create failed: {target}")
    target = json.loads(target)["comment"]
    heading = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                   quote="H ", replacement="Heading ")
    if heading.startswith("Error"):
        pytest.fail(f"setup create failed: {heading}")
    heading = json.loads(heading)["comment"]
    if await _tool_accept(owner, heading["id"]) is None:
        pytest.fail("the heading accept was refused")
    ending = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote=" !", replacement=" ?")
    if ending.startswith("Error"):
        pytest.fail(f"setup create failed: {ending}")
    ending = json.loads(ending)["comment"]
    if await _tool_accept(owner, ending["id"]) is None:
        pytest.fail("the ending accept was refused")
    if moved.read_text(encoding="utf-8") != "Heading x OLD ?":
        pytest.fail("the setup did not reach the expected text")
    return moved, owner, (older, target, heading, ending)


@pytest.mark.asyncio
@pytest.mark.parametrize("listed, today", ORDER_TODAY)
async def test_second_insertion_after_both_sides_changed_then_accept(
        integration_client, doc, _registrable_roots, listed, today):
    moved, owner, created = await _order_setup(integration_client, doc)
    if listed:
        _page_listing(integration_client, created[1]["artifact_id"])
    # Not judged here: the outcome below says whether it went in, and where.
    _route_accept(integration_client, created[1]["id"])
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    _expect(result, ORDER_RIGHT, today)


@pytest.mark.asyncio
@pytest.mark.parametrize("listed, today", ORDER_TODAY)
async def test_second_insertion_after_both_sides_changed_then_accept_all(
        integration_client, doc, _registrable_roots, listed, today):
    moved, owner, created = await _order_setup(integration_client, doc)
    if listed:
        _page_listing(integration_client, created[1]["artifact_id"])
    response = _accept_all(integration_client, created[1]["artifact_id"])
    if response.status_code != 200:
        pytest.fail(f"the batch was refused: {response.status_code} {response.text[:200]}")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    _expect(result, ORDER_RIGHT, today)


# --- 15. the quote rewritten by a positions request ----------------------------------
# About: an insertion and a target insertion on the same quote; the older goes in;
# then a positions request rewrites a stored span. Right and today both give the
# same result, because each suggestion still changes exactly the characters its
# stored span holds after the rewrite.

POSITIONS_TEXT = "H x !"


async def _positions_setup(integration_client, doc, rewrite):
    moved, owner, created = await _document(integration_client, doc, POSITIONS_TEXT, [])
    older = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                 quote="x", replacement=" OLD", insert_after=True)
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="x", replacement=" NEW", insert_after=True)
    if older.startswith("Error") or target.startswith("Error"):
        pytest.fail(f"setup create failed: {older}{target}")
    older, target = json.loads(older)["comment"], json.loads(target)["comment"]
    if await _tool_accept(owner, older["id"]) is None:
        pytest.fail("the older accept was refused")
    assert moved.read_text(encoding="utf-8") == "H x OLD !"
    await _positions(integration_client, target["artifact_id"],
                     [{"id": (target if rewrite == "target" else older)["id"],
                       "from_off": 2 if rewrite == "target" else 0,
                       "to_off": 7 if rewrite == "target" else 3}])
    return moved, owner, (older, target)


POSITIONS_RIGHT = ("H x OLD NEW !", ("accepted", "accepted"))


async def test_rewritten_target_quote_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _positions_setup(integration_client, doc, "target")
    if await _tool_accept(owner, created[1]["id"]) is None:
        pytest.fail("the target accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != POSITIONS_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == POSITIONS_RIGHT


async def test_rewritten_target_quote_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _positions_setup(integration_client, doc, "target")
    response = _accept_all(integration_client, created[1]["artifact_id"])
    assert response.status_code == 200, response.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != POSITIONS_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == POSITIONS_RIGHT


async def test_rewritten_older_quote_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _positions_setup(integration_client, doc, "older")
    if await _tool_accept(owner, created[1]["id"]) is None:
        pytest.fail("the target accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != POSITIONS_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == POSITIONS_RIGHT


# --- 16. the quote reaches past its letters -------------------------------------------
# About: a target insertion on the quote "x"; a replacement of the same letters made
# through the page's create; it goes in, so the target's quote now reaches into the
# replacement's letters; a positions request rewrites the target's span to cover the
# merged letters; the target is accepted. Right and today both give "A x NEWy !".

PAST_TEXT = "A x !"
PAST_RIGHT = ("A x NEWy !", ("accepted", "accepted"))


async def _past_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, PAST_TEXT, [])
    target = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner,
                                                  quote="x", replacement=" NEW", insert_after=True)
    if target.startswith("Error"):
        pytest.fail(f"setup create failed: {target}")
    target = json.loads(target)["comment"]
    replacement = await _person_replace(integration_client, moved, target["artifact_id"], "x", "xy")
    if await _tool_accept(owner, replacement["id"]) is None:
        pytest.fail("the replacement accept was refused")
    assert moved.read_text(encoding="utf-8") == "A xy !"
    await _positions(integration_client, target["artifact_id"],
                     [{"id": target["id"], "from_off": 0, "to_off": 3}])
    return moved, owner, (replacement, target)


async def test_quote_past_its_letters_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _past_setup(integration_client, doc)
    if await _tool_accept(owner, created[1]["id"]) is None:
        pytest.fail("the target accept was refused")
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != PAST_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == PAST_RIGHT


async def test_quote_past_its_letters_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _past_setup(integration_client, doc)
    response = _accept_all(integration_client, created[1]["artifact_id"])
    assert response.status_code == 200, response.text
    result = (moved.read_text(encoding="utf-8"), _decisions(*(c["id"] for c in created)))
    if result != PAST_RIGHT:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == PAST_RIGHT