"""Accepting several suggestions on one document one after another, on the real paths.

Each test drives dev's real code — the agent tools, the decision route with the
comment listing an open page asks for, a live editing session, Accept all, and
accept-all-from-one-author — and records what the document and the recorded decisions
look like afterwards. The tests call the routes; no page is rendered or clicked.
Where today's result changes the wrong place or refuses a suggestion whose letters are
still in the document, the test is a strict expected failure for that reason; a result
that is neither today's nor right fails for real.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401 (fixture)
from doceditor.comment_actions import STALE_MESSAGE
from test_doc_accept_all_open import _accept_all
from test_insert_after_integration import _suggest_after
from tools.artifacts import ArtifactRegisterTool
from tools.documents import DocCommentCreateTool, DocCommentUpdateTool

# The issue's document: three sections with the same shape, so every quoted word repeats.
ISSUE_TEXT = (
    "# Plan\n- Status: Open\n- Reviewed by the whole team\n\n"
    "# Budget\n- Status: Open\n- Reviewed by the whole team\n\n"
    "# Venue\n- Status: Open\n- Reviewed by the whole team\n"
)
# All three suggestions were made on the Budget section's lines. `near` aims a repeated
# quote at its section: "# Venue" is the letters just after Budget's own review line,
# and "# Budget" is closer to Budget's status line than to Plan's.
ISSUE_SPECS = [
    {"quote": "# Budget", "replacement": "# Budget 2027"},
    {"quote": "whole team", "near": "# Venue", "replacement": "finance team"},
    {"quote": "Open", "near": "# Budget", "replacement": "Done"},
]
ALL_ACCEPTED = ("accepted", "accepted", "accepted")
ISSUE_RIGHT = (
    "# Plan\n- Status: Open\n- Reviewed by the whole team\n\n"
    "# Budget 2027\n- Status: Done\n- Reviewed by the finance team\n\n"
    "# Venue\n- Status: Open\n- Reviewed by the whole team\n",
    ALL_ACCEPTED,
)
# What the issue reports and dev does today when `Open` is accepted last, after both of
# its neighbours' lines have already changed: `Done` lands under Plan instead.
ISSUE_DONE_UNDER_PLAN = (
    "# Plan\n- Status: Done\n- Reviewed by the whole team\n\n"
    "# Budget 2027\n- Status: Open\n- Reviewed by the finance team\n\n"
    "# Venue\n- Status: Open\n- Reviewed by the whole team\n",
    ALL_ACCEPTED,
)

# The valid-suggestion-refused document: each section also holds an owner line.
OWNER_TEXT = (
    "# Plan\n- Status: Open\n- Owner: Alice\n\n"
    "# Budget\n- Status: Open\n- Owner: Alice\n\n"
    "# Venue\n- Status: Open\n- Owner: Alice\n"
)
OWNER_SPECS = [
    {"quote": "- Owner: Alice", "near": "# Venue", "replacement": "- Owner: Bob"},
    {"quote": "# Budget", "replacement": "# Budget 2027"},
    {"quote": "Open", "near": "# Budget", "replacement": "Done"},
]
OWNER_RIGHT = (
    "# Plan\n- Status: Open\n- Owner: Alice\n\n"
    "# Budget 2027\n- Status: Done\n- Owner: Bob\n\n"
    "# Venue\n- Status: Open\n- Owner: Alice\n",
    ALL_ACCEPTED,
)
# Today: the `Open` suggestion, still valid, is refused once the other two went in first.
OWNER_REFUSED = (
    "# Plan\n- Status: Open\n- Owner: Alice\n\n"
    "# Budget 2027\n- Status: Open\n- Owner: Bob\n\n"
    "# Venue\n- Status: Open\n- Owner: Alice\n",
    ("accepted", "accepted", None),
)

# The issue's out-of-order insertions: `Heading` repeats on the first and last line.
INSERT_TEXT = "Heading\nTop\n one\nHeading one\n"
INSERT_SPECS = [
    (" one", "Heading", "Top"),
    (" two", "Heading", "Heading one"),
    (" six", "Heading", "Heading one"),
]
_WRONG_REFUSAL = "the still-valid Open suggestion is refused although its letters are still in the document"
INSERT_RIGHT = ("Heading one\nTop\n one\nHeading two six one\n", ALL_ACCEPTED)
# Today, with a listing after each accept: ` six` lands before ` two` on the last line.
INSERT_SIX_BEFORE_TWO = ("Heading one\nTop\n one\nHeading six two one\n", ALL_ACCEPTED)
# Today, with no listing: ` six` lands on the first line.
INSERT_SIX_ON_FIRST_LINE = ("Heading one six\nTop\n one\nHeading two one\n", ALL_ACCEPTED)
_WRONG_ORDER = "the last insertion lands in the wrong place although each accept ran on its own"


class KnownWrongResult(Exception):
    """The test ran to its end and met exactly the wrong result dev gives today."""


def _wrong_5700(why):
    """Today's result is wrong: the test is a strict expected failure for that reason.

    Only ``_expect`` raises ``KnownWrongResult``, so a broken setup, a failed assertion
    or a result nobody named fails for real.
    """
    return pytest.mark.xfail(
        strict=True, raises=KnownWrongResult, reason=f"cebertowicz/corsia#5700: {why}")


async def _document(integration_client, doc, text, specs):
    """Write ``text`` in a new thread's folder, register it, and create each suggestion spec.

    ``test_insert_after_integration._suggest_after`` is reused for insertion-only sets;
    it hard-codes ``insert_after=True``, so replacement suggestions get this builder.
    Returns (file, owner thread, created suggestions in spec order).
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
        if result.startswith("Error"):
            pytest.fail(f"a suggestion could not be made: {result}")
        created.append(json.loads(result)["comment"])
    return moved, owner, created


