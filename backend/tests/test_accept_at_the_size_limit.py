"""Accepting suggestions on a document at the 1,000,000-byte limit, through Accept all
and accept-all-from-one-author, recording what today's code does.

The document is one byte under the limit; the first accept puts it exactly at it. The
remaining suggestions are then taken in one batch. This test pins the recorded status,
the file on disk, which suggestions were accepted and which were skipped, and each
suggestion's recorded decision.
"""

from __future__ import annotations

import json

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc  # noqa: F401 (fixture)
from tools.artifacts import ArtifactRegisterTool
from tools.documents import DocCommentCreateTool, DocCommentUpdateTool

MAX = 1_000_000
# One byte under the limit: Y, 999,996 p's, then aX.
START_TEXT = "Y" + "p" * (MAX - 4) + "aX"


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
    assert not result.startswith("Error"), result
    return json.loads(result)["comment"]


@pytest.mark.asyncio
@pytest.mark.parametrize("journey", ["accept_all", "all_from_author"])
async def test_accept_all_on_a_document_at_the_size_limit(integration_client, doc, _registrable_roots, journey):
    moved, owner = await _document(integration_client, doc, START_TEXT)
    assert len(moved.read_bytes()) == MAX - 1
    first = await _suggest(moved, owner, {"quote": "a", "replacement": "zz"})
    second = await _suggest(moved, owner, {"quote": "X", "replacement": "XX"})
    # The stored places, before anything is accepted.
    from doceditor import comments as store
    for comment, letter in ((first, "a"), (second, "X")):
        row = store.get_comment(comment["id"])
        text = moved.read_text(encoding="utf-8")
        assert text[row["from_off"]:row["to_off"]] == letter == row["anchor_text"]

    accepted_first = await DocCommentUpdateTool().execute(
        comment_id=first["id"], decision="accept", _thread_id=owner)
    assert not accepted_first.startswith("Error"), accepted_first
    assert len(moved.read_bytes()) == MAX

    third = await _suggest(moved, owner, {"quote": "Y", "replacement": "Z"})
    response = _take(integration_client, journey, third)

    body = response.json()
    text = moved.read_text(encoding="utf-8")
    # What the code does today: the same-size Z goes in, the file is exactly at the
    # limit, and the X suggestion — whose letter is still the document's last — is
    # skipped with the "no longer in the document" reason. See the task report.
    assert response.status_code == 200, response.text
    assert body["accepted"] == [third["id"]]
    assert [item["id"] for item in body["skipped"]] == [second["id"]]
    assert body["skipped"][0]["reason"].startswith("The text this suggestion replaces is no longer")
    assert len(text) == MAX and text.startswith("Z") and text.endswith("zzX")
    assert store.get_comment(first["id"])["decision"] == "accepted"
    assert store.get_comment(second["id"])["decision"] is None
    assert store.get_comment(third["id"])["decision"] == "accepted"


def _take(integration_client, journey, third):
    if journey == "accept_all":
        return integration_client.post(
            f"/api/artifacts/{third['artifact_id']}/suggestions/accept-all?token={_OWNER}")
    return integration_client.post(
        f"/api/comments/{third['id']}/decision?token={_OWNER}",
        json={"decision": "accept", "all_from_author": True})
