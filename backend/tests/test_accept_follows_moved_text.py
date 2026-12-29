"""Accepting suggestions one after another on a file nobody has open: each lands on the text it was made on."""
import itertools
import json

import pytest

from delegation_docs_fixtures import _OWNER, _registrable_roots, doc  # noqa: F401
from test_insert_after_integration import _accept, _list_places, _suggest_after
from doceditor.comment_anchoring import anchored_threads
from infra.database import get_db
from tools.documents import DocCommentCreateTool, DocCommentUpdateTool

_SECTION = "# {}\n- Status: Open\n- Reviewed by the whole team\n\n"
_PLAN, _BUDGET, _VENUE = (_SECTION.format(name) for name in ("Plan", "Budget", "Venue"))
_DOC = _PLAN + _BUDGET + _VENUE
_CHANGED = _PLAN + "# Budget 2027\n- Status: Done\n- Reviewed by the finance team\n\n" + _VENUE


async def _suggest(path, owner, replacements):
    """Suggest each (quote, near, new words, offset), checking it was made at that offset; return the comments."""
    created = []
    for quote, near, words, offset in replacements:
        result = await DocCommentCreateTool().execute(
            doc_path=str(path), quote=quote, near=near, replacement=words, _thread_id=owner)
        created.append(json.loads(result)["comment"])
        assert created[-1]["from_off"] == offset
    return created


def _refusals(artifact_id):
    db = get_db()
    try:
        return [(facts["comment_id"], facts["words"]) for facts in (json.loads(row[0]) for row in db.execute(
            "SELECT attributes FROM outcome_events WHERE event_name='document.suggestion.accept_refused'"))
            if facts["artifact_id"] == artifact_id]
    finally:
        db.close()


async def _budget_suggestions(integration_client, doc):
    path, owner, _ = await _suggest_after(integration_client, doc, _DOC, [])
    budget = len(_PLAN)
    return path, owner, await _suggest(path, owner, [
        ("# Budget", None, "# Budget 2027", budget),
        ("whole team", "team\n\n# Venue", "finance team", budget + _BUDGET.index("whole team")),
        ("Open", "Budget\n- Status", "Done", budget + _BUDGET.index("Open")),
    ])


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
async def test_each_accept_lands_in_its_own_section(integration_client, doc, _registrable_roots, order, listed):  # noqa: F811
    path, owner, created = await _budget_suggestions(integration_client, doc)
    for index in order:
        await _accept(created[index], owner)
        if listed:
            await _list_places(created[0]["artifact_id"], path)
    assert path.read_text(encoding="utf-8") == _CHANGED


@pytest.mark.asyncio
async def test_accept_all_after_single_accepts_lands_in_its_own_section(integration_client, doc, _registrable_roots):  # noqa: F811
    path, owner, created = await _budget_suggestions(integration_client, doc)
    for item in created[:2]:
        await _accept(item, owner)
    response = integration_client.post(f"/api/artifacts/{created[2]['artifact_id']}/suggestions/accept-all", params={"token": _OWNER})
    assert response.status_code == 200, response.text
    assert path.read_text(encoding="utf-8") == _CHANGED


@pytest.mark.asyncio
async def test_a_suggestion_between_two_accepted_ones_is_not_refused(integration_client, doc, _registrable_roots):  # noqa: F811
    before = "".join(f"# {name}\n\n- Status: Open\n- Owner: {who}\n\n"
                     for name, who in (("Plan", "Ana"), ("Budget", "Ben"), ("Venue", "Cy")))
    path, owner, _ = await _suggest_after(integration_client, doc, before, [])
    created = await _suggest(path, owner, [
        ("Ben", None, "Bea", before.index("Ben")),
        ("Budget", None, "Budget 2027", before.index("Budget")),
        ("Open", "Open\n- Owner: Ben", "Done", before.index("Open\n- Owner: Ben")),
    ])
    for item in created:
        await _accept(item, owner)
    assert path.read_text(encoding="utf-8") == before.replace("Budget", "Budget 2027").replace(
        "Open\n- Owner: Ben", "Done\n- Owner: Bea")


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", ["", _BUDGET.replace("Open", "Late")])
async def test_a_suggestion_whose_text_is_gone_is_refused(integration_client, doc, _registrable_roots, edited):  # noqa: F811
    """The same words with the same surroundings still stand in the other sections; none of them is taken."""
    path, owner, created = await _budget_suggestions(integration_client, doc)
    now = _DOC.replace(_BUDGET, edited)
    path.write_text(now, encoding="utf-8")
    result = await DocCommentUpdateTool().execute(comment_id=created[2]["id"], decision="accept", _thread_id=owner)
    assert result.startswith("Error"), result
    assert path.read_text(encoding="utf-8") == now


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
async def test_a_later_insertion_follows_the_older_one_where_the_words_repeat(
        integration_client, doc, _registrable_roots, order, listed):  # noqa: F811
    last = " one\nHeading one"
    path, owner, created = await _suggest_after(integration_client, doc, "Heading\nTop\n one\nHeading one\n", [
        (" one", "Heading", "Heading\nTop"), (" two", "Heading", last), (" six", "Heading", last)])
    for index in (*order, 2):
        if listed:
            await _list_places(created[0]["artifact_id"], path)
        await _accept(created[index], owner)
    assert path.read_text(encoding="utf-8") == "Heading one\nTop\n one\nHeading two six one\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("moved_by", ["", "Written elsewhere 🚀\n"])
