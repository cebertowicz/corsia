"""The knowledge tools read a link only where the agent's own file tools could, and save through none that leads out."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from infra.tool_result_errors import is_error_result
from memory import knowledge_base
from tests.event_routing_helpers import statements
from tests.test_context_folder_links import ALPHA_AGENT, folders, read_only, world  # noqa: F401
from tools.knowledge import ListKnowledgeTool, SearchKnowledgeTool, WriteKnowledgeTool

CLOSED = ["other_project", "local_only", "state", "outside"]
FOLDER_CLOSED = f"Error: {knowledge_base.FOLDER_CLOSED}"
WORD = "harbour"
ENTRY = f"---\ntags: [{WORD}-tag]\n---\n\n# Linked {WORD} title\n\nThe {WORD} opens at nine.\n"


@pytest.fixture(params=["ripgrep", "python"])
def searcher(request, monkeypatch):
    """Both ways a search reads the folder; the second is used where ripgrep isn't installed."""
    if request.param == "python":
        monkeypatch.setattr(knowledge_base, "_search_ripgrep", lambda *_args: None)
    return request.param


@pytest.fixture
def kb(folders, monkeypatch, tmp_path):  # noqa: F811
    from tools import sandbox_config

    root = folders.workspace / "memory" / "kb"
    (root / "facts").mkdir(parents=True)
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [folders.workspace])
    folders.targets["outside"] = tmp_path / "outside" / "doc.md"
    folders.targets["outside"].parent.mkdir()
    (root / "facts" / "own.md").write_text(f"# Own entry\n\nOur {WORD} note.\n", encoding="utf-8")
    monkeypatch.setattr(knowledge_base, "KB_ROOT", root)
    return root


def _away(world, target: str) -> Path:  # noqa: F811
    away = world.targets[target].parent / "away"
    away.mkdir()
    (away / "linked.md").write_text(ENTRY, encoding="utf-8")
    return away


async def _search(category=None, thread=ALPHA_AGENT, query=WORD) -> str:
    return await SearchKnowledgeTool().execute(query=query, category=category, _thread_id=thread)


async def _list(category=None, thread=ALPHA_AGENT) -> str:
    return await ListKnowledgeTool().execute(category=category, _thread_id=thread)


async def _save(title: str, category="facts", thread=ALPHA_AGENT) -> str:
    return await WriteKnowledgeTool().execute(title=title, body="new body", category=category, _thread_id=thread)


@pytest.mark.parametrize("target", CLOSED)
async def test_an_entry_linked_to_a_file_the_agent_cannot_open_is_left_out(folders, kb, searcher, target):  # noqa: F811
    away = _away(folders, target)
    (kb / "facts" / "linked.md").symlink_to(away / "linked.md")

    for reply in (await _search(), await _search("facts"), await _list(), await _list("facts")):
        assert "Own entry" in reply
        assert "Linked" not in reply and "opens at nine" not in reply and str(away) not in reply


async def test_an_entry_linked_to_a_file_that_is_not_markdown_is_left_out(folders, kb, searcher):  # noqa: F811
    settings = folders.workspace / "state" / "settings.json"
    settings.write_text(json.dumps({WORD: "made-up value"}), encoding="utf-8")
    (kb / "facts" / "settings.md").symlink_to(settings)

    assert "made-up value" not in await _search()
    assert "settings" not in await _list()


@pytest.mark.parametrize("target", CLOSED)
async def test_a_category_folder_linked_where_the_agent_cannot_go_is_empty(folders, kb, searcher, target):  # noqa: F811
    (kb / "entities").symlink_to(_away(folders, target))

    assert "No knowledge entries found" in await _search("entities")
    assert "No knowledge entries found" in await _list("entities")


