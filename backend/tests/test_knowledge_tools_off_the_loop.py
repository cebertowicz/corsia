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


async def test_a_save_never_reads_an_entry_another_save_is_halfway_through(entry, monkeypatch):
    from doceditor import comment_snapshots
    from tools import filesystem_effects

    halfway, other_read, replaced = threading.Event(), threading.Event(), []
    read, write = knowledge_base._read, filesystem_effects.write_bound_bytes

    def slow_write(target, data):
        if not halfway.is_set():
            target.write_bytes(data[:data.index("é".encode()) + 1])  # ends inside a character
            halfway.set()
            other_read.wait(1)  # passes only if the other save can read now
        write(target, data)

    def noted_read(target):
        during = halfway.is_set()
        try:
            return read(target)
        finally:
            if during:
                other_read.set()

    monkeypatch.setattr(filesystem_effects, "write_bound_bytes", slow_write)
    monkeypatch.setattr(knowledge_base, "_read", noted_read)
    monkeypatch.setattr(comment_snapshots, "adopt_before_write", lambda _path, before: replaced.append(before))
    first = asyncio.create_task(WriteKnowledgeTool().execute(title="Tea", body="Rosé tea.", category="facts"))
    assert await asyncio.to_thread(halfway.wait, 5)
    second = await WriteKnowledgeTool().execute(title="Tea", body="Likes black tea.", category="facts")

    assert "Knowledge entry updated" in await first
    assert "Knowledge entry updated" in second
    assert replaced[1].endswith("# Tea\n\nRosé tea.\n")


async def test_times_follow_the_order_of_the_saves(entry, monkeypatch):
    entry.unlink()
    clock, first, other_saved = knowledge_base.utc_now_iso, threading.Lock(), threading.Event()

    def held(*args):
        now = clock(*args)
        if first.acquire(blocking=False):
            other_saved.wait(1)  # passes only if the other save can finish between this one's time and its write
        return now

    async def save(body):
        await WriteKnowledgeTool().execute(title="Tea", body=body, category="facts")
        other_saved.set()

    monkeypatch.setattr(knowledge_base, "utc_now_iso", held)
    await asyncio.gather(save("one"), save("two"))

    meta, _ = knowledge_base._parse_frontmatter(entry.read_text(encoding="utf-8"))
    assert str(meta["created_at"]) <= str(meta["updated_at"])


async def test_a_save_keeping_old_comments_does_not_hold_up_another_entry(entry, monkeypatch):
    from doceditor import comment_snapshots

    adopting, other_saved, waited = threading.Event(), threading.Event(), []

    def slow(*_args, **_kwargs):
        adopting.set()
        waited.append(other_saved.wait(5))

    monkeypatch.setattr(comment_snapshots, "adopt_before_write", slow)
    tea = asyncio.create_task(WriteKnowledgeTool().execute(title="Tea", body="Likes black tea.", category="facts"))
    assert await asyncio.to_thread(adopting.wait, 5)
    await WriteKnowledgeTool().execute(title="Coffee", body="Likes it strong.", category="facts")
    other_saved.set()

    assert "Knowledge entry updated" in await tea
    assert waited == [True]