def _stored_in_section(moved, created, section, next_section):
    """Setup guard: every suggestion was stored on its intended letters before any accept."""
    from doceditor import comments as store
    from doceditor.quote_anchor import _cp_at_u16

    text = moved.read_text(encoding="utf-8")
    start, end = text.index(section), text.index(next_section)
    for comment in created:
        row = store.get_comment(comment["id"])
        first, last = _cp_at_u16(text, row["from_off"]), _cp_at_u16(text, row["to_off"])
        if text[first:last] != row["anchor_text"] or not start <= first or not last <= end:
            pytest.fail(f"suggestion {comment['id']} was not stored on its intended letters: "
                        f"{text[first:last]!r} at {first}")


def _outcome(moved, created):
    """What the document and every suggestion's recorded decision look like."""
    from doceditor import comments as store

    return moved.read_text(encoding="utf-8"), tuple(
        store.get_comment(comment["id"])["decision"] for comment in created)


def _expect(result, right, today):
    """Pass on what is right; name what dev does today as the known fault; fail on anything else."""
    if result == right:
        return
    if result != today:
        pytest.fail(f"neither right nor today's result: {result!r}")
    raise KnownWrongResult(f"{result!r} instead of {right!r}")


# Why one accept was refused, in the words the answer gives, or None when the answer says
# it went in. A test whose result holds a refusal compares these words too, so an accept
# that failed for another reason is not taken for the named one. An answer that says
# neither fails the test. The route's answer also carries a status and a kind, and both
# must be those of a suggestion whose text is gone, the only refusal these tests name. A
# batch gives a skipped suggestion an id and a reason; the agent's tool gives words only.
def _reason(words, answer):
    if not isinstance(words, str) or not words.strip():
        pytest.fail(f"an accept did not go in and the answer gives no reason: {answer!r}")
    return words


def _went_in(body):
    if body["comment"]["decision"] != "accepted":
        pytest.fail(f"the answer does not say the suggestion was accepted: {body!r}")


def _tool_refusal(answer):
    if not answer.startswith("Error"):
        return _went_in(json.loads(answer))
    if not answer.startswith("Error: "):
        pytest.fail(f"the accept failed, and not as a refusal: {answer[:200]}")
    return _reason(answer.removeprefix("Error: "), answer)


def _route_refusal(response):
    if response.status_code == 200:
        return _went_in(response.json())
    body = response.json()
    if (response.status_code, body.get("kind")) != (409, "stale"):
        pytest.fail(f"the accept failed, and not as a stale suggestion: {response.status_code} {response.text[:200]}")
    return _reason(body.get("detail"), body)