@pytest.mark.parametrize("target", CLOSED)
async def test_a_closed_category_folder_is_never_read(folders, kb, monkeypatch, target):  # noqa: F811
    (kb / "entities").symlink_to(_away(folders, target))
    read = []
    monkeypatch.setattr(knowledge_base, "_search_ripgrep", lambda _query, root, *_rest: read.append(root[1]))
    monkeypatch.setattr(Path, "rglob", lambda root, _pattern: read.append(root) or [])

    await _search("entities")
    await _list("entities")
    assert read == []

    await _search("facts")
    await _list("facts")
    assert read == [(kb / "facts").resolve()] * 3  # ripgrep, its fallback, and the list


async def test_a_linked_category_the_agent_can_open_hides_only_what_it_cannot(folders, kb, searcher):  # noqa: F811
    """The folder above every project opens; another project's files below it do not."""
    away = _away(folders, "other_project")
    (folders.workspace / "projects" / "alpha" / "ours.md").write_text(f"# Ours\n\n{WORD}\n", encoding="utf-8")
    (kb / "entities").symlink_to(folders.workspace / "projects")

    for reply in (await _search("entities"), await _list("entities")):
        assert "Ours" in reply
        assert "Linked" not in reply and str(away) not in reply


async def test_an_entry_linked_to_a_file_the_agent_can_open_is_still_read(folders, kb, searcher):  # noqa: F811
    away = _away(folders, "own_project")
    (kb / "facts" / "linked.md").symlink_to(away / "linked.md")
    (kb / "entities").symlink_to(away)

    assert f"Linked {WORD} title" in await _list("facts")
    assert "opens at nine" in await _search("entities")


