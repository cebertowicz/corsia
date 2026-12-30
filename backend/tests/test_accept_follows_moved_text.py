"""Accepting suggestions one after another on a file nobody has open: each lands on the text it was made on."""
import hashlib
import itertools
import json
from pathlib import Path

import pytest

from delegation_docs_fixtures import _OWNER, _registrable_roots, doc  # noqa: F401
from test_insert_after_integration import _accept, _list_places, _suggest_after
from doceditor import agent_comment_writes, live_comments
from doceditor.comment_anchoring import anchored_threads
from doceditor.quote_anchor import anchor_context
from doceditor.suggestion_history_actions import transition_suggestion_history
from infra.database import get_db
from tests.test_document_health_events import _LivePage, _publish
from tests.test_shared_document_ownership import ownership_scope as ownership_scope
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


def _accept_all(integration_client, artifact_id):
    response = integration_client.post(f"/api/artifacts/{artifact_id}/suggestions/accept-all", params={"token": _OWNER})
    assert response.status_code == 200, response.text


def _forget_versions(artifact_id):
    """Leave the comments as they were written before each one kept the version it was made on."""
    db = get_db()
    try:
        db.execute("UPDATE doc_comments SET snapshot_id=NULL WHERE artifact_id=?", (artifact_id,))
        db.commit()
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
    _accept_all(integration_client, created[2]["artifact_id"])
    assert path.read_text(encoding="utf-8") == _CHANGED


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("together", [False, True])
async def test_suggestions_without_a_kept_version_all_land(integration_client, doc, _registrable_roots, listed, together):  # noqa: F811
    path, owner, created = await _suggest_after(integration_client, doc, "Heading\nTop\nHeading\n", [
        (words, "Heading", "Heading\nTop") for words in (" one", " two")])
    artifact_id = created[0]["artifact_id"]
    _forget_versions(artifact_id)
    if listed:
        await _list_places(artifact_id, path)
    await _accept(created[0], owner)
    if together:
        _accept_all(integration_client, artifact_id)
    else:
        await _accept(created[1], owner)
    assert path.read_text(encoding="utf-8") == "Heading one two\nTop\nHeading\n"


@pytest.mark.asyncio
async def test_a_suggestion_without_a_kept_version_follows_a_line_added_above(integration_client, doc, _registrable_roots):  # noqa: F811
    """The same words now stand at its stored place; the text around it says which ones it was made on."""
    path, owner, created = await _suggest_after(integration_client, doc, "Heading\nTop\nNote\n", [(" one", "Heading", None)])
    _forget_versions(created[0]["artifact_id"])
    path.write_text("Heading\nOther\nHeading\nTop\nNote\n", encoding="utf-8")
    await _accept(created[0], owner)
    assert path.read_text(encoding="utf-8") == "Heading\nOther\nHeading one\nTop\nNote\n"


@pytest.mark.asyncio
async def test_a_lost_suggestion_without_a_kept_version_stays_refused(integration_client, doc, _registrable_roots):  # noqa: F811
    """Two better matches are equally near, and its words stand at its stored place by chance: asking twice must not pick that."""
    path, owner, created = await _suggest_after(integration_client, doc, "Plan number\nHeading\nTop\n", [(" one", "Heading", None)])
    _forget_versions(created[0]["artifact_id"])
    now = "Heading\nTop\nHeading\nAbc\nHeading\nTop\n"
    path.write_text(now, encoding="utf-8")
    for _ in range(2):
        result = await DocCommentUpdateTool().execute(comment_id=created[0]["id"], decision="accept", _thread_id=owner)
        assert result.startswith("Error"), result
    assert path.read_text(encoding="utf-8") == now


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


def _set_place(comment, start, words, text):
    """Store the overlap a person's own suggestion, or one from before agents' overlaps were refused, can have."""
    prefix, suffix = anchor_context(text, start, start + len(words))
    db = get_db()
    try:
        db.execute("UPDATE doc_comments SET from_off=?, to_off=?, anchor_text=?, anchor_prefix=?, anchor_suffix=? WHERE id=?",
                   (start, start + len(words), words, prefix, suffix, comment["id"]))
        db.commit()
    finally:
        db.close()


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


async def _step(comment, direction, source, text, then=None, ids=None):
    """Undo or redo the accept of ``comment``, as the person's page does; ``ids`` are all it accepted together."""
    async def write(path, words, *_args, **_kwargs):
        Path(path).write_text(words, encoding="utf-8")
        if then is not None:
            await then()
        return {"revision": _digest(words)}

    db = get_db()
    try:
        event = db.execute("SELECT decision_event_id FROM doc_comments WHERE id=?", (comment["id"],)).fetchone()[0]
        user = db.execute("SELECT user_id FROM threads WHERE id=?", (comment["author_thread_id"],)).fetchone()[0]
    finally:
        db.close()
    await transition_suggestion_history(comment["artifact_id"], event, ids or [comment["id"]], direction, _digest(source), text,
                                        user_id=user, write=write)


_TWICE = "Status: Open Open\n"


