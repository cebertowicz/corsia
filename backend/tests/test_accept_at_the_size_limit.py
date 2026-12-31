"""Accept all and accept-all-from-one-author around the 1,000,000-byte document limit.

Two documents: one far under the limit (104 bytes) and one one byte under it, so
the first accept puts it exactly at the limit. On each, one suggestion is accepted
first, a second is left open, and a third is made; then the rest is taken with
Accept all (and, on the small document, with accept-all-from-one-author).

The finding is not about the size. On the small document, with no listing before
Accept all, the still-present suggestion is skipped as no longer in the document —
the same fault the one-suggestion path shows — while with a listing both go in.
That wrong skip is a strict expected failure on both journeys, with the listed
run as its control. At the limit, the unlisted batch takes the suggestion that
fits and skips the other the same wrong way; with a listing the answer is 413
"Document too large" and nothing is saved, Y included. Those results are recorded
here as they are; whether the batch should save the part that fits at the limit
is left open.
"""

from __future__ import annotations

import json

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401 (fixture)
from test_accept_one_after_another import _page_listing
from tools.artifacts import ArtifactRegisterTool
from tools.documents import DocCommentCreateTool, DocCommentUpdateTool

MAX = 1_000_000


async def _document(integration_client, doc, text):
    """Write ``text`` in a new thread's folder and register it; return (file, owner)."""
    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text(text, encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    return moved, owner


async def _suggest(moved, owner, spec):
    result = await DocCommentCreateTool().execute(doc_path=str(moved), _thread_id=owner, **spec)
    if result.startswith("Error"):
        pytest.fail(f"the suggestion could not be made: {result}")
    return json.loads(result)["comment"]


def _decisions(store, *comments):
    return [store.get_comment(comment["id"])["decision"] for comment in comments]


def _take(integration_client, journey, third):
    if journey == "accept_all":
        return integration_client.post(
            f"/api/artifacts/{third['artifact_id']}/suggestions/accept-all?token={_OWNER}")
    return integration_client.post(
        f"/api/comments/{third['id']}/decision?token={_OWNER}",
        json={"decision": "accept", "all_from_author": True})


async def _setup(integration_client, doc, text):
    """One suggestion accepted (the file grows), one left open, one made after.

    Returns (file, owner, the three suggestions in order a/X/Y).
    """
    moved, owner = await _document(integration_client, doc, text)
    first = await _suggest(moved, owner, {"quote": "a", "replacement": "zz"})
    second = await _suggest(moved, owner, {"quote": "X", "replacement": "XX"})
    from doceditor import comments as store
    current = moved.read_text(encoding="utf-8")
    for comment, letter in ((first, "a"), (second, "X")):
        row = store.get_comment(comment["id"])
        if current[row["from_off"]:row["to_off"]] != letter or row["anchor_text"] != letter:
            pytest.fail(f"suggestion for {letter!r} was not stored on its letters")
    accepted_first = await DocCommentUpdateTool().execute(
        comment_id=first["id"], decision="accept", _thread_id=owner)
    if accepted_first.startswith("Error"):
        pytest.fail(f"the first accept failed: {accepted_first}")
    third = await _suggest(moved, owner, {"quote": "Y", "replacement": "Z"})
    return moved, owner, (first, second, third)


# --- the small document, far under the limit ------------------------------------

SMALL_TEXT = "Y" + "p" * 100 + "aX"
# Right: with the open suggestion's letters still in the document, the batch takes
# it. Today, with no listing, it is skipped as no longer in the document.
SMALL_RIGHT = ("Z" + "p" * 100 + "zzXX", ["accepted", "accepted", "accepted"])
SMALL_TODAY = ("Z" + "p" * 100 + "zzX", ["accepted", None, "accepted"])


@pytest.mark.asyncio
@pytest.mark.parametrize("journey", ["accept_all", "all_from_author"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "cebertowicz/corsia#5700: Accept all skips the still-present suggestion as no "
    "longer in the document when no listing came before it"))
async def test_the_small_document_takes_both_without_a_listing(integration_client, doc, _registrable_roots, journey):
    from doceditor import comments as store
    moved, owner, (first, second, third) = await _setup(integration_client, doc, SMALL_TEXT)
    response = _take(integration_client, journey, third)
    if response.status_code != 200:
        pytest.fail(f"the batch was refused: {response.status_code} {response.text[:200]}")
    body = response.json()
    skipped = body["skipped"]
    if skipped:
        if not skipped[0]["reason"].startswith("The text this suggestion replaces is no longer"):
            pytest.fail(f"an unexplained skip: {skipped}")
    text = moved.read_text(encoding="utf-8")
    result = (text, _decisions(store, first, second, third))
    if result != SMALL_RIGHT and result != SMALL_TODAY:
        pytest.fail(f"neither right nor today's result: {result!r}")
    assert result == SMALL_RIGHT


@pytest.mark.asyncio
@pytest.mark.parametrize("journey", ["accept_all"])
async def test_the_small_document_takes_both_with_a_listing(integration_client, doc, _registrable_roots, journey):
    """The control: one listing before the batch, and both go in."""
    from doceditor import comments as store
    moved, owner, (first, second, third) = await _setup(integration_client, doc, SMALL_TEXT)
    _page_listing(integration_client, third["artifact_id"])
    response = _take(integration_client, journey, third)
    assert response.status_code == 200, response.text
    # The first suggestion went in before the batch; the batch takes the two open ones.
    assert set(response.json()["accepted"]) == {second["id"], third["id"]}
    text = moved.read_text(encoding="utf-8")
    assert (text, _decisions(store, first, second, third)) == SMALL_RIGHT


# --- the document at the limit ---------------------------------------------------

LIMIT_TEXT = "Y" + "p" * (MAX - 4) + "aX"


@pytest.mark.asyncio
@pytest.mark.parametrize("journey", ["accept_all", "all_from_author"])
async def test_the_document_at_the_limit_takes_what_fits_without_a_listing(
        integration_client, doc, _registrable_roots, journey):
    """Recorded as it is: the batch takes the suggestion that fits and skips the
    other the same wrong way the unlisted small document does. Nothing here is
    judged; the limit is not what skips it — the small document skips the same way.
    """
    from doceditor import comments as store
    moved, owner, (first, second, third) = await _setup(integration_client, doc, LIMIT_TEXT)
    if len(moved.read_bytes()) != MAX:
        pytest.fail("the first accept did not put the file exactly at the limit")
    response = _take(integration_client, journey, third)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["accepted"] == [third["id"]]
    assert [item["id"] for item in body["skipped"]] == [second["id"]]
    assert body["skipped"][0]["reason"].startswith("The text this suggestion replaces is no longer")
    text = moved.read_text(encoding="utf-8")
    assert len(text) == MAX and text.startswith("Z") and text.endswith("zzX")
    assert _decisions(store, first, second, third) == ["accepted", None, "accepted"]


@pytest.mark.asyncio
async def test_the_document_at_the_limit_answers_413_with_a_listing(integration_client, doc, _registrable_roots):
    """Recorded as it is: with a listing before the batch, the file at the limit
    answers 413 "Document too large" and nothing is saved, Y included.
    """
    from doceditor import comments as store
    moved, owner, (first, second, third) = await _setup(integration_client, doc, LIMIT_TEXT)
    _page_listing(integration_client, third["artifact_id"])
    response = _take(integration_client, "accept_all", third)
    assert response.status_code == 413, response.text
    assert response.json()["detail"] == "Document too large"
    text = moved.read_text(encoding="utf-8")
    assert len(text) == MAX and text.startswith("Y") and text.endswith("zzX")
    assert _decisions(store, first, second, third) == ["accepted", None, None]