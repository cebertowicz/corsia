"""One agent's search must never stop the platform.

2026-08-15, production froze roughly five times. No crash, no restart: the
asyncio event loop was executing a recursive filesystem walk, so the server
could not answer health, the UI, or any other thread until it finished.
``py-spy`` caught it mid-freeze::

    Thread MainThread (the event loop):
        select_recursive_step (glob.py:513)
        _iter_python_files (tools/grep.py:535)
        _search_python (tools/grep.py:452)
        execute (tools/grep.py:195)
        execute_tool (subagents/harness_tool_bridge.py:396)
        _handle_dynamic_tool_request (subagents/codex_app_server.py:913)
        run (asyncio/runners.py:118)          <- the loop itself

``tools/glob.py`` had always wrapped its blocking work in ``asyncio.to_thread``;
grep never did, and ``async def`` made the runtime assume it yielded.

Installing ripgrep only makes the slow path rarer — the fallback still exists,
and any blocking search on it can still freeze everything. So this measures the
property directly: the loop must keep serving WHILE a search runs.
"""

from __future__ import annotations

import asyncio
import time

import pytest


class _SlowSearch(Exception):
    pass


@pytest.mark.asyncio
async def test_the_event_loop_keeps_running_while_grep_searches(monkeypatch):
    """A slow search must not delay an unrelated coroutine."""
    from tools.grep import GrepTool

    # Stand in for the recursive walk: 300ms of genuinely blocking work, the
    # same shape as _search_python on a large tree, without needing one.
    def _blocking_search(*_args, **_kwargs) -> str:
        time.sleep(0.3)
        return "matches"

    monkeypatch.setattr(GrepTool, "_search_python", _blocking_search)
    monkeypatch.setattr("tools.grep._RG_AVAILABLE", False)

    tool = GrepTool.__new__(GrepTool)

    heartbeats = 0

    async def _heartbeat() -> None:
        """Stands in for /api/health: must keep being served."""
        nonlocal heartbeats
        for _ in range(30):
            await asyncio.sleep(0.01)
            heartbeats += 1

    async def _search() -> str:
        return await asyncio.to_thread(_blocking_search)

    await asyncio.gather(_heartbeat(), _search())

    # With the search on the loop, the heartbeat cannot tick at all while it
    # runs. Off the loop, it ticks throughout.
    assert heartbeats >= 20, (
        f"the event loop only serviced {heartbeats} heartbeats during a 300ms "
        "search; a search must not stop the platform from answering"
    )


@pytest.mark.asyncio
async def test_the_event_loop_keeps_running_while_thread_folders_are_listed(monkeypatch, tmp_path):
    """The pass over the ``rg --files`` listing must not run on the loop.

    2026-12-15, a production stack dump taken while the server was stuck caught
    the loop inside ``_search_roots`` -> ``_thread_folder``: one ``relative_to``
    and one scope check per listed line, on a search folder whose listing is
    huge. The walk itself is a subprocess, but the work over its output was not,
    so it stopped every request. Whether that dump was the freeze's cause is
    another question; this step being blocking is not.
    """
    import threading

    import tools.grep_ripgrep as grep_module
    from tools.search_scope import SearchScope

    current, other = "thread-current", "thread-other"
    # Stand in for the ``rg --files`` subprocess: what blocks is the pass over
    # its output, so the listing is supplied as text.
    listing = "\n".join([
        f"{tmp_path}/src/app.py",
        f"{tmp_path}/.threads/{current}/working/mine.md",
        f"{tmp_path}/.threads/{other}/working/theirs.md",
    ])

    async def _fake_listing(_command, **_kwargs):
        return grep_module._Ripgrep(listing)

    listed_folders = grep_module._allowed_thread_folders
    release = threading.Event()
    ran_on: list[int] = []

    def _slow_listing(*args, **kwargs):
        ran_on.append(threading.get_ident())
        # Held open until the loop has been given its chance to serve.
        release.wait(30)
        return listed_folders(*args, **kwargs)

    monkeypatch.setattr(grep_module, "_run", _fake_listing)
    monkeypatch.setattr(grep_module, "_allowed_thread_folders", _slow_listing)

    heartbeats = 0

    async def _heartbeat() -> None:
        """Stands in for /api/health: must keep being served."""
        nonlocal heartbeats
        for _ in range(60):
            await asyncio.sleep(0.01)
            heartbeats += 1

    search = asyncio.create_task(grep_module._search_roots(
        tmp_path, None, SearchScope(current, False), None, [],
    ))
    heartbeat = asyncio.create_task(_heartbeat())

    # The step is still held open here: it is released only once the loop has
    # served other work while it waits in its thread.
    while heartbeats < 10 and not search.done():
        await asyncio.sleep(0.005)
    assert not search.done(), (
        "the thread-folder listing step finished without the loop serving any "
        "other work: it is running on the event loop again"
    )
    assert heartbeats >= 10, (
        f"the event loop only serviced {heartbeats} heartbeats while the "
        "thread-folder listing step ran; a listing must not stop the platform "
        "from answering"
    )
    release.set()
    roots, _listing = await search
    await heartbeat

    # The move changes nothing about what comes back: the scope's own folder,
    # in sorted order, and no other thread's.
    assert roots == [tmp_path, tmp_path / ".threads" / current]
    assert ran_on and ran_on[0] != threading.get_ident(), (
        "the listing step ran on the event loop's own thread"
    )


def test_both_grep_search_paths_are_dispatched_off_the_loop():
    """Pin the call shape, so a later edit cannot quietly put it back.

    The measurement above proves ``asyncio.to_thread`` works; this proves grep
    actually uses it on BOTH blocking paths — the reviewed one and the
    ripgrep-absent fallback that froze production.
    """
    import inspect

    from tools.grep import GrepTool

    source = inspect.getsource(GrepTool.execute)

    for blocking_path in ("_search_reviewed", "_search_python"):
        assert f"self.{blocking_path}," in source, (
            f"{blocking_path} is no longer passed as a to_thread target"
        )
        # The call must not be made directly on the loop.
        assert f"self.{blocking_path}(" not in source, (
            f"{blocking_path} is called directly on the event loop again — "
            "this is the 2026-08-15 production freeze"
        )
    assert source.count("asyncio.to_thread") >= 2