async def test_a_save_through_a_link_that_stays_in_the_folder_works(kb):
    (kb / "facts" / "other-name.md").symlink_to(kb / "facts" / "own.md")

    assert "entry updated" in await _save("Other name")
    assert "new body" in (kb / "facts" / "own.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("exists", [True, False], ids=["file", "no_file_yet"])
@pytest.mark.parametrize("target", [*CLOSED, "own_project"])
async def test_a_save_never_leaves_the_knowledge_folder(folders, kb, target, exists):  # noqa: F811
    away = _away(folders, target)
    leads_to = away / ("linked.md" if exists else "missing.md")
    (kb / "facts" / "a-title.md").symlink_to(leads_to)

    reply = await _save("A title")

    assert is_error_result(reply)
    assert "Edit the file it leads to with the file tools, or save under another title." in reply
    assert str(away) not in reply and leads_to.name not in reply
    assert {path.name: path.read_text(encoding="utf-8") for path in away.iterdir()} == {"linked.md": ENTRY}
    assert "entry created" in await _save("Another title")


@pytest.mark.parametrize("target", [*CLOSED, "own_project"])
async def test_a_save_into_a_linked_category_creates_nothing(folders, kb, target):  # noqa: F811
    away = _away(folders, target)
    (kb / "entities").symlink_to(away / "not-there")
    (kb / "decisions").symlink_to(away)

    for category in ("entities", "decisions"):
        reply = await _save("A title", category)
        assert is_error_result(reply) and "Save under another category" in reply and str(away) not in reply
    assert [path.name for path in away.iterdir()] == ["linked.md"]


@pytest.mark.parametrize("target", ["managed", "checkout"])
async def test_a_file_the_agent_may_only_read_is_listed_and_not_saved_over(read_only, kb, target):  # noqa: F811
    file = read_only.targets[target]
    file.write_text(ENTRY, encoding="utf-8")
    (kb / "facts" / "linked.md").symlink_to(file)

    assert f"Linked {WORD} title" in await _list()
    assert (await _save("Linked")).startswith("Error: ")
    assert file.read_text(encoding="utf-8") == ENTRY


@pytest.mark.parametrize("exists", [True, False], ids=["entry", "no_entry_yet"])
@pytest.mark.parametrize("swapped", ["file", "category"])
def test_a_link_put_there_after_the_check_is_not_saved_through(folders, kb, exists, swapped):  # noqa: F811
    away = _away(folders, "other_project")
    if exists:
        (kb / "facts" / "linked.md").write_text(ENTRY, encoding="utf-8")
    target = knowledge_base.entry_target("Linked", "facts", ALPHA_AGENT)
    if swapped == "file":
        (kb / "facts" / "linked.md").unlink(missing_ok=True)
        (kb / "facts" / "linked.md").symlink_to(away / "linked.md")
    else:
        (kb / "facts").rename(kb / "gone")
        (kb / "facts").symlink_to(away)

    with pytest.raises(PermissionError):
        knowledge_base.write_entry("Linked", "new body", "facts", target=target)
    assert [path.read_text(encoding="utf-8") for path in away.iterdir()] == [ENTRY]


@pytest.mark.parametrize("exists", [True, False], ids=["entry", "no_entry_yet"])
@pytest.mark.parametrize("swapped", ["file", "category"])
@pytest.mark.parametrize("after", [1, 2], ids=["first_read", "last_read"])
def test_a_link_put_there_after_the_old_text_was_read_is_not_saved_through(  # noqa: F811
    folders, kb, monkeypatch, after, exists, swapped,
):
    away = _away(folders, "other_project")
    entry = kb / "facts" / "linked.md"
    if exists:
        entry.write_text(ENTRY, encoding="utf-8")
    read, reads = knowledge_base._read, []

    def then_swapped(target):
        reads.append(target)
        try:
            return read(target)
        finally:
            if len(reads) != after:
                pass
            elif swapped == "file":
                entry.unlink(missing_ok=True)
                entry.symlink_to(away / "linked.md")
            else:
                (kb / "facts").rename(kb / "gone")
                (kb / "facts").symlink_to(away)

    monkeypatch.setattr(knowledge_base, "_read", then_swapped)
    with pytest.raises(PermissionError):
        knowledge_base.write_entry(
            "Linked", "new body", "facts", target=knowledge_base.entry_target("Linked", "facts", ALPHA_AGENT))
    assert len(reads) == 2
    assert [path.read_text(encoding="utf-8") for path in away.iterdir()] == [ENTRY]


def _swap(kb: Path, away: Path, swapped: str) -> None:
    """Put a link to ``away`` where the entry, or the category folder holding it, was."""
    entry = kb / "facts" / "linked.md"
    if swapped == "entry":
        entry.unlink()
        entry.symlink_to(away / "linked.md")
    else:
        (kb / "facts").rename(kb.parent / "gone")
        (kb / "facts").symlink_to(away)


@pytest.mark.parametrize("read", ["search", "list"])
@pytest.mark.parametrize("category", [None, "facts"])
@pytest.mark.parametrize("after", ["folder", "entries"])
@pytest.mark.parametrize("swapped", ["entry", "category"])
def test_a_link_put_there_after_a_check_is_not_read_through(  # noqa: F811
    folders, kb, searcher, monkeypatch, swapped, after, category, read,
):
    away = _away(folders, "other_project")
    entry = kb / "facts" / "linked.md"
    entry.write_text(f"# Before\n\n{WORD}\n", encoding="utf-8")
    checked = entry if after == "entries" else kb / category if category else kb
    opened, swaps = knowledge_base._opened, []

    def then_swapped(paths, *args, **kwargs):
        judged = opened(paths, *args, **kwargs)
        if checked in judged and not swaps:
            swaps.append(_swap(kb, away, swapped))
        return judged

    monkeypatch.setattr(knowledge_base, "_opened", then_swapped)
    found = (knowledge_base.search_entries(WORD, category, thread_id=ALPHA_AGENT) if read == "search"
             else knowledge_base.list_entries(category, thread_id=ALPHA_AGENT))

    assert swaps and "Linked" not in str(found) and "opens at nine" not in str(found)
    if swapped == "entry":
        assert [hit["title"] for hit in found] == ["Own entry"]


@pytest.mark.parametrize(("text", "shown"), [
    ("Nothing here.", {}), (f"Our {WORD} is closed.", {"Before": f"Our {WORD} is closed."}),
], ids=["no_match", "other_match"])
def test_only_text_the_entry_itself_holds_is_shown(folders, kb, monkeypatch, text, shown):  # noqa: F811
    """A link that is there only while ripgrep reads shows nothing of what it led to."""
    away = _away(folders, "other_project")
    entry = kb / "facts" / "linked.md"
    entry.write_text(f"# Before\n\n{text}\n", encoding="utf-8")
    run = subprocess.run

    def linked_meanwhile(command, **kwargs):
        # Named outright, because ripgrep skips a linked file it comes across in a folder.
        entry.rename(entry.with_suffix(".kept"))
        entry.symlink_to(away / "linked.md")
        try:
            done = run([*command, str(entry.resolve())], **kwargs)
            shown_as = os.fsencode(kb.resolve() / "facts" / "linked.md")
            done.stdout = done.stdout.replace(os.fsencode(entry.resolve()), shown_as)
            return done
        finally:
            entry.unlink()
            entry.with_suffix(".kept").rename(entry)

    monkeypatch.setattr(knowledge_base.subprocess, "run", linked_meanwhile)
    found = knowledge_base.search_entries(WORD, thread_id=ALPHA_AGENT)
    assert {hit["title"]: hit["snippet"] for hit in found} == {"Own entry": f"Our {WORD} note.", **shown}


async def test_an_entry_left_out_does_not_use_up_the_limit(folders, kb, searcher):  # noqa: F811
    for number in range(5):
        (kb / "facts" / f"a-{number}.md").write_bytes(WORD.encode() + b"\n\xff\n")

    assert [hit["title"] for hit in knowledge_base.search_entries(WORD, limit=1, thread_id=ALPHA_AGENT)] == ["Own entry"]


@pytest.mark.parametrize("text", [
    f"# Odd\n\npage\x0cat 10:30:00 {WORD}\n".encode(),
    f"# Odd\n\nMeet at\u2028noon 10:30:00 {WORD}\n".encode(),
    f"# Odd\n\npage\rat 10:30:00 {WORD}\n".encode(),
    f"\ufeff# Odd {WORD}\n\nbody\n".encode(),
], ids=["form_feed", "line_separator", "carriage_return", "byte_order_mark"])
async def test_an_entry_with_unusual_characters_is_found(folders, kb, searcher, text):  # noqa: F811
    (kb / "facts" / "odd.md").write_bytes(text)

    reply = await _search()
    assert "Found 2 knowledge" in reply and "Own entry" in reply
    if b"10:30" in text:
        assert f"10:30:00 {WORD}" in reply


@pytest.mark.parametrize(("name", "text"), [
    ("bad-bytes.md", f"# Bad\n\n{WORD} caf".encode() + b"\xe9\n"),
    ("two\nx:1:lines.md", f"# Odd\n\n{WORD}\n".encode()),
], ids=["not_utf8", "newline_in_name"])
async def test_one_odd_entry_does_not_stop_a_search(folders, kb, searcher, name, text):  # noqa: F811
    (kb / "facts" / name).write_bytes(text)

    assert "Own entry" in await _search()


async def test_a_workspace_with_a_colon_in_its_name_is_searched(folders, kb, searcher, monkeypatch):  # noqa: F811
    moved = folders.workspace / "a:1:b" / "memory" / "kb"
    moved.parent.mkdir(parents=True)
    kb.rename(moved)
    monkeypatch.setattr(knowledge_base, "KB_ROOT", moved)

    assert "Own entry" in await _search()


async def test_no_log_or_failed_save_names_where_a_link_leads(folders, kb, searcher):  # noqa: F811
    from loguru import logger

    away = _away(folders, "own_project")
    (kb / "facts" / "folder.md").symlink_to(away)
    (kb / "facts" / "gone.md").symlink_to(away / "missing.md")
    _move(kb / "facts", kb / "moved-facts")
    (kb / "moved-facts" / "a-title.md").mkdir()
    logged = []
    sink = logger.add(logged.append, level="DEBUG")
    try:
        await _list("facts")
        reply = await _save("A title")
    finally:
        logger.remove(sink)

    assert is_error_result(reply) and "save under another title." in reply and "/" not in reply
    assert "load failed" in "".join(logged)
    for told in ("moved-facts", str(away), "missing.md"):
        assert told not in "".join(logged)


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write a read-only file")
@pytest.mark.parametrize(("closed", "title", "category"), [
    ("facts/own.md", "Own", "facts"), ("facts", "New", "facts"), (".", "New", "entities"),
], ids=["entry", "category", "knowledge_folder"])
async def test_a_save_without_permission_says_so(folders, kb, closed, title, category):  # noqa: F811
    from loguru import logger

    logged = []
    sink = logger.add(logged.append, level="WARNING")
    mode = (kb / closed).stat().st_mode
    (kb / closed).chmod(mode & ~0o222)
    try:
        reply = await _save(title, category)
    finally:
        (kb / closed).chmod(mode)
        logger.remove(sink)

    assert is_error_result(reply)
    assert reply == "Error writing knowledge entry: Permission denied, at the entry's file or its folder under memory/kb."
    assert f"save failed in {category}: Permission denied" in "".join(logged)
    assert str(kb) not in "".join(logged) and str(kb.resolve()) not in "".join(logged)


@pytest.mark.parametrize("swapped", ["entry", "category"])
async def test_a_save_stopped_by_a_new_link_says_to_try_again(folders, kb, monkeypatch, swapped):  # noqa: F811
    away = _away(folders, "other_project")
    (kb / "facts" / "linked.md").write_text(ENTRY, encoding="utf-8")
    judge = knowledge_base.entry_target

    def then_swapped(*args):
        target = judge(*args)
        _swap(kb, away, swapped)
        return target

    monkeypatch.setattr(knowledge_base, "entry_target", then_swapped)
    reply = await _save("Linked")
    assert is_error_result(reply) and "was changed just now. Try again" in reply and "/" not in reply


@pytest.mark.parametrize("read", [_search, _list])
async def test_the_database_reads_do_not_grow_with_the_folders(  # noqa: F811
    folders, kb, searcher, monkeypatch, tmp_path, read,
):
    """None without a link. With one, two readings of what the agent may open: the folder, then its entries."""
    from tools import sandbox_config

    with statements() as plain:
        await read()
    assert plain == []

    away = tmp_path / "allowed"
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [folders.workspace, away])
    counts = []
    for folder in range(12):
        (away / str(folder)).mkdir(parents=True)
        (away / str(folder) / "linked.md").write_text(ENTRY, encoding="utf-8")
        if folder == 0:
            (kb / "entities").symlink_to(away)
        if folder in (0, 11):
            with statements() as seen:
                assert "Linked" in await read("entities")
            counts.append(len(seen))
            assert _fences(seen) == 2
    assert counts[0] == counts[1]


