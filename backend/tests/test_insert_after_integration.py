"""End-to-end agent creation and decision on file-backed suggestions."""
import json
import sqlite3

import pytest

from delegation_docs_fixtures import _OWNER, _mk_thread, _registrable_roots, doc
from tools.artifacts import ArtifactRegisterTool
from tools.documents import DocCommentCreateTool, DocCommentUpdateTool


@pytest.mark.asyncio
@pytest.mark.parametrize("order, decisions, expected", [
    ([0, 1], ["accept", "accept"], "Heading one two\n"),
    ([1, 0], ["accept", "accept"], "Heading one two\n"),
    ([0, 1], ["reject", "accept"], "Heading two\n"),
    ([0, 1], ["accept", "reject"], "Heading one\n"),
])
async def test_two_insertions_are_independently_accepted(integration_client, doc, _registrable_roots, order, decisions, expected):
    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading\n", encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    created = []
    for replacement in (" one", " two"):
        result = await DocCommentCreateTool().execute(doc_path=str(moved), quote="Heading", replacement=replacement,
                                                       insert_after=True, _thread_id=owner)
        created.append(json.loads(result)["comment"])
    assert all(item["insert_after"] for item in created)
    for index, decision in zip(order, decisions):
        result = await DocCommentUpdateTool().execute(comment_id=created[index]["id"], decision=decision, _thread_id=owner)
        assert not result.startswith("Error"), result
    assert moved.read_text(encoding="utf-8") == expected


@pytest.mark.asyncio
async def test_two_accepts_at_once_land_in_order(integration_client, doc, _registrable_roots, monkeypatch):
    import asyncio

    from doceditor import live_suggestions

    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading\n", encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    created = []
    for replacement in (" one", " two"):
        result = await DocCommentCreateTool().execute(doc_path=str(moved), quote="Heading", replacement=replacement,
                                                       insert_after=True, _thread_id=owner)
        created.append(json.loads(result)["comment"])

    async def slow_legacy(*args, **kwargs):
        await asyncio.sleep(0.05)  # the other Accept gets to load its siblings meanwhile, unless it waits its turn
        return None

    monkeypatch.setattr(live_suggestions, "accept_live", slow_legacy)
    results = await asyncio.gather(*(
        DocCommentUpdateTool().execute(comment_id=item["id"], decision="accept", _thread_id=owner) for item in created))
    assert not any(result.startswith("Error") for result in results), results
    assert moved.read_text(encoding="utf-8") == "Heading one two\n"


@pytest.mark.asyncio
async def test_a_single_accept_and_a_batch_accept_at_once_land_in_order(integration_client, doc, _registrable_roots, monkeypatch):
    import asyncio

    from doceditor import live_suggestions

    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading\n", encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    created = []
    for replacement in (" one", " two"):
        result = await DocCommentCreateTool().execute(doc_path=str(moved), quote="Heading", replacement=replacement,
                                                       insert_after=True, _thread_id=owner)
        created.append(json.loads(result)["comment"])

    async def slow_legacy(*args, **kwargs):
        await asyncio.sleep(0.05)  # the batch gets to load its rows and siblings meanwhile, unless it waits its turn
        return None

    monkeypatch.setattr(live_suggestions, "accept_live", slow_legacy)
    await asyncio.gather(
        DocCommentUpdateTool().execute(comment_id=created[0]["id"], decision="accept", _thread_id=owner),
        DocCommentUpdateTool().execute(comment_id=created[1]["id"], decision="accept", all_from_author=True, _thread_id=owner))
    assert moved.read_text(encoding="utf-8") == "Heading one two\n"


@pytest.mark.asyncio
async def test_reject_does_not_read_accepted_siblings(integration_client, doc, _registrable_roots, monkeypatch):
    from doceditor import comments

    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading\n", encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    result = await DocCommentCreateTool().execute(doc_path=str(moved), quote="Heading", replacement=" fact",
                                                   insert_after=True, _thread_id=owner)
    comment = json.loads(result)["comment"]
    def unexpected_read(*args, **kwargs):
        raise AssertionError("reject read accepted siblings")
    monkeypatch.setattr(comments, "accepted_insertions", unexpected_read)
    result = await DocCommentUpdateTool().execute(comment_id=comment["id"], decision="reject", _thread_id=owner)
    assert not result.startswith("Error"), result
    assert moved.read_text(encoding="utf-8") == "Heading\n"