async def test_two_suggestions_on_one_repeated_line_both_land(
        integration_client, doc, _registrable_roots, order, listed, moved_by):  # noqa: F811
    line = "- Status: Open, owner Ana\n"
    before = "".join(f"# {name}\n{line}\n" for name in ("Plan", "Budget", "Venue"))
    base = before.index("# Budget")
    path, owner, _ = await _suggest_after(integration_client, doc, before, [])
    created = await _suggest(path, owner, [
        ("Open", "Open, owner Ana\n\n# Venue", "Done", before.index("Open", base)),
        ("Ana", "Ana\n\n# Venue", "Ben", before.index("Ana", base)),
    ])
    await _accept(created[order[0]], owner)
    path.write_text(moved_by + path.read_text(encoding="utf-8"), encoding="utf-8")
    if listed:
        await _list_places(created[0]["artifact_id"], path)
    await _accept(created[order[1]], owner)
    assert path.read_text(encoding="utf-8") == moved_by + before.replace(
        f"# Budget\n{line}", "# Budget\n- Status: Done, owner Ben\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("whole_batch", [False, True])
async def test_an_accept_keeps_the_other_comments_on_their_words(integration_client, doc, _registrable_roots, whole_batch):  # noqa: F811
    """An accept moves a plain comment on the same repeated line by its own edit, not by comparing the two texts."""
    path, owner, created = await _budget_suggestions(integration_client, doc)
    result = await DocCommentCreateTool().execute(
        doc_path=str(path), quote="Status", near="Status: Open\n- Reviewed by the whole team\n\n# Venue",
        body="Who sets this?", _thread_id=owner)
    comment = json.loads(result)["comment"]
    if whole_batch:
        result = await DocCommentUpdateTool().execute(
            comment_id=created[0]["id"], decision="accept", all_from_author=True, _thread_id=owner)
        assert not result.startswith("Error"), result
    else:
        for item in created:
            await _accept(item, owner)
    assert path.read_text(encoding="utf-8") == _CHANGED
    db = get_db()
    try:
        row = db.execute("SELECT c.from_off, s.text FROM doc_comments c JOIN doc_comment_snapshots s ON s.id=c.snapshot_id "
                         "WHERE c.id=?", (comment["id"],)).fetchone()
        listed = {item["id"]: item for item in anchored_threads(comment["artifact_id"], str(path), db)[0]}[comment["id"]]
    finally:
        db.close()
    expected = _CHANGED.index("Status", _CHANGED.index("# Budget"))
    assert tuple(row) == (expected, _CHANGED.encode("utf-8"))
    assert listed["from_off"] == expected and not listed.get("orphaned")


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("removed", [0, 1])
async def test_when_one_of_two_equal_lines_is_removed_only_the_other_ones_suggestion_lands(
        integration_client, doc, _registrable_roots, removed, listed):  # noqa: F811
    lines = ["Plan\n", "Status: Open\n", "Budget\n", "Status: Open\n", "Venue\n"]
    path, owner, _ = await _suggest_after(integration_client, doc, "".join(lines), [])
    created = await _suggest(path, owner, [
        ("Open", "Plan\nStatus: Open", "Done", len("Plan\nStatus: ")),
        ("Open", "Open\nVenue", "Late", len("Plan\nStatus: Open\nBudget\nStatus: "))])
    del lines[1 + 2 * removed]
    path.write_text("".join(lines), encoding="utf-8")
    if listed:
        await _list_places(created[0]["artifact_id"], path)
    gone = await DocCommentUpdateTool().execute(comment_id=created[removed]["id"], decision="accept", _thread_id=owner)
    assert gone.startswith("Error"), gone
    assert path.read_text(encoding="utf-8") == "".join(lines)
    assert _refusals(created[0]["artifact_id"]) == [(created[removed]["id"], "in_file")]
    await _accept(created[1 - removed], owner)
    assert path.read_text(encoding="utf-8") == "".join(lines).replace("Open", "Late" if removed == 0 else "Done")
    assert len(_refusals(created[0]["artifact_id"])) == 1


@pytest.mark.asyncio
async def test_a_refused_accept_is_recorded_once_with_whether_its_words_are_left(
        integration_client, doc, _registrable_roots):  # noqa: F811
    path, owner, created = await _budget_suggestions(integration_client, doc)
    path.write_text("Rewritten\n", encoding="utf-8")
    for _ in range(2):
        result = await DocCommentUpdateTool().execute(comment_id=created[2]["id"], decision="accept", _thread_id=owner)
        assert result.startswith("Error"), result
    assert _refusals(created[0]["artifact_id"]) == [(created[2]["id"], "gone")]
