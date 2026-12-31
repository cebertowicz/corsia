"""Cases kept from the acceptance model, played on the real paths.

Each case is a scenario that survived the model's cut and can be built with real
calls: a document, suggestions through the real comment tool, decisions through
the real routes (accept, accept all, decide, reopen and move, the suggestion
history undo and redo), files written from outside through an ordinary file
call, and one case that injects a failure into the one named function
``doceditor.comment_actions.record_decision``. For each case: what it is about,
what would make it come out right under the rule (a suggestion is right when it
changes exactly the characters it quotes, landing after its own quote characters
and after any older accepted insertion on the same quote that still stands), and
what dev does today. The model's own predictions are summarized in each case's
comment; every difference between the prediction and the real run is in the
parent thread's report.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401 (fixture)
from test_doc_accept_all_open import _accept_all
from tools.artifacts import ArtifactRegisterTool
from tools.documents import DocCommentCreateTool, DocCommentUpdateTool


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


async def _document(integration_client, doc, text, specs):
    """Write ``text`` in a new thread's folder, register it, and create each suggestion spec.

    Each spec's keys go to the real comment tool: ``quote``, ``near``,
    ``replacement`` and ``insert_after``. Returns (file, owner thread, comments).
    """
    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text(text, encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    created = []
    for spec in specs:
        result = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner, **spec)
        assert not result.startswith("Error"), result
        created.append(json.loads(result)["comment"])
    return moved, owner, created


async def _tool_accept(owner, comment_id):
    result = await DocCommentUpdateTool().execute(comment_id=comment_id, decision="accept", _thread_id=owner)
    assert not result.startswith("Error"), result
    return result


def _route_accept(integration_client, comment_id):
    return integration_client.post(
        f"/api/comments/{comment_id}/decision?token={_OWNER}", json={"decision": "accept"})


def _route_reject(integration_client, comment_id):
    return integration_client.post(
        f"/api/comments/{comment_id}/decision?token={_OWNER}", json={"decision": "reject"})


def _row(comment_id):
    from doceditor import comments as store
    return store.get_comment(comment_id)


# --- 1. bytes restored from outside -------------------------------------------
# About: suggestions are accepted, then the bytes come back from outside through an
# ordinary file call, then the target is accepted. Model prediction: right under
# the rule and today both give "H x Z !".

RESTORED_TEXT = "H x x !"
RESTORED_SPECS = [
    {"quote": "x ", "near": "H", "replacement": ""},                     # delete the first x
    {"quote": "x", "near": "!", "replacement": "Z"},                     # the target: the second x
    {"quote": "!", "replacement": "?!"},                                  # edit the ending
]


async def _restored_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, RESTORED_TEXT, RESTORED_SPECS)
    await _tool_accept(owner, created[2]["id"])
    await _tool_accept(owner, created[0]["id"])
    # The target's quote character went away with the deleted first x's neighbour
    # line and comes back through an ordinary file call: the bytes stand as they
    # were when the target was made.
    moved.write_text("H x x ?!", encoding="utf-8")
    return moved, owner, created


async def test_restored_bytes_then_accept(integration_client, doc, _registrable_roots):
    moved, owner, created = await _restored_setup(integration_client, doc)
    await _tool_accept(owner, created[1]["id"])
    # Right under the rule: the target replaces exactly its quote characters, which
    # still stand where the quote put them. Today: the same.
    assert moved.read_text(encoding="utf-8") == "H x Z ?!"
    assert _row(created[1]["id"])["decision"] == "accepted"


async def test_restored_bytes_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _restored_setup(integration_client, doc)
    result = _accept_all(integration_client, created[0]["artifact_id"])
    assert result.status_code == 200, result.text
    assert result.json()["accepted"] == [created[1]["id"]]
    assert moved.read_text(encoding="utf-8") == "H x Z ?!"


# --- 2. bytes restored through undo and redo ----------------------------------
# About: undo and redo of an accepted suggestion through the suggestion-history
# route: the undo returns the bytes and clears the decision, the redo returns
# both. The model's kept case ("bytes restored via undo") feeds the next accept
# the same way; the route is exercised here on its own.

HISTORY_TEXT = "H hello world!"
HISTORY_SPECS = [
    {"quote": "hello", "replacement": "hi"},
    {"quote": "world", "replacement": "there"},
]


async def test_undo_and_redo_restore_bytes_and_decision(integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, HISTORY_TEXT, HISTORY_SPECS)
    await _tool_accept(owner, created[0]["id"])
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    second = _route_accept(integration_client, created[1]["id"])
    assert second.status_code == 200, second.text
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    event = second.json()["comment"]["decision_event_id"]
    url = f"/api/artifacts/{created[0]['artifact_id']}/suggestions/history?token={_OWNER}"
    undone = integration_client.post(url, json={
        "event_id": event, "ids": [created[1]["id"]], "direction": "undo",
        "expected_sha256": digest("H hi there!"), "text": "H hi world!"})
    assert undone.status_code == 200, undone.text
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    assert _row(created[1]["id"])["decision"] is None
    redone = integration_client.post(url, json={
        "event_id": event, "ids": [created[1]["id"]], "direction": "redo",
        "expected_sha256": digest("H hi world!"), "text": "H hi there!"})
    assert redone.status_code == 200, redone.text
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    assert _row(created[1]["id"])["decision"] == "accepted"


async def test_undo_and_redo_after_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, HISTORY_TEXT, HISTORY_SPECS)
    await _tool_accept(owner, created[0]["id"])
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    batch = _accept_all(integration_client, created[0]["artifact_id"])
    assert batch.status_code == 200, batch.text
    assert batch.json()["accepted"] == [created[1]["id"]]
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    event = batch.json()["decision_event_id"]
    url = f"/api/artifacts/{created[0]['artifact_id']}/suggestions/history?token={_OWNER}"
    undone = integration_client.post(url, json={
        "event_id": event, "ids": [created[1]["id"]], "direction": "undo",
        "expected_sha256": digest("H hi there!"), "text": "H hi world!"})
    assert undone.status_code == 200, undone.text
    assert moved.read_text(encoding="utf-8") == "H hi world!"
    assert _row(created[1]["id"])["decision"] is None
    redone = integration_client.post(url, json={
        "event_id": event, "ids": [created[1]["id"]], "direction": "redo",
        "expected_sha256": digest("H hi world!"), "text": "H hi there!"})
    assert redone.status_code == 200, redone.text
    assert moved.read_text(encoding="utf-8") == "H hi there!"
    assert _row(created[1]["id"])["decision"] == "accepted"


# --- 3. rejected, moved by hand, re-opened, accepted --------------------------
# About: a suggestion is rejected, another is accepted, the rejected one is moved
# by hand through the patch route and re-opened (which clears its decision), then
# accepted from its new place. Model prediction ("manually moved, rejected,
# reopened"): right under the rule and today both land the edit.

MOVED_TEXT = "H x x !"
MOVED_SPECS = [
    {"quote": "x ", "near": "H", "replacement": ""},
    {"quote": "x", "near": "!", "replacement": "Z"},
]


async def test_rejected_moved_reopened_then_accepted(integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, MOVED_TEXT, MOVED_SPECS)
    rejected = _route_reject(integration_client, created[0]["id"])
    assert rejected.status_code == 200, rejected.text
    assert _row(created[0]["id"])["decision"] == "rejected"
    await _tool_accept(owner, created[1]["id"])
    assert moved.read_text(encoding="utf-8") == "H x Z !"
    # Moved by hand to the Z's place and re-opened in the same call; the re-open
    # clears the rejected decision so the suggestion can be decided again.
    reopened = integration_client.patch(
        f"/api/comments/{created[0]['id']}?token={_OWNER}",
        json={"from_off": 4, "to_off": 5, "anchor_text": "Z",
              "delivery_policy": "document-held", "resolved": False})
    assert reopened.status_code == 200, reopened.text
    assert _row(created[0]["id"])["decision"] is None
    again = _route_accept(integration_client, created[0]["id"])
    assert again.status_code == 200, again.text
    # Today: the moved suggestion deletes the characters at its new place.
    assert moved.read_text(encoding="utf-8") == "H x  !", moved.read_text(encoding="utf-8")


async def test_rejected_moved_reopened_then_accept_all(integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, MOVED_TEXT, MOVED_SPECS)
    rejected = _route_reject(integration_client, created[0]["id"])
    assert rejected.status_code == 200, rejected.text
    await _tool_accept(owner, created[1]["id"])
    assert moved.read_text(encoding="utf-8") == "H x Z !"
    reopened = integration_client.patch(
        f"/api/comments/{created[0]['id']}?token={_OWNER}",
        json={"from_off": 4, "to_off": 5, "anchor_text": "Z",
              "delivery_policy": "document-held", "resolved": False})
    assert reopened.status_code == 200, reopened.text
    assert _row(created[0]["id"])["decision"] is None
    result = _accept_all(integration_client, created[0]["artifact_id"])
    assert result.status_code == 200, result.text
    assert result.json()["accepted"] == [created[0]["id"]]
    assert moved.read_text(encoding="utf-8") == "H x  !", moved.read_text(encoding="utf-8")


# --- 4. an older insertion deleted, the same words standing -------------------
# About: an insertion is accepted, its inserted words are deleted from the file,
# and another insertion on the same quote characters comes after them. Model
# prediction: dev lands it after the standing words, which is wrong under the
# rule — the older insertion no longer stands, so it belongs right after its own
# quote.

INSERTION_LEFT_TEXT = "x amber!"
INSERTION_LEFT_SPECS = [
    {"quote": "x", "replacement": " amber", "insert_after": True},
    {"quote": "x", "replacement": " blue", "insert_after": True},
]


async def _insertion_left_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, INSERTION_LEFT_TEXT, INSERTION_LEFT_SPECS)
    await _tool_accept(owner, created[0]["id"])
    assert moved.read_text(encoding="utf-8") == "x amber amber!"
    moved.write_text(INSERTION_LEFT_TEXT, encoding="utf-8")
    return moved, owner, created


async def test_deleted_insertion_then_accept_lands_after_standing_words(integration_client, doc, _registrable_roots):
    moved, owner, created = await _insertion_left_setup(integration_client, doc)
    await _tool_accept(owner, created[1]["id"])
    assert moved.read_text(encoding="utf-8") == "x amber blue!"


async def test_deleted_insertion_then_accept_all_takes_it(integration_client, doc, _registrable_roots):
    moved, owner, created = await _insertion_left_setup(integration_client, doc)
    result = _accept_all(integration_client, created[0]["artifact_id"])
    assert result.status_code == 200, result.text
    assert result.json()["accepted"] == [created[1]["id"]]
    assert moved.read_text(encoding="utf-8") == "x amber blue!"


@pytest.mark.xfail(
    strict=True, raises=AssertionError,
    reason="cebertowicz/corsia#5700: the later insertion lands after the older "
           "insertion's still-standing words even though that insertion was "
           "deleted; the rule puts it after its own quote characters",
)
async def test_deleted_insertion_right_result(integration_client, doc, _registrable_roots):
    moved, owner, created = await _insertion_left_setup(integration_client, doc)
    await _tool_accept(owner, created[1]["id"])
    # Right under the rule: the older insertion was deleted, so this one belongs
    # right after its own quote characters, before the standing words.
    assert moved.read_text(encoding="utf-8") == "x blue amber!"


# --- 5. two older insertions on one quote -------------------------------------
# About: two insertions land after the same quote characters; a third insertion
# on the same quote comes after them. Model prediction ("old insertion is now
# next to another copy"): right under the rule and today both land it after the
# two older insertions.

UNRELATED_TEXT = "H x + x!"
UNRELATED_SPECS = [
    {"quote": "x", "near": "!", "replacement": " amber", "insert_after": True},
    {"quote": "x", "near": "!", "replacement": " green", "insert_after": True},
    {"quote": "x", "near": "!", "replacement": " blue", "insert_after": True},
]


async def _unrelated_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, UNRELATED_TEXT, UNRELATED_SPECS)
    await _tool_accept(owner, created[0]["id"])
    await _tool_accept(owner, created[1]["id"])
    return moved, owner, created


async def test_two_older_insertions_then_accept_lands_after_both(integration_client, doc, _registrable_roots):
    moved, owner, created = await _unrelated_setup(integration_client, doc)
    await _tool_accept(owner, created[2]["id"])
    assert moved.read_text(encoding="utf-8") == "H x + x amber green blue!"


async def test_two_older_insertions_then_accept_all_takes_it(integration_client, doc, _registrable_roots):
    moved, owner, created = await _unrelated_setup(integration_client, doc)
    result = _accept_all(integration_client, created[0]["artifact_id"])
    assert result.status_code == 200, result.text
    assert result.json()["accepted"] == [created[2]["id"]]
    assert moved.read_text(encoding="utf-8") == "H x + x amber green blue!"


# --- 6. a decision that could not be recorded ---------------------------------
# About: the accept applies the edit but the decision write fails, injected into
# the one named function ``doceditor.comment_actions.record_decision``. The bytes
# are in and the suggestion is still open; accepting again records it. Model
# prediction ("decision record failed, server kept going"): the next accept lands
# the same under the rule and today.

async def test_failed_decision_write_leaves_the_suggestion_open(
        integration_client, doc, _registrable_roots, monkeypatch):
    import sqlite3

    from doceditor import comment_actions

    moved, owner, created = await _document(
        integration_client, doc, "H x x !",
        [{"quote": "x ", "near": "H", "replacement": ""}])

    def boom(*args, **kwargs):
        raise sqlite3.DatabaseError("the disk is full")

    real_record = comment_actions.record_decision
    monkeypatch.setattr(comment_actions, "record_decision", boom)
    failed = await DocCommentUpdateTool().execute(
        comment_id=created[0]["id"], decision="accept", _thread_id=owner)
    # The edit is in the file; the decision was not recorded.
    assert moved.read_text(encoding="utf-8") == "H x !", moved.read_text(encoding="utf-8")
    assert _row(created[0]["id"])["decision"] is None
    monkeypatch.setattr(comment_actions, "record_decision", real_record)
    again = await DocCommentUpdateTool().execute(
        comment_id=created[0]["id"], decision="accept", _thread_id=owner)
    assert not again.startswith("Error"), again
    assert _row(created[0]["id"])["decision"] == "accepted"


async def test_failed_decision_write_under_accept_all_does_not_reach_the_batch_writer(
        integration_client, doc, _registrable_roots, monkeypatch):
    """The injected failure names the one-suggestion decision writer.

    Accept all records its decisions through its own batch writer, so the failure
    never reaches it: the batch accepts, the bytes are in, and the decision is
    recorded. A failure inside the batch writer itself is not injected here; the
    one named function is ``doceditor.comment_actions.record_decision``.
    """
    import sqlite3

    from doceditor import comment_actions

    moved, owner, created = await _document(
        integration_client, doc, "H x x !",
        [{"quote": "x ", "near": "H", "replacement": ""}])

    def boom(*args, **kwargs):
        raise sqlite3.DatabaseError("the disk is full")

    monkeypatch.setattr(comment_actions, "record_decision", boom)
    batch = _accept_all(integration_client, created[0]["artifact_id"])
    assert batch.status_code == 200, batch.text
    assert batch.json()["accepted"] == [created[0]["id"]]
    assert moved.read_text(encoding="utf-8") == "H x !"
    assert _row(created[0]["id"])["decision"] == "accepted"


# --- 7. the same words inside the edited part ---------------------------------
# About: an insertion puts copies of the edited words' letters into the document;
# a replacement then quotes those words. Model prediction ("identical words
# inside the edited part"): dev replaces the first copy, and the model calls that
# wrong under its own rule; under this project's rule it changes exactly the
# characters the suggestion quotes, so it is right.

EQUAL_TEXT = "H ab !"
EQUAL_SPECS = [
    {"quote": "a", "replacement": "b a", "insert_after": True},
]


async def _equal_setup(integration_client, doc):
    moved, owner, created = await _document(integration_client, doc, EQUAL_TEXT, EQUAL_SPECS)
    await _tool_accept(owner, created[0]["id"])
    assert moved.read_text(encoding="utf-8") == "H ab ab !"
    # The replacement is made after the insertion is in, at the exact place the
    # model made it: the first copy of the quoted words. The comment tool refuses
    # an overlap with an open suggestion, and this one would overlap; the route
    # the page uses takes the offsets directly.
    result = integration_client.post(
        f"/api/artifacts/{created[0]['artifact_id']}/comments?token={_OWNER}",
        json={"body": "Review pass.", "replacement": "Z", "delivery_policy": "document-held",
              "anchor_text": "ab", "from_off": 2, "to_off": 4})
    assert result.status_code in (200, 201), result.text
    return moved, owner, created, result.json()["comment"]


async def test_equal_words_replacement_changes_the_quoted_characters(integration_client, doc, _registrable_roots):
    moved, owner, created, replace = await _equal_setup(integration_client, doc)
    accepted = _route_accept(integration_client, replace["id"])
    assert accepted.status_code == 200, accepted.text
    assert moved.read_text(encoding="utf-8") == "H Z ab !"


async def test_equal_words_accept_all_takes_the_replacement(integration_client, doc, _registrable_roots):
    moved, owner, created, replace = await _equal_setup(integration_client, doc)
    result = _accept_all(integration_client, created[0]["artifact_id"])
    assert result.status_code == 200, result.text
    assert result.json()["accepted"] == [replace["id"]]
    assert moved.read_text(encoding="utf-8") == "H Z ab !"