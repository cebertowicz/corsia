"""The knowledge search looks for its query as text, whatever character it starts with."""
from __future__ import annotations

import pytest

from memory import knowledge_base
from tools.knowledge import SearchKnowledgeTool


@pytest.fixture
def entries(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_base, "KB_ROOT", tmp_path / "kb")
    knowledge_base.write_entry("Listing", "Pass --files to list, or --count to total.", "facts")
    knowledge_base.write_entry("Unrelated", "The office opens at nine.", "facts")


@pytest.mark.parametrize("query", ["--files", "--count", "office opens"])
@pytest.mark.parametrize("category", [None, "facts"])
async def test_a_query_finds_only_the_entries_that_hold_it(entries, query, category):
    found = await SearchKnowledgeTool().execute(query=query, category=category)

    wanted, other = ("Unrelated", "Listing") if query == "office opens" else ("Listing", "Unrelated")
    assert f"**{wanted}**" in found
    assert f"**{other}**" not in found


async def test_a_query_no_entry_holds_finds_nothing(entries):
    found = await SearchKnowledgeTool().execute(query="--version")

    assert found == "No knowledge entries found matching '--version'"
