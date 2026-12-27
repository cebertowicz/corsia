"""A knowledge entry's id, tags and dates read back exactly as they were saved."""
from __future__ import annotations

import uuid

import pytest

from memory import knowledge_base
from tools.knowledge import ListKnowledgeTool, WriteKnowledgeTool

TAGS = [
    "#decision", "@home", "*urgent", "!now", "&co", "%", "`code`", "a]b", "[draft", "{x}", "re: launch", "a, b", "- item",
    "ends:", "yes", "null", "~", "007", "1.0", "2026-12-27", "it's \"quoted\"", "back\\slash", "café ☕", " spaced ", "", "---",
    "two\nlines", "a\n---\nb", "a\x85b", "it's \x85\"b\"\x85",
]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_base, "KB_ROOT", tmp_path / "memory" / "kb")
    return knowledge_base.KB_ROOT / "facts"


async def _save(body: str = "Likes green tea.", tags: list[str] | None = None) -> str:
    return await WriteKnowledgeTool().execute(title="Tea", body=body, category="facts", tags=tags)


@pytest.mark.parametrize("tags", [*([tag] for tag in TAGS), TAGS, []], ids=repr)
async def test_any_tag_reads_back_as_saved(tags):
    await _save(tags=tags)
    [first] = knowledge_base.list_entries()
    await _save("Likes black tea.", tags)
    [second] = knowledge_base.list_entries()

    assert first["tags"] == second["tags"] == tags
    assert first["title"] == "Tea"
    assert first["id"] and second["id"] == first["id"]
    assert first["created_at"] and second["created_at"] == first["created_at"]
    assert second["updated_at"] > first["updated_at"]


@pytest.mark.parametrize("entry_id", ["01234567", "12345678", "1234e567", "00000000"])
async def test_an_id_of_digits_stays_as_it_was(monkeypatch, entry_id):
    monkeypatch.setattr(knowledge_base.uuid, "uuid4", lambda: uuid.UUID(entry_id + "0" * 24))
    created = await _save()
    updated = await _save("Likes black tea.")

    assert f"(id: {entry_id})" in created and f"(id: {entry_id})" in updated
    assert knowledge_base.list_entries()[0]["id"] == entry_id


async def test_an_entry_saved_before_reads_as_it_was_written(folder):
    folder.mkdir(parents=True)
    (folder / "tea.md").write_text(
        "---\nid: 01234567\ncategory: facts\ntags: [yes, 007, timezone]\n"
        "created_at: 2026-12-01T09:00:00.123456\nupdated_at: 2026-12-02T09:00:00\n---\n\n# Tea\n\nLikes green tea.\n",
        encoding="utf-8",
    )
    [entry] = knowledge_base.list_entries()
    assert (entry["id"], entry["tags"]) == ("01234567", ["yes", "007", "timezone"])
    assert (entry["created_at"], entry["updated_at"]) == ("2026-12-01T09:00:00.123456", "2026-12-02T09:00:00")

    assert "Knowledge entry updated (id: 01234567)" in await _save("Likes black tea.")
    assert knowledge_base.list_entries()[0]["created_at"] == "2026-12-01T09:00:00.123456"


async def test_the_header_keeps_its_order_with_the_tags_on_one_line(folder):
    more = [f"topic {n}" for n in range(40)]
    await _save(tags=["timezone", "#work", "café", *more])

    header = (folder / "tea.md").read_text(encoding="utf-8").split("\n---\n")[0].splitlines()
    assert [line.partition(":")[0] for line in header] == ["---", "id", "category", "tags", "created_at", "updated_at"]
    assert header[3] == f"tags: [timezone, '#work', café, {', '.join(more)}]"


@pytest.mark.parametrize("text", [
    "Likes tea.\n\n---\n\nid: coffee\n\n---\n\nEnd.", "---\nno end", "---\ntags: [#a]\n---\n\n# Tea\n\nHi.",
    "---\njust words\n---\n\nHi.", "---\n---\n\nHi.", "---\nid:\ntags:\ncreated_at:\nupdated_at:\n---\n\nHi.",
])
async def test_a_file_without_a_readable_header_is_listed_and_gets_one_when_saved(folder, text):
    folder.mkdir(parents=True)
    (folder / "tea.md").write_text(text, encoding="utf-8")

    [entry] = knowledge_base.list_entries()
    assert (entry["id"], entry["tags"], entry["updated_at"]) == ("", [], "")
    assert "(id: )" in await ListKnowledgeTool().execute()

    await _save(tags=["#a"])
    [entry] = knowledge_base.list_entries()
    assert len(entry["id"]) == 8 and entry["tags"] == ["#a"]
    assert entry["created_at"] == entry["updated_at"] != ""
