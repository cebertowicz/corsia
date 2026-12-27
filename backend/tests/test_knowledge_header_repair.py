"""Entries saved while the header was joined by hand get their id, tags and dates back, once, at startup."""
from __future__ import annotations

import os

import pytest

from memory import knowledge_base, knowledge_header_repair
from tests.test_knowledge_entry_metadata import TAGS
from tools.knowledge import WriteKnowledgeTool

CREATED, UPDATED = "2026-12-01T09:00:00.123456", "2026-12-02T09:00:00.654321"
REST = "\n# Tea\n\nLikes green tea.\r\n---\ntags: [#not a header]\n"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch, isolated_db):
    monkeypatch.setattr(knowledge_base, "KB_ROOT", tmp_path / "ws" / "memory" / "kb")
    facts = knowledge_base.KB_ROOT / "facts"
    facts.mkdir(parents=True)
    return facts


def _joined(tags: str, entry_id: str = "19110431") -> str:
    """An entry as a save wrote it before, its tags joined with a comma and a space."""
    return f"---\nid: {entry_id}\ncategory: facts\ntags: [{tags}]\ncreated_at: {CREATED}\nupdated_at: {UPDATED}\n---\n{REST}"


def _put(path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


async def test_a_damaged_entry_keeps_its_id_and_creation_date_when_it_is_next_saved(folder):
    _put(folder / "tea.md", _joined("#decision"))
    assert knowledge_base.list_entries()[0]["id"] == ""

    knowledge_header_repair.run_startup_repair()
    [entry] = knowledge_base.list_entries()
    assert (entry["id"], entry["tags"]) == ("19110431", ["#decision"])
    assert (entry["created_at"], entry["updated_at"]) == (CREATED, UPDATED)

    saved = await WriteKnowledgeTool().execute(title="Tea", body="Likes black tea.", category="facts", tags=["#decision"])
    assert "Knowledge entry updated (id: 19110431)" in saved
    assert knowledge_base.list_entries()[0]["created_at"] == CREATED


@pytest.mark.parametrize("tag", TAGS, ids=repr)
def test_every_awkward_tag_reads_back_and_the_rest_of_the_file_stays(folder, tag):
    path = folder / "tea.md"
    _put(path, _joined(f"home, {tag}, 01234567"))
    path.chmod(0o640)
    knowledge_header_repair.run_startup_repair()

    [entry] = knowledge_base.list_entries()
    # The old form kept no trace of these three: a comma, spaces at the ends, an empty tag.
    kept = {"a, b": ["a", "b"], " spaced ": ["spaced"], "": []}.get(tag, [tag])
    assert entry["tags"] == ["home", *kept, "01234567"]
    assert (entry["id"], entry["created_at"], entry["updated_at"]) == ("19110431", CREATED, UPDATED)
    assert path.read_bytes().endswith(f"\n---\n{REST}".encode())
    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("text", [
    _joined("timezone, 007, yes, café"),
    _joined("'re: launch', \"#a\", plain"),
    "---\nid: 1\ntags: [#a]\n---\n\n# Tea\n\nHi.",
    "# Tea\n\nNo header.",
    "---\nid: 1\ncategory: facts\ntags: [a] # mine\ncreated_at: 2026-12-01\nupdated_at: 2026-12-01\n---\n\n"
    + _joined("#a"),
    _joined("'#a', #b").replace(CREATED, f"'{CREATED}'").replace(UPDATED, f"'{UPDATED}'"),
], ids=["reads already", "quoted by hand", "not from a save", "no header", "an old entry quoted in the text",
        "saved since and broken by hand"])
def test_anything_else_is_left_as_it_is(folder, text):
    _put(folder / "tea.md", text)
    before = (folder / "tea.md").stat()
    knowledge_header_repair.run_startup_repair()
    assert (folder / "tea.md").read_bytes() == text.encode("utf-8")
    assert (folder / "tea.md").stat().st_ino == before.st_ino


def test_a_header_a_save_writes_now_is_never_repaired():
    header = knowledge_base.entry_header("19110431", "facts", TAGS, CREATED, UPDATED)
    assert knowledge_header_repair.repaired_text(header + REST) is None
    fixed = knowledge_header_repair.repaired_text(_joined("#decision"))
    assert fixed is not None and knowledge_header_repair.repaired_text(fixed) is None


def test_it_runs_once(folder):
    knowledge_header_repair.run_startup_repair()
    _put(folder / "tea.md", _joined("#decision"))
    knowledge_header_repair.run_startup_repair()
    assert (folder / "tea.md").read_bytes() == _joined("#decision").encode("utf-8")


def test_an_entry_it_cannot_repair_is_left_and_tried_again_at_the_next_start(folder, tmp_path):
    long_name = folder / f"{'a' * 79}-.md"  # a long title's file name can end in a dash
    _put(long_name, _joined("#decision"))
    _put(folder / "tea.md", _joined("#decision"))
    (folder / "notes.md").write_bytes(b"\xff not text")
    os.link(folder / "tea.md", tmp_path / "second-name.md")

    knowledge_header_repair.run_startup_repair()
    assert (folder / "tea.md").read_bytes() == _joined("#decision").encode("utf-8")
    assert b"'#decision'" in long_name.read_bytes()

    (tmp_path / "second-name.md").unlink()
    knowledge_header_repair.run_startup_repair()
    assert b"'#decision'" in (folder / "tea.md").read_bytes()

    # Nothing is left to try, so that was the last pass; a file that isn't text doesn't keep it going.
    _put(folder / "tea.md", _joined("#decision"))
    knowledge_header_repair.run_startup_repair()
    assert (folder / "tea.md").read_bytes() == _joined("#decision").encode("utf-8")


def test_startup_runs_it_and_a_failure_does_not_stop_the_start(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app_startup_workspace import initialize_workspace
    from tests.test_app_startup_workspace import _quiet_startup

    def fail():
        raise RuntimeError("repair failed")

    calls, messages = [], []
    _quiet_startup(monkeypatch, calls)
    monkeypatch.setattr(knowledge_header_repair, "run_startup_repair", fail)
    initialize_workspace(tmp_path, SimpleNamespace(exception=messages.append))
    assert messages == ["knowledge header repair failed; retrying next start"]
    assert ("assignment", tmp_path) in calls