@pytest.mark.asyncio
async def test_accept_all_skips_insertion_inside_replacement_after_accepted_sibling(
    integration_client, doc, _registrable_roots,
):
    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading tail\n", encoding="utf-8")
    artifact = json.loads(await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner))["artifact"]["id"]
    tool = DocCommentCreateTool()
    siblings = []
    for text in (" one", " two"):
        result = await tool.execute(artifact_id=artifact, quote="Heading", replacement=text,
                                    insert_after=True, _thread_id=owner)
        siblings.append(json.loads(result)["comment"])
    accepted = await DocCommentUpdateTool().execute(comment_id=siblings[0]["id"], decision="accept", _thread_id=owner)
    assert not accepted.startswith("Error"), accepted
    result = await tool.execute(artifact_id=artifact, quote=" one tail", replacement=" replacement",
                                _thread_id=owner)
    replacement = json.loads(result)["comment"]

    response = integration_client.post(f"/api/artifacts/{artifact}/suggestions/accept-all", params={"token": _OWNER})
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] == [replacement["id"]]
    assert [item["id"] for item in response.json()["skipped"]] == [siblings[1]["id"]]
    assert moved.read_text(encoding="utf-8") == "Heading replacement\n"


@pytest.mark.asyncio
async def test_accept_all_keeps_both_insertions(integration_client, doc, _registrable_roots):
    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading\n", encoding="utf-8")
    artifact = json.loads(await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner))["artifact"]["id"]
    for replacement in (" one", " two"):
        result = await DocCommentCreateTool().execute(artifact_id=artifact, quote="Heading", replacement=replacement,
                                                       insert_after=True, _thread_id=owner)
        assert not result.startswith("Error"), result
    response = integration_client.post(f"/api/artifacts/{artifact}/suggestions/accept-all", params={"token": _OWNER})
    assert response.status_code == 200, response.text
    assert len(response.json()["accepted"]) == 2
    assert moved.read_text(encoding="utf-8") == "Heading one two\n"


async def _one_suggestion(client, doc, replacement=" one", insert_after=True):
    """A document reading "Heading" with one open suggestion on it."""
    owner = _mk_thread(client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading\n", encoding="utf-8")
    artifact = json.loads(await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner))["artifact"]["id"]
    created = json.loads(await DocCommentCreateTool().execute(
        doc_path=str(moved), quote="Heading", replacement=replacement, insert_after=insert_after, _thread_id=owner))["comment"]
    return owner, moved, artifact, created


def _decision_writes(allowed: bool) -> None:
    """Make every write of a suggestion's decision fail, as a database fault would, or work again."""
    from infra.database import get_db

    db = get_db()
    try:
        if allowed:
            db.execute("DROP TRIGGER refuse_decision")
        else:
            db.execute("CREATE TRIGGER refuse_decision BEFORE UPDATE OF decision ON doc_comments "
                       "WHEN NEW.decision IS NOT NULL BEGIN SELECT RAISE(ABORT, 'forced'); END")
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("first_bulk", [False, True])
@pytest.mark.parametrize("again_bulk", [False, True])
@pytest.mark.parametrize("replacement, insert_after, applied", [
    (" one", True, "Heading one\n"),
    ("Heading one", False, "Heading one\n"),  # what it wrote still holds the text it replaces
])
async def test_an_accept_whose_decision_was_not_saved_never_edits_twice(
        integration_client, doc, _registrable_roots, caplog, first_bulk, again_bulk, replacement, insert_after, applied):
    from doceditor import comments as store

    owner, moved, _artifact, created = await _one_suggestion(integration_client, doc, replacement, insert_after)

    async def decide(decision, bulk=False):
        return await DocCommentUpdateTool().execute(
            comment_id=created["id"], decision=decision, **({"all_from_author": True} if bulk else {}), _thread_id=owner)

    _decision_writes(allowed=False)
    try:
        answer = await decide("accept", first_bulk)
    finally:
        _decision_writes(allowed=True)
    # The text went back, so the error is the ordinary retry and the suggestion is still open.
    assert ("Couldn’t accept the suggestions. Try again." if first_bulk
            else "Couldn’t accept this suggestion. Try again.") in answer
    assert moved.read_text(encoding="utf-8") == "Heading\n"
    assert [record for record in caplog.records if "acceptance was not recorded" in record.getMessage()
            and created["id"] in record.getMessage()]

    async def accept_again():
        answer = await decide("accept", again_bulk)
        assert not answer.startswith("Error"), answer
        assert moved.read_text(encoding="utf-8") == applied
        assert store.get_comment(created["id"])["decision"] == "accepted"

    # Accepting again, single or bulk, puts the text in once.
    await accept_again()