def _fences(seen: list[str]) -> int:
    """How often the statements worked out what the agent may open."""
    return sum("FROM threads WHERE project_id IS NULL" in text for text in seen)


@pytest.mark.parametrize("read", [_search, _list])
@pytest.mark.parametrize("category", [None, "facts"])
async def test_a_linked_knowledge_folder_is_judged_twice_at_most(folders, kb, searcher, read, category):  # noqa: F811
    """Once for the folder and the category together, and once for the entries."""
    _move(kb, folders.workspace / "projects" / "alpha" / "moved")

    with statements() as seen:
        assert "Own entry" in await read(category)
    assert _fences(seen) == 2


async def test_an_entry_with_a_second_name_is_not_saved_over(folders, kb):  # noqa: F811
    away = _away(folders, "other_project")
    os.link(away / "linked.md", kb / "facts" / "linked.md")

    reply = await _save("Linked")

    assert is_error_result(reply) and "hard link" in reply and "Save under another title." in reply
    assert "/" not in reply
    assert (away / "linked.md").read_text(encoding="utf-8") == ENTRY


async def test_comment_adoption_is_given_the_file_that_is_saved(folders, kb, monkeypatch):  # noqa: F811
    from doceditor import comment_snapshots

    kept = []
    monkeypatch.setattr(comment_snapshots, "adopt_before_write", lambda path, **_kwargs: kept.append(path))
    (kb / "facts" / "other-name.md").symlink_to(kb / "facts" / "own.md")

    await _save("Other name")
    assert kept == [(kb / "facts" / "own.md").resolve()]