def _batch_refusal(response, comment_id):
    if response.status_code != 200:
        pytest.fail(f"the batch failed: {response.status_code} {response.text[:200]}")
    body = response.json()
    skipped = [item["reason"] for item in body["skipped"] if item["id"] == comment_id]
    if (comment_id in body["accepted"]) == bool(skipped) or len(skipped) > 1:
        pytest.fail(f"the batch does not say what became of {comment_id}: {body!r}")
    return _reason(skipped[0], body) if skipped else None


async def _tool_accept(owner, comment_id):
    """Accept through the agent's tool; a refusal comes back as None.

    Callers that treat a refusal as a failure say so with ``pytest.fail``: it names a
    refusal the outcome alone would hide.
    """
    answer = await DocCommentUpdateTool().execute(comment_id=comment_id, decision="accept", _thread_id=owner)
    return answer if _tool_refusal(answer) is None else None


def _page_listing(integration_client, artifact_id):
    response = integration_client.get(f"/api/artifacts/{artifact_id}/comments?token={_OWNER}")
    if response.status_code != 200:
        pytest.fail(f"the page's comment listing failed: {response.status_code} {response.text[:200]}")


def _route_accept(integration_client, comment_id):
    return integration_client.post(
        f"/api/comments/{comment_id}/decision?token={_OWNER}", json={"decision": "accept"})


# An agent accepts through its tool, one after another, with no page open.
# The two orders that take `Open` last, after both neighbours' lines changed, land it
# under Plan today; the other four are right.
ALL_ORDERS = list(itertools.permutations(range(3)))


