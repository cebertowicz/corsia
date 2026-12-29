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


async def _suggest_after(integration_client, doc, before, suggestions):
    """Write ``before`` and suggest each (words, quote, near) as an insertion; return the file, its owner and the comments."""
    owner = _mk_thread(integration_client, _OWNER, title="Owner")
    moved = doc.parent / ".threads" / owner / doc.name
    moved.parent.mkdir(parents=True)
    doc.rename(moved)
    moved.write_text(before, encoding="utf-8")
    await ArtifactRegisterTool().execute(path=str(moved), _thread_id=owner)
    created = []
    for replacement, quote, near in suggestions:
        result = await DocCommentCreateTool().execute(doc_path=str(moved), quote=quote, near=near, replacement=replacement,
                                                       insert_after=True, _thread_id=owner)
        created.append(json.loads(result)["comment"])
    return moved, owner, created


async def _accept(item, owner):
    result = await DocCommentUpdateTool().execute(comment_id=item["id"], decision="accept", _thread_id=owner)
    assert not result.startswith("Error"), result


async def _list_places(artifact_id, path):
    """List the comments as an open page does; return the text each one's stored place now covers."""
    from doceditor.comment_anchoring import anchored_threads
    from infra.database import get_db
    from infra.db_async import run_in_db

    def listed():
        db = get_db()
        try:
            assert anchored_threads(artifact_id, str(path), db)[1]
            text = path.read_text(encoding="utf-8")
            return {row["id"]: (row["from_off"], text[row["from_off"]:row["to_off"]]) for row in db.execute(
                "SELECT id, from_off, to_off FROM doc_comments WHERE artifact_id=?", (artifact_id,))}
        finally:
            db.close()

    return await run_in_db(listed)


@pytest.mark.asyncio
@pytest.mark.parametrize("before, edited, quote, near, additions, expected", [
    ("Top\nHeading\nEnd\n", ("Top\n", "Top\nExtra\n"), "Heading", None, (" one", " two", " three"),
     "Top\nExtra\nHeading one two three\nEnd\n"),
    ("| Name |\n| --- |\n| Alpha |\n| Delta |\n", ("| --- |\n", "| --- |\n| Aaron |\n"), "| Alpha |", None,
     ("\n| Bravo |", "\n| Coco |", "\n| Dora |"),
     "| Name |\n| --- |\n| Aaron |\n| Alpha |\n| Bravo |\n| Coco |\n| Dora |\n| Delta |\n"),
    ("Heading one\nBetween\nHeading\nEnd\n", ("Between\n", "Between\nExtra\n"), "Heading", "Between\nHeading",
     (" one", " two", " three"), "Heading one\nBetween\nExtra\nHeading one two three\nEnd\n"),
])
async def test_insertions_land_in_order_after_an_outside_edit_above_the_quote(
        integration_client, doc, _registrable_roots, before, edited, quote, near, additions, expected):
    """The accepted insertion's place follows its quote through the edit, so the next ones still go after it."""
    moved, owner, created = await _suggest_after(
        integration_client, doc, before, [(words, quote, near) for words in additions])
    await _accept(created[0], owner)
    moved.write_text(moved.read_text(encoding="utf-8").replace(*edited, 1), encoding="utf-8")
    places = await _list_places(created[0]["artifact_id"], moved)
    assert places[created[0]["id"]] == places[created[1]["id"]]
    assert places[created[0]["id"]][1] == quote
    for item in created[1:]:
        await _accept(item, owner)
    assert moved.read_text(encoding="utf-8") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", ["never", "before", "after", "both"])
async def test_an_insertion_deleted_with_its_line_is_not_counted_elsewhere(
        integration_client, doc, _registrable_roots, listed):
    """The first heading always had the same words after it; the accepted ones went with the last heading's line."""
    moved, owner, created = await _suggest_after(integration_client, doc, "Heading one\nBetween\nHeading\n", [
        (" one", "Heading", "Between\nHeading"), (" two", "Heading", "Heading one")])
    await _accept(created[0], owner)
    assert moved.read_text(encoding="utf-8") == "Heading one\nBetween\nHeading one\n"
    if listed in ("before", "both"):
        await _list_places(created[0]["artifact_id"], moved)
    moved.write_text("Heading one\nBetween\n", encoding="utf-8")
    if listed in ("after", "both"):
        await _list_places(created[0]["artifact_id"], moved)
    await _accept(created[1], owner)
    assert moved.read_text(encoding="utf-8") == "Heading two one\nBetween\n"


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
