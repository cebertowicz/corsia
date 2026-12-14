"""ChromeProcess.close when macOS denies a signal to a group left only with unreaped members."""
from __future__ import annotations

import asyncio
import os

import pytest

from host_access import browser_chrome


class _ExitedLeader:
    """A Chrome leader that already exited: macOS answers its group with EPERM until it is reaped."""

    pid = 4242

    def __init__(self) -> None:
        self.returncode: int | None = None
        self.reaped = False

    async def wait(self) -> int:
        self.reaped = True
        self.returncode = 0
        return 0


def _darwin_group(leader: _ExitedLeader, signals: list[int]):
    def killpg(pgid: int, selected: int) -> None:
        assert pgid == leader.pid
        signals.append(selected)
        if leader.reaped:
            raise ProcessLookupError
        raise PermissionError(1, "Operation not permitted")
    return killpg


def test_close_reaps_an_exited_leader_when_its_group_denies_the_signal(monkeypatch, tmp_path):
    leader = _ExitedLeader()
    signals: list[int] = []
    monkeypatch.setattr(os, "killpg", _darwin_group(leader, signals))
    profile = tmp_path / "session-x"
    profile.mkdir()
    owned = browser_chrome.ChromeProcess(leader, 0, 0, None, profile)  # type: ignore[arg-type]

    asyncio.run(owned.close())

    assert owned.closed and leader.reaped
    assert not profile.exists()  # the temporary profile is removed once the group is proven gone
    assert signals[0] == browser_chrome.signal.SIGTERM


class _RunningLeader:
    """A Chrome leader that never exits within the reap bound."""

    pid = 4243
    returncode: int | None = None

    async def wait(self) -> int:
        await asyncio.Event().wait()
        return 0


def test_close_raises_a_standing_denial_while_the_leader_still_runs(monkeypatch, tmp_path):
    """Only an exited, reaped leader turns a denial into the absence check; a live one never waits unbounded."""
    signals: list[int] = []

    def killpg(pgid: int, selected: int) -> None:
        signals.append(selected)
        raise PermissionError(1, "Operation not permitted")

    real_wait_for = asyncio.wait_for

    async def short_wait_for(awaitable, _timeout):
        return await real_wait_for(awaitable, 0.01)

    monkeypatch.setattr(os, "killpg", killpg)
    monkeypatch.setattr(browser_chrome.asyncio, "wait_for", short_wait_for)
    profile = tmp_path / "session-y"
    profile.mkdir()
    owned = browser_chrome.ChromeProcess(_RunningLeader(), 0, 0, None, profile)  # type: ignore[arg-type]

    async def run() -> None:
        await real_wait_for(owned.close(), 5)

    with pytest.raises(PermissionError):
        asyncio.run(run())
    assert not owned.closed and profile.exists()
    assert signals == [browser_chrome.signal.SIGTERM, browser_chrome.signal.SIGTERM]


def test_close_keeps_probing_while_the_group_is_denied(monkeypatch, tmp_path):
    """A denied existence probe means members are still unreaped, not that the group is gone."""
    leader = _ExitedLeader()
    leader.returncode = 0
    probes: list[int] = []

    def killpg(pgid: int, selected: int) -> None:
        if selected:
            raise ProcessLookupError
        probes.append(selected)
        if len(probes) < 3:
            raise PermissionError(1, "Operation not permitted")
        raise ProcessLookupError

    async def no_wait(_delay: float) -> None:
        return None

    monkeypatch.setattr(os, "killpg", killpg)
    monkeypatch.setattr(browser_chrome.asyncio, "sleep", no_wait)
    owned = browser_chrome.ChromeProcess(leader, 0, 0, None, tmp_path / "unused")  # type: ignore[arg-type]
    (tmp_path / "unused").mkdir()

    asyncio.run(owned.close())

    assert owned.closed and len(probes) == 3