@pytest.mark.parametrize("gone", ["kb", "memory"])
async def test_a_missing_knowledge_folder_is_empty_and_the_first_save_makes_it(folders, kb, searcher, gone):  # noqa: F811
    (kb if gone == "kb" else kb.parent).rename(folders.workspace / "old")

    for reply in (await _search(), await _search("facts"), await _list(), await _list("facts")):
        assert reply.startswith("No knowledge entries found")
    assert not kb.exists()
    assert "entry created" in await _save("First")
    assert "First" in await _list()


async def test_a_workspace_reached_through_a_link_works(folders, kb, searcher, monkeypatch, tmp_path):  # noqa: F811
    (tmp_path / "way-in").symlink_to(folders.workspace)
    monkeypatch.setattr(knowledge_base, "KB_ROOT", tmp_path / "way-in" / "memory" / "kb")

    assert "Own entry" in await _search() and "Own entry" in await _search("facts")
    assert "Own entry" in await _list()
    assert "entry updated" in await _save("Own")
    assert "entry created" in await _save("Another", "entities")


async def test_a_call_with_no_thread_follows_no_link(folders, kb, searcher):  # noqa: F811
    away = _away(folders, "own_project")
    (kb / "facts" / "linked.md").symlink_to(away / "linked.md")
    (kb / "entities").symlink_to(away)

    assert "Linked" not in await _list(thread=None)
    assert "Linked" not in await _search(thread=None)
    assert "No knowledge entries found" in await _search("entities", thread=None)
    assert (await _save("Linked", thread=None)).startswith("Error: ")
    assert "entry updated" in await _save("Own", thread=None)


