"""The knowledge tools follow a link only where the calling agent's own file tools could go."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from memory import knowledge_base
from tests.test_context_folder_links import ALPHA_AGENT, folders, read_only, world  # noqa: F401
from tools.knowledge import ListKnowledgeTool, SearchKnowledgeTool, WriteKnowledgeTool

CLOSED = ["other_project", "local_only", "state"]
WORD = "harbour"
ENTRY = f"---\ntags: [{WORD}-tag]\n---\n\n# Linked {WORD} title\n\nThe {WORD} opens at nine.\n"


@pytest.fixture(params=["ripgrep", "python"])
def searcher(request, monkeypatch):
    """Both ways a search reads the folder; the second is used where ripgrep isn't installed."""
    if request.param == "python":
        monkeypatch.setattr(knowledge_base, "_search_ripgrep", lambda *_args: None)
    return request.param


@pytest.fixture
def kb(folders, monkeypatch):  # noqa: F811
    root = folders.workspace / "memory" / "kb"
    (root / "facts").mkdir(parents=True)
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
    monkeypatch.setattr(knowledge_base, "_search_ripgrep", lambda _query, root, *_rest: read.append(root))
    monkeypatch.setattr(Path, "rglob", lambda root, _pattern: read.append(root) or [])

    await _search("entities")
    await _list("entities")
    assert read == []

    await _search("facts")
    await _list("facts")
    assert read == [kb / "facts"] * 3  # ripgrep, its fallback, and the list


async def test_a_linked_category_the_agent_can_open_hides_only_what_it_cannot(folders, kb, searcher):  # noqa: F811
    """The folder above every project opens; another project's files below it do not."""
    away = _away(folders, "other_project")
    (folders.workspace / "projects" / "alpha" / "ours.md").write_text(f"# Ours\n\n{WORD}\n", encoding="utf-8")
    (kb / "entities").symlink_to(folders.workspace / "projects")

    for reply in (await _search("entities"), await _list("entities")):
        assert "Ours" in reply
        assert "Linked" not in reply and str(away) not in reply


async def test_links_the_agent_can_open_still_work(folders, kb):  # noqa: F811
    away = _away(folders, "own_project")
    (kb / "facts" / "linked.md").symlink_to(away / "linked.md")
    (kb / "entities").symlink_to(away)

    assert f"Linked {WORD} title" in await _list("facts")
    assert "opens at nine" in await _search("entities")
    assert "entry updated" in await _save("Linked")
    assert "new body" in (away / "linked.md").read_text(encoding="utf-8")
    assert (kb / "facts" / "linked.md").is_symlink()
    assert "entry created" in await _save("Fresh", "entities")
    assert (away / "fresh.md").is_file()


@pytest.mark.parametrize("exists", [True, False], ids=["file", "no_file_yet"])
@pytest.mark.parametrize("target", CLOSED)
async def test_a_save_never_reaches_a_file_the_agent_cannot_change(folders, kb, target, exists):  # noqa: F811
    away = _away(folders, target)
    leads_to = away / ("linked.md" if exists else "missing.md")
    (kb / "facts" / "a-title.md").symlink_to(leads_to)

    reply = await _save("A title")

    assert reply.startswith("Error: ") and "use another title" in reply
    assert str(away) not in reply and leads_to.name not in reply
    assert {path.name: path.read_text(encoding="utf-8") for path in away.iterdir()} == {"linked.md": ENTRY}
    assert "entry created" in await _save("Another title")


@pytest.mark.parametrize("target", CLOSED)
async def test_a_save_into_a_linked_category_creates_nothing(folders, kb, target):  # noqa: F811
    away = _away(folders, target)
    (kb / "entities").symlink_to(away / "not-there")
    (kb / "decisions").symlink_to(away)

    for category in ("entities", "decisions"):
        assert (await _save("A title", category)).startswith("Error: ")
    assert [path.name for path in away.iterdir()] == ["linked.md"]


@pytest.mark.parametrize("target", ["managed", "checkout"])
async def test_a_file_the_agent_may_only_read_is_listed_and_not_saved_over(read_only, kb, target):  # noqa: F811
    file = read_only.targets[target]
    file.write_text(ENTRY, encoding="utf-8")
    (kb / "facts" / "linked.md").symlink_to(file)

    assert f"Linked {WORD} title" in await _list()
    assert (await _save("Linked")).startswith("Error: ")
    assert file.read_text(encoding="utf-8") == ENTRY


async def test_a_save_goes_to_the_file_that_was_judged(folders, kb, monkeypatch):  # noqa: F811
    """A link moved after the check is not followed."""
    ours, theirs = _away(folders, "own_project"), _away(folders, "other_project")
    link = kb / "facts" / "linked.md"
    link.symlink_to(ours / "linked.md")
    make_folder = knowledge_base._kb_dir

    def swapped(category):
        link.unlink()
        link.symlink_to(theirs / "linked.md")
        return make_folder(category)

    monkeypatch.setattr(knowledge_base, "_kb_dir", swapped)
    await _save("Linked")

    assert "new body" in (ours / "linked.md").read_text(encoding="utf-8")
    assert (theirs / "linked.md").read_text(encoding="utf-8") == ENTRY


async def test_a_call_with_no_thread_follows_no_link(folders, kb, searcher):  # noqa: F811
    away = _away(folders, "own_project")
    (kb / "facts" / "linked.md").symlink_to(away / "linked.md")
    (kb / "entities").symlink_to(away)

    assert "Linked" not in await _list(thread=None)
    assert "Linked" not in await _search(thread=None)
    assert "No knowledge entries found" in await _search("entities", thread=None)
    assert (await _save("Linked", thread=None)).startswith("Error: ")
    assert "entry updated" in await _save("Own", thread=None)


async def test_a_knowledge_folder_that_is_itself_a_link_still_works(folders, kb, searcher):  # noqa: F811
    """A person may keep the whole folder on another disk."""
    moved = folders.workspace.parent / f"{folders.workspace.name}-disk"
    kb.rename(moved)
    kb.symlink_to(moved)
    try:
        assert "Own entry" in await _search() and "Own entry" in await _search("facts")
        assert "Own entry" in await _list()
        assert "entry created" in await _save("On the disk")
        assert (moved / "facts" / "on-the-disk.md").is_file()
    finally:
        shutil.rmtree(moved)
