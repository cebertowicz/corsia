"""The knowledge tools read, search and save in a worker thread, so the server keeps answering meanwhile."""
from __future__ import annotations

import asyncio
import re
import threading

import pytest

from memory import knowledge_base
from tools.knowledge import ListKnowledgeTool, SearchKnowledgeTool, WriteKnowledgeTool


@pytest.fixture
def entry(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_base, "KB_ROOT", tmp_path / "memory" / "kb")
    knowledge_base.write_entry("Tea", "Likes green tea.", "facts")
    return knowledge_base.KB_ROOT / "facts" / "tea.md"


def _hold_until_the_loop_answers(monkeypatch, owner, name: str) -> list[bool]:
    """Make ``owner.name`` wait for the event loop first; returns whether it answered, once per call."""
    loop, real, answered = asyncio.get_running_loop(), getattr(owner, name), []

    def held(*args, **kwargs):
        served = threading.Event()
        loop.call_soon_threadsafe(served.set)
        answered.append(served.wait(5))
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, held)
    return answered


@pytest.mark.parametrize("call", ["ripgrep search", "python search", "list", "save"])
async def test_the_loop_answers_while_a_knowledge_tool_works(entry, monkeypatch, call):
    if call == "ripgrep search":
        answered = _hold_until_the_loop_answers(monkeypatch, knowledge_base.subprocess, "run")
    else:
        monkeypatch.setattr(knowledge_base, "_search_ripgrep", lambda *_args: None)
        answered = _hold_until_the_loop_answers(monkeypatch, knowledge_base, "_parse_frontmatter")

    if call == "list":
        reply = await ListKnowledgeTool().execute()
    elif call == "save":
        reply = await WriteKnowledgeTool().execute(title="Tea", body="Likes black tea.", category="facts")
    else:
        reply = await SearchKnowledgeTool().execute(query="green tea")

    assert answered and all(answered)
    assert "Knowledge entry updated" in reply if call == "save" else "**Tea**" in reply


async def test_two_saves_of_one_entry_at_once_do_not_mix(entry, monkeypatch):
    entry.unlink()
    read, both = knowledge_base._read, threading.Barrier(2)

    def together(target):
        try:
            both.wait(1)  # passes only if the other save is reading too
        except threading.BrokenBarrierError:
            pass
        return read(target)

    monkeypatch.setattr(knowledge_base, "_read", together)
    bodies = ["short", "a much longer body " * 50]
    replies = await asyncio.gather(*(
        WriteKnowledgeTool().execute(title="Tea", body=body, category="facts") for body in bodies
    ))

    assert sorted(reply.split(" (id")[0] for reply in replies) == ["Knowledge entry created", "Knowledge entry updated"]
    assert len({re.search(r"id: (\w+)", reply)[1] for reply in replies}) == 1
    assert entry.read_text(encoding="utf-8").partition("# Tea\n\n")[2] in [f"{body}\n" for body in bodies]