def _move(folder: Path, to: Path) -> None:
    shutil.move(folder, to)  # The two may be on different disks, where a rename fails.
    folder.symlink_to(to)


@pytest.mark.parametrize("linked", ["kb", "memory"])
async def test_a_knowledge_folder_linked_to_a_place_the_agent_can_open_works(folders, kb, searcher, linked):  # noqa: F811
    _move(kb if linked == "kb" else kb.parent, folders.workspace / "projects" / "alpha" / "moved")

    assert "Own entry" in await _search() and "Own entry" in await _search("facts")
    assert "Own entry" in await _list()
    assert "entry created" in await _save("In the new place")
    assert (kb / "facts" / "in-the-new-place.md").is_file()


@pytest.mark.parametrize("linked", ["kb", "memory"])
@pytest.mark.parametrize("target", CLOSED)
async def test_a_knowledge_folder_linked_to_a_closed_place_says_so(folders, kb, searcher, target, linked):  # noqa: F811
    moved = folders.targets[target].parent / "moved"
    _move(kb if linked == "kb" else kb.parent, moved)
    before = sorted(moved.rglob("*"))

    for reply in (await _search(), await _search("facts"), await _list(), await _save("Own entry")):
        assert is_error_result(reply) and reply == FOLDER_CLOSED
    assert sorted(moved.rglob("*")) == before


async def test_a_knowledge_folder_out_of_the_workspace_is_closed_even_where_the_tools_may_go(  # noqa: F811
    folders, kb, searcher, monkeypatch, tmp_path,
):
    """A file there can still be opened by name; the folder as a whole has to be in the workspace."""
    from tools import sandbox_config

    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [folders.workspace, tmp_path / "outside"])
    _move(kb, tmp_path / "outside" / "moved")

    for reply in (await _search(), await _list(), await _save("Own entry")):
        assert reply == FOLDER_CLOSED


@pytest.mark.parametrize("target", ["managed", "checkout"])
async def test_a_knowledge_folder_linked_to_a_place_the_agent_may_only_read_takes_no_save(read_only, kb, target):  # noqa: F811
    moved = read_only.targets[target].parent / "moved"
    _move(kb, moved)

    assert "Own entry" in await _list()
    assert await _save("Another") == FOLDER_CLOSED
    assert [path.name for path in (moved / "facts").iterdir()] == ["own.md"]