@pytest.mark.asyncio
@pytest.mark.parametrize("order, today", [
    pytest.param((0, 1, 2), ISSUE_DONE_UNDER_PLAN, marks=_wrong_5700(
        "accepting Open last after its neighbours changed puts Done under Plan")),
    pytest.param((0, 2, 1), ISSUE_RIGHT),
    pytest.param((1, 0, 2), ISSUE_DONE_UNDER_PLAN, marks=_wrong_5700(
        "accepting Open last after its neighbours changed puts Done under Plan")),
    pytest.param((1, 2, 0), ISSUE_RIGHT),
    pytest.param((2, 0, 1), ISSUE_RIGHT),
    pytest.param((2, 1, 0), ISSUE_RIGHT),
])
async def test_an_agent_accepts_the_three_issue_suggestions_in_one_order(
        integration_client, doc, _registrable_roots, order, today):
    moved, owner, created = await _document(integration_client, doc, ISSUE_TEXT, ISSUE_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    for index in order:
        if await _tool_accept(owner, created[index]["id"]) is None:
            pytest.fail(f"the accept of suggestion {index} was refused")
    _expect(_outcome(moved, created), ISSUE_RIGHT, today)


# The calls an open page makes: it lists the comments before the first accept and after
# each one, and decides through the route. Right in every order today.
@pytest.mark.asyncio
@pytest.mark.parametrize("order", ALL_ORDERS)
async def test_the_route_accepts_the_three_issue_suggestions_in_one_order(
        integration_client, doc, _registrable_roots, order):
    moved, owner, created = await _document(integration_client, doc, ISSUE_TEXT, ISSUE_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    artifact_id = created[0]["artifact_id"]
    _page_listing(integration_client, artifact_id)
    for index in order:
        response = _route_accept(integration_client, created[index]["id"])
        assert response.status_code == 200, response.text
        _page_listing(integration_client, artifact_id)
    _expect(_outcome(moved, created), ISSUE_RIGHT, ISSUE_RIGHT)


# A live session saves the file inside the accept. Two things then run side by side: the
# accept records its decision, and a background task registers the save, which also
# refreshes the text stored around each comment. Today's result can depend on which comes
# first, so the live tests hold that background task and register each save themselves, at
# a fixed point.
_BEFORE_DECISION = "each save registered before its decision is recorded"
_AFTER_DECISION = "each save registered after its decision is recorded"
_AFTER_LAST = "no save registered until the last accept is answered"


async def _live_accepts(integration_client, monkeypatch, moved, created, order, registered, *, listed=False):
    """Accept through the route, in ``order``, while a real live session is open on the document.

    Only this document's own background task is held; each save is registered by the real
    ``publish_one``. The live path is proved by the ordinary writer being replaced with a
    failing one and by the live receipt in each answer.
    """
    from doceditor import comment_actions, document_save, live_publisher
    from infra import app_loop

    loop = app_loop._LOOP
    manager = integration_client.live_documents
    entry = await app_loop.await_on_owner(
        manager.open(created[0]["artifact_id"], Path(str(moved))), owner=loop)
    if entry is None:
        pytest.fail("the live session did not open")
    publisher, store, record = entry.publisher, entry.publisher.store, comment_actions.record_decision

    async def held():
        """Stands in for the background task: the save stays owed until the test registers it."""

    async def opening_task_done():
        await publisher.task

    async def register_the_rest_and_close():
        try:
            publisher.notify()
            await publisher.task
            owed = await asyncio.to_thread(store.owed_count)
        finally:
            # A failed registration sets a timer to try again, and evicting alone keeps a
            # background task that still has saves. Closing it first ends both here.
            await publisher.close()
            await manager.evict(entry.artifact_id, entry, can_evict=lambda: True,
                                before_close=entry.live.commit_received)
        ended = (publisher.retry is None and publisher.task.done()
                 and entry.artifact_id not in manager.documents and store.path not in manager.publishers)
        return owed, ended

    def register_save():
        save = store.next_publication()
        if save is None:
            pytest.fail("the accept left no save to register")
        live_publisher.publish_one(store, save)

    def record_after_register(*args, **kwargs):
        register_save()
        return record(*args, **kwargs)

    def refuse_plain_write(*args, **kwargs):
        pytest.fail("the ordinary file writer ran; the live path did not")

    try:
        with monkeypatch.context() as during:
            await app_loop.await_on_owner(opening_task_done(), owner=loop)
            during.setattr(publisher, "_drain", held)
            during.setattr(document_save, "_write_document", refuse_plain_write)
            if registered == _BEFORE_DECISION:
                during.setattr(comment_actions, "record_decision", record_after_register)
            for index in order:
                response = _route_accept(integration_client, created[index]["id"])
                if response.status_code != 200 or response.json()["server_saved"] is not True:
                    pytest.fail(f"accept {index} was not saved by the live session: {response.text[:200]}")
                if registered == _AFTER_DECISION:
                    await asyncio.to_thread(register_save)
                if listed:
                    _page_listing(integration_client, created[0]["artifact_id"])
            owed = await asyncio.to_thread(store.owed_count)
            if owed != (len(order) if registered == _AFTER_LAST else 0):
                pytest.fail(f"{owed} saves are still to be registered, which is not {registered}")
    finally:
        left, ended = await app_loop.await_on_owner(register_the_rest_and_close(), owner=loop)
        if not ended:
            pytest.fail("the live session left something of this document running or registered")
    if left:
        pytest.fail(f"{left} saves were never registered")


# The same route while a live session is open, in the issue's order. Right today while
# each save is registered before the next accept; when none has been, `Done` lands under
# Plan as it does without a session.
@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [
    _BEFORE_DECISION,
    _AFTER_DECISION,
    pytest.param(_AFTER_LAST, marks=_wrong_5700(
        "in a live session Open lands under Plan when no earlier save was registered yet")),
])
async def test_a_live_session_accepts_the_three_issue_suggestions(
        integration_client, doc, _registrable_roots, monkeypatch, registered):
    moved, owner, created = await _document(integration_client, doc, ISSUE_TEXT, ISSUE_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    await _live_accepts(integration_client, monkeypatch, moved, created, (0, 1, 2), registered)
    _expect(_outcome(moved, created), ISSUE_RIGHT, ISSUE_DONE_UNDER_PLAN)


# The review bar's Accept all takes all three at once. Right today.
@pytest.mark.asyncio
async def test_accept_all_takes_the_three_issue_suggestions_at_once(integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, ISSUE_TEXT, ISSUE_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    response = _accept_all(integration_client, created[0]["artifact_id"])
    assert response.status_code == 200, response.text
    _expect(_outcome(moved, created), ISSUE_RIGHT, ISSUE_RIGHT)


# An agent accepts the heading first with no page open, then Accept all takes the rest,
# after the page listed the comments and without a listing.
# Right in both today.
@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_accept_all_after_an_agent_took_the_heading(
        integration_client, doc, _registrable_roots, listed):
    moved, owner, created = await _document(integration_client, doc, ISSUE_TEXT, ISSUE_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    artifact_id = created[0]["artifact_id"]
    assert await _tool_accept(owner, created[0]["id"]) is not None
    if listed:
        _page_listing(integration_client, artifact_id)
    response = _accept_all(integration_client, artifact_id)
    assert response.status_code == 200, response.text
    _expect(_outcome(moved, created), ISSUE_RIGHT, ISSUE_RIGHT)


# Accept all from one author in one call. Right today.
@pytest.mark.asyncio
async def test_accept_all_from_one_author_takes_the_three_issue_suggestions(
        integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, ISSUE_TEXT, ISSUE_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    response = integration_client.post(
        f"/api/comments/{created[0]['id']}/decision?token={_OWNER}",
        json={"decision": "accept", "all_from_author": True})
    assert response.status_code == 200, response.text
    _expect(_outcome(moved, created), ISSUE_RIGHT, ISSUE_RIGHT)


# Both batches after an agent has accepted BOTH neighbours: with no listing
# before the batch, both ways of accepting all put `Done` under Plan and record it as
# accepted; with a listing both are right.
@pytest.mark.asyncio
@pytest.mark.parametrize("first", [(0, 1), (1, 0)])
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("how", ["accept_all", "from_author"])
async def test_the_batch_takes_the_status_after_an_agent_took_both_neighbours(
        integration_client, doc, _registrable_roots, first, listed, how, request):
    moved, owner, created = await _document(integration_client, doc, ISSUE_TEXT, ISSUE_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    if not listed:
        request.applymarker(_wrong_5700(
            "the batch puts Done under Plan when no listing came after the agent's accepts"))
    for index in first:
        if await _tool_accept(owner, created[index]["id"]) is None:
            pytest.fail(f"the accept of suggestion {index} was refused")
    artifact_id = created[2]["artifact_id"]
    if listed:
        _page_listing(integration_client, artifact_id)
    if how == "accept_all":
        response = _accept_all(integration_client, artifact_id)
    else:
        response = integration_client.post(
            f"/api/comments/{created[2]['id']}/decision?token={_OWNER}",
            json={"decision": "accept", "all_from_author": True})
    if response.status_code != 200:
        pytest.fail(f"the batch failed: {response.text[:200]}")
    _expect(_outcome(moved, created), ISSUE_RIGHT, ISSUE_DONE_UNDER_PLAN)


# An agent's tool: owner line, heading, then the still-valid `Open` suggestion.
# Today the valid one is refused; the letters it replaces are still in the document.
@pytest.mark.asyncio
@_wrong_5700(_WRONG_REFUSAL)
async def test_an_agent_accepts_owner_heading_then_status(integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, OWNER_TEXT, OWNER_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    for index in (0, 1):
        if await _tool_accept(owner, created[index]["id"]) is None:
            pytest.fail(f"the accept of suggestion {index} was refused")
    refusal = _tool_refusal(await DocCommentUpdateTool().execute(
        comment_id=created[2]["id"], decision="accept", _thread_id=owner))
    _expect((*_outcome(moved, created), refusal), (*OWNER_RIGHT, None), (*OWNER_REFUSED, STALE_MESSAGE))


# The same order through the route with a listing before and after
# each accept. The control the issue names: with the listing it goes in. Right today.
@pytest.mark.asyncio
async def test_the_route_takes_owner_heading_status_with_a_listing_each_time(
        integration_client, doc, _registrable_roots):
    moved, owner, created = await _document(integration_client, doc, OWNER_TEXT, OWNER_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    artifact_id = created[0]["artifact_id"]
    _page_listing(integration_client, artifact_id)
    for comment in created:
        response = _route_accept(integration_client, comment["id"])
        assert response.status_code == 200, response.text
        _page_listing(integration_client, artifact_id)
    _expect(_outcome(moved, created), OWNER_RIGHT, OWNER_RIGHT)


# The same order through the route with a live session open. Right today, whenever the
# saves are registered.
@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [_BEFORE_DECISION, _AFTER_DECISION, _AFTER_LAST])
async def test_a_live_session_takes_owner_heading_status(
        integration_client, doc, _registrable_roots, monkeypatch, registered):
    moved, owner, created = await _document(integration_client, doc, OWNER_TEXT, OWNER_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    await _live_accepts(integration_client, monkeypatch, moved, created, (0, 1, 2), registered)
    _expect(_outcome(moved, created), OWNER_RIGHT, OWNER_RIGHT)


# Accept all afterwards: an agent takes the owner line and the heading
# first, then Accept all takes the still-valid `Open` suggestion. With a listing in
# between it goes in; without one today it is skipped as no longer in the document.
@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [
    pytest.param(True),
    pytest.param(False, marks=_wrong_5700(_WRONG_REFUSAL)),
])
async def test_accept_all_after_an_agent_took_owner_and_heading(
        integration_client, doc, _registrable_roots, listed):
    moved, owner, created = await _document(integration_client, doc, OWNER_TEXT, OWNER_SPECS)
    _stored_in_section(moved, created, "# Budget", "# Venue")
    artifact_id = created[0]["artifact_id"]
    for index in (0, 1):
        if await _tool_accept(owner, created[index]["id"]) is None:
            pytest.fail(f"the accept of suggestion {index} was refused")
    if listed:
        _page_listing(integration_client, artifact_id)
    refusal = _batch_refusal(_accept_all(integration_client, artifact_id), created[2]["id"])
    _expect((*_outcome(moved, created), refusal), (*OWNER_RIGHT, None), (*OWNER_REFUSED, STALE_MESSAGE))


# One at a time: the issue's three insertions, accepted ` two`, ` one`, ` six`.
# Right when taken at once in one batch (below); one at a time today, with
# or without a listing, the last insertion lands in the wrong place.
@pytest.mark.asyncio
@_wrong_5700(_WRONG_ORDER)
async def test_an_agent_takes_three_insertions_out_of_order(integration_client, doc, _registrable_roots):
    moved, owner, created = await _suggest_after(integration_client, doc, INSERT_TEXT, INSERT_SPECS)
    text = moved.read_text(encoding="utf-8")
    if created[0]["from_off"] != 0 or created[1]["from_off"] != text.rindex("Heading") \
            or created[2]["from_off"] != created[1]["from_off"]:
        pytest.fail("the insertions were not stored after the Headings they quote")
    for index in (1, 0, 2):
        if await _tool_accept(owner, created[index]["id"]) is None:
            pytest.fail(f"the accept of insertion {index} was refused")
    _expect(_outcome(moved, created), INSERT_RIGHT, INSERT_SIX_ON_FIRST_LINE)


@pytest.mark.asyncio
@_wrong_5700(_WRONG_ORDER)
async def test_the_route_takes_three_insertions_out_of_order_with_a_listing(
        integration_client, doc, _registrable_roots):
    moved, owner, created = await _suggest_after(integration_client, doc, INSERT_TEXT, INSERT_SPECS)
    text = moved.read_text(encoding="utf-8")
    if created[1]["from_off"] != created[2]["from_off"] \
            or created[1]["from_off"] != text.rindex("Heading") \
            or created[0]["from_off"] != 0:
        pytest.fail("the insertions were not stored after the Headings they quote")
    artifact_id = created[0]["artifact_id"]
    _page_listing(integration_client, artifact_id)
    for index in (1, 0, 2):
        response = _route_accept(integration_client, created[index]["id"])
        if response.status_code != 200:
            pytest.fail(f"the accept of insertion {index} failed: {response.text[:200]}")
        _page_listing(integration_client, artifact_id)
    _expect(_outcome(moved, created), INSERT_RIGHT, INSERT_SIX_BEFORE_TWO)


# All three insertions at once in one batch. Right today.
@pytest.mark.asyncio
async def test_accept_all_takes_three_insertions_at_once(integration_client, doc, _registrable_roots):
    moved, owner, created = await _suggest_after(integration_client, doc, INSERT_TEXT, INSERT_SPECS)
    response = _accept_all(integration_client, created[0]["artifact_id"])
    assert response.status_code == 200, response.text
    _expect(_outcome(moved, created), INSERT_RIGHT, INSERT_RIGHT)


# Both batches after an agent has taken ` two` and ` one`: the batch
# takes ` six` in the wrong place whether or not a listing came between, and
# accept-all-from-one-author does the same.
INSERT_AFTER_TWO = [
    pytest.param("accept_all", False,
                 INSERT_SIX_ON_FIRST_LINE,
                 marks=_wrong_5700("the batch lands six on the first line "
                                   "when no listing came after the agent's accepts")),
    pytest.param("accept_all", True,
                 INSERT_SIX_BEFORE_TWO,
                 marks=_wrong_5700("the batch lands six before two on the last line "
                                   "even with a listing after the agent's accepts")),
    pytest.param("from_author", False,
                 INSERT_SIX_ON_FIRST_LINE,
                 marks=_wrong_5700("accept-all-from-one-author lands six on the "
                                   "first line when no listing came after")),
    pytest.param("from_author", True,
                 INSERT_SIX_BEFORE_TWO,
                 marks=_wrong_5700("accept-all-from-one-author lands six before two "
                                   "on the last line even with a listing after")),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("how, listed, today", INSERT_AFTER_TWO)
async def test_the_batch_takes_the_last_insertion_after_an_agent_took_two(
        integration_client, doc, _registrable_roots, how, listed, today):
    moved, owner, created = await _suggest_after(integration_client, doc, INSERT_TEXT, INSERT_SPECS)
    text = moved.read_text(encoding="utf-8")
    if created[1]["from_off"] != text.rindex("Heading") or created[0]["from_off"] != 0:
        pytest.fail("the insertions were not stored after the Headings they quote")
    for index in (1, 0):
        if await _tool_accept(owner, created[index]["id"]) is None:
            pytest.fail(f"the accept of insertion {index} was refused")
    artifact_id = created[2]["artifact_id"]
    if listed:
        _page_listing(integration_client, artifact_id)
    if how == "accept_all":
        response = _accept_all(integration_client, artifact_id)
    else:
        response = integration_client.post(
            f"/api/comments/{created[2]['id']}/decision?token={_OWNER}",
            json={"decision": "accept", "all_from_author": True})
    if response.status_code != 200:
        pytest.fail(f"the batch failed: {response.text[:200]}")
    _expect(_outcome(moved, created), INSERT_RIGHT, today)


# The insertions in the same order with a live session open, a listing after each accept.
# Right today only when each save is registered before its decision is recorded. Left to
# themselves the two race, so the same accepts can give either result.
@pytest.mark.asyncio
@pytest.mark.parametrize("registered, today", [
    pytest.param(_BEFORE_DECISION, INSERT_RIGHT),
    pytest.param(_AFTER_DECISION, INSERT_SIX_BEFORE_TWO, marks=_wrong_5700(
        "in a live session six lands before two when each save is registered after its decision")),
    pytest.param(_AFTER_LAST, INSERT_SIX_ON_FIRST_LINE, marks=_wrong_5700(
        "in a live session six lands on the first line when no earlier save was registered yet")),
])
async def test_a_live_session_takes_three_insertions_out_of_order(
        integration_client, doc, _registrable_roots, monkeypatch, registered, today):
    moved, owner, created = await _suggest_after(integration_client, doc, INSERT_TEXT, INSERT_SPECS)
    text = moved.read_text(encoding="utf-8")
    if created[1]["from_off"] != text.rindex("Heading") or created[0]["from_off"] != 0:
        pytest.fail("the insertions were not stored after the Headings they quote")
    await _live_accepts(integration_client, monkeypatch, moved, created, (1, 0, 2), registered, listed=True)
    _expect(_outcome(moved, created), INSERT_RIGHT, today)