def _locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


@pytest.mark.asyncio
@pytest.mark.parametrize("bulk", [False, True])
async def test_an_agent_accept_that_fails_right_after_the_file_is_written_never_edits_twice(
        integration_client, doc, _registrable_roots, monkeypatch, bulk):
    from registry import service

    owner, moved, _artifact, created = await _one_suggestion(integration_client, doc)

    async def accept():
        return await DocCommentUpdateTool().execute(
            comment_id=created["id"], decision="accept", **({"all_from_author": True} if bulk else {}), _thread_id=owner)

    with monkeypatch.context() as broken:
        broken.setattr(service, "register_write_strict", _locked)
        answer = await accept()
    # The registering failure also stops the put-back write's registration, but its bytes land and the
    # read-back sees them: the text is back and the error is the ordinary retry.
    assert ("Couldn’t accept the suggestions. Try again." if bulk
            else "Couldn’t accept this suggestion. Try again.") in answer
    assert moved.read_text(encoding="utf-8") == "Heading\n"
    assert not (await accept()).startswith("Error")
    assert moved.read_text(encoding="utf-8") == "Heading one\n"


@pytest.mark.asyncio
async def test_the_review_bars_accept_all_that_fails_before_its_decisions_never_edits_twice(
        integration_client, doc, _registrable_roots, monkeypatch):
    from doceditor import comment_batch_actions

    _owner, moved, artifact, created = await _one_suggestion(integration_client, doc)

    def accept_all():
        return integration_client.post(f"/api/artifacts/{artifact}/suggestions/accept-all", params={"token": _OWNER})

    with monkeypatch.context() as broken:
        broken.setattr(comment_batch_actions, "discard_new_edit_item", _locked)
        failed = accept_all()
    assert (failed.status_code, failed.json()["kind"]) == (409, "unrecorded")
    assert failed.json()["detail"] == "Couldn’t accept the suggestions. Try again."
    assert moved.read_text(encoding="utf-8") == "Heading\n"
    again = accept_all()
    assert again.status_code == 200, again.text
    assert again.json()["accepted"] == [created["id"]]
    assert moved.read_text(encoding="utf-8") == "Heading one\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["file", "decision"])
async def test_an_accept_cancelled_between_its_two_writes_never_edits_twice(
        integration_client, doc, _registrable_roots, monkeypatch, stage):
    import asyncio
    import threading

    from doceditor import comment_actions
    from registry import service

    owner, moved, _artifact, created = await _one_suggestion(integration_client, doc)
    written, let_go = threading.Event(), threading.Event()
    register = service.register_write_strict

    def slow_register(*args, **kwargs):
        written.set()
        assert let_go.wait(10)
        return register(*args, **kwargs)

    def slow_failure(*_args, **_kwargs):
        written.set()
        assert let_go.wait(10)
        _locked()

    def accept():
        return DocCommentUpdateTool().execute(comment_id=created["id"], decision="accept", _thread_id=owner)

    with monkeypatch.context() as slow:
        if stage == "file":
            slow.setattr(service, "register_write_strict", slow_register)
        else:
            slow.setattr(comment_actions, "record_decision", slow_failure)
        first = asyncio.create_task(accept())
        assert await asyncio.to_thread(written.wait, 10)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        let_go.set()
    # A cancelled accept is never put back: the text stays and a second Accept is refused with the
    # words that say the change is already in the document.
    assert "This change is already in the document" in await accept()
    assert moved.read_text(encoding="utf-8") == "Heading one\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("bulk", [False, True])
async def test_an_accept_refused_before_the_file_is_written_can_be_accepted_again(
        integration_client, doc, _registrable_roots, monkeypatch, bulk):
    from doceditor import document_save

    owner, moved, _artifact, created = await _one_suggestion(integration_client, doc)

    async def accept():
        return await DocCommentUpdateTool().execute(
            comment_id=created["id"], decision="accept", **({"all_from_author": True} if bulk else {}), _thread_id=owner)

    with monkeypatch.context() as broken:
        broken.setattr(document_save, "write_plain", _locked)
        with pytest.raises(sqlite3.OperationalError):
            await accept()
    assert moved.read_text(encoding="utf-8") == "Heading\n"
    assert not (await accept()).startswith("Error")
    assert moved.read_text(encoding="utf-8") == "Heading one\n"
