"""End-to-end agent creation and decision on file-backed suggestions."""
import json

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

    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text("Heading\n", encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    created = json.loads(await DocCommentCreateTool().execute(
        doc_path=str(moved), quote="Heading", replacement=replacement, insert_after=insert_after, _thread_id=owner))["comment"]

    async def decide(decision, bulk=False):
        return await DocCommentUpdateTool().execute(
            comment_id=created["id"], decision=decision, **({"all_from_author": True} if bulk else {}), _thread_id=owner)

    _decision_writes(allowed=False)
    try:
        assert "The edit was applied to the document, but the decision could not be recorded" in await decide("accept", first_bulk)
    finally:
        _decision_writes(allowed=True)
    assert moved.read_text(encoding="utf-8") == applied
    assert [record for record in caplog.records if "acceptance was not recorded" in record.getMessage()
            and created["id"] in record.getMessage()]

    async def accept_again():
        answer = await decide("accept", again_bulk)
        reason = json.loads(answer)["skipped"][0]["reason"] if again_bulk else answer
        assert "The edit was applied to the document, but the decision could not be recorded." in reason
        assert moved.read_text(encoding="utf-8") == applied
        assert store.get_comment(created["id"])["decision"] is None

    await accept_again()
    assert not (await decide("reject")).startswith("Error")
    assert store.get_comment(created["id"])["decision"] == "rejected"
    assert not (await DocCommentUpdateTool().execute(
        comment_id=created["id"], resolved=False, _thread_id=owner)).startswith("Error")
    await accept_again()