async def _overlapping(integration_client, doc, first_words, first_new):
    """Two suggestions on the first "Open" of a line that has a second one; return the file, its owner and both."""
    path, owner, _ = await _suggest_after(integration_client, doc, _TWICE, [])
    first, second = await _suggest(path, owner, [("Status:", None, first_new, 0), ("Open Open", None, "Done", 8)])
    _set_place(first, _TWICE.index(first_words, 8), first_words, _TWICE)
    _set_place(second, 8, "Open", _TWICE)
    return path, owner, first, second


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("words, new, left", [("Open ", "", "Status: Open\n"), ("Open", "Shut", "Status: Shut Open\n"),
                                              ("n O", "Open", "Status: OpeOpenpen\n")])
async def test_a_suggestion_whose_words_an_accept_took_never_lands_on_another_copy(
        integration_client, doc, _registrable_roots, words, new, left, listed):  # noqa: F811
    path, owner, first, second = await _overlapping(integration_client, doc, words, new)
    await _accept(first, owner)
    assert path.read_text(encoding="utf-8") == left
    if listed:
        await _list_places(first["artifact_id"], path)
    refused = await DocCommentUpdateTool().execute(comment_id=second["id"], decision="accept", _thread_id=owner)
    assert refused.startswith("Error"), refused
    assert path.read_text(encoding="utf-8") == left


@pytest.mark.asyncio
@pytest.mark.parametrize("redone", [False, True])
async def test_undo_gives_the_words_back_and_redo_takes_them_again(integration_client, doc, _registrable_roots, redone):  # noqa: F811
    path, owner, first, second = await _overlapping(integration_client, doc, "Open ", "")
    await _accept(first, owner)
    await _step(first, "undo", "Status: Open\n", _TWICE)
    if redone:
        await _step(first, "redo", _TWICE, "Status: Open\n")
        refused = await DocCommentUpdateTool().execute(comment_id=second["id"], decision="accept", _thread_id=owner)
        assert refused.startswith("Error"), refused
        assert path.read_text(encoding="utf-8") == "Status: Open\n"
    else:
        await _accept(second, owner)
        assert path.read_text(encoding="utf-8") == "Status: Done Open\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["single", "batch", "redo"])
async def test_a_listing_between_the_write_and_the_decision_does_not_choose_the_place(
        integration_client, doc, _registrable_roots, monkeypatch, how):  # noqa: F811
    """The accept adds a second "Open" before the pending one; comparing the texts alone picks the new one."""
    before, after = "Status: Open tail\n", "Status: Open Open tail\n"
    path, owner, _ = await _suggest_after(integration_client, doc, before, [])
    first, second = await _suggest(path, owner, [("Status:", None, "Status: Open", 0), ("Open", None, "Done", 8)])
    if how == "redo":
        await _accept(first, owner)
        await _step(first, "undo", after, before)
    listed = []

    async def list_now():
        listed.append(await _list_places(first["artifact_id"], path))

    real = agent_comment_writes.agent_document_writer

    def writer_then_listing(*args):
        write = real(*args)

        async def write_then_list(*write_args, **kwargs):
            receipt = await write(*write_args, **kwargs)
            await list_now()
            return receipt
        return write_then_list

    if how == "redo":
        await _step(first, "redo", before, after, then=list_now)
    else:
        with monkeypatch.context() as patched:
            patched.setattr(agent_comment_writes, "agent_document_writer", writer_then_listing)
            if how == "single":
                await _accept(first, owner)
            else:
                _set_author(second, "someone else")
                result = await DocCommentUpdateTool().execute(
                    comment_id=first["id"], decision="accept", all_from_author=True, _thread_id=owner)
                assert not result.startswith("Error"), result
    assert len(listed) == 1 and path.read_text(encoding="utf-8") == after
    await _accept(second, owner)
    assert path.read_text(encoding="utf-8") == "Status: Open Done tail\n"


def _set_author(comment, author):
    db = get_db()
    try:
        db.execute("UPDATE doc_comments SET author=?, author_thread_id=NULL WHERE id=?", (author, comment["id"]))
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_page_opened_and_saved_after_the_accept_leaves_the_taken_suggestion_as_it_was(
        ownership_scope, tmp_path, monkeypatch):  # noqa: F811
    """Its empty place belongs to the older version, so a save of the open page neither moves it nor looks for its words."""
    from tests.test_document_live_file_tools import opened
    from tests.test_document_live_suggestions import typing

    manager, entry, _ = await opened(ownership_scope, tmp_path, monkeypatch)
    db, page = ownership_scope["db"], _LivePage(ownership_scope, entry)
    try:
        page.snapshot("a b b\nsecond\n")
        taken = page.anchor("b", 2, 2, replacement="c")
        page.snapshot("a b b\nsecond\n")
        moved = page.anchor("second", 4, 10)
        entry.live.forget_range(taken)
        older = db.execute("SELECT snapshot_id FROM doc_comments WHERE id=?", (taken,)).fetchone()[0]
        states = {row["id"]: row for row in (await live_comments.positions(entry, page.artifact_id, reload=True))["states"]}
        assert states[taken]["orphaned"] is True
        typing(entry, 0, insert="QQQ")
        await _publish(entry, ownership_scope, until=lambda: page.offset(moved) == (7, 13))
        assert page.offset(taken) == (2, 2)
        assert db.execute("SELECT snapshot_id FROM doc_comments WHERE id=?", (taken,)).fetchone()[0] == older
    finally:
        await manager.close()
