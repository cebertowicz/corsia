"""ChromeProcess.close when macOS denies a signal to a group left only with unreaped members."""
from __future__ import annotations

import asyncio
import os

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
