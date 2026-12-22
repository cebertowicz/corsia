"""The shutdown drain ends the CLI installer's waiting task, and only the waiting task.

Each test starts a job through the entry point production uses and holds the
installer open with a stand-in that takes the real function's signature, so the
real ``_complete_job`` runs around it. A drain cancel ends the asyncio task;
it must never reach the install itself, which only ``_request_cancel`` stops.
"""

import asyncio
import threading

import pytest
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401  (fixtures)

from infra.background_tasks import background_tasks, drain, remaining


def _tracked(name: str) -> list[asyncio.Task]:
    """The keeper's tasks of this exact name on this test's loop."""
    loop = asyncio.get_running_loop()
    return [task for task in background_tasks.copy() if task.get_name() == name and task.get_loop() is loop]


async def _start(monkeypatch, vendor: str, run) -> None:
    """Start one install through the production route, with only the installer body replaced."""
    from api import cli_install
    from tools import managed_runtime

    monkeypatch.setattr(cli_install, "_jobs", {})  # A drain-cancelled job stays running; keep it out of later tests.
    monkeypatch.setattr(cli_install, "_run_pinned_install", run)
    monkeypatch.setattr(managed_runtime, "installed_runtime_path", lambda _vendor: None)
    assert await cli_install.start_install(vendor, {}) == {"state": "running", "reason": None, "ref": None, "path_shadowed_by": None}


@pytest.mark.asyncio
async def test_drain_cancels_the_vendor_install_task(drained, monkeypatch) -> None:
    from api import cli_install

    release = threading.Event()

    def blocking(vendor: str, job: cli_install.InstallJob) -> None:  # the real _run_pinned_install's parameters
        release.wait(_HANG_GUARD_SECONDS)

    try:
        await _start(monkeypatch, "claude-code", blocking)
        await asyncio.sleep(0)
        installs = _tracked("cli_install:vendor_install:claude-code")
        assert len(installs) == 1, f"vendor installs the keeper tracks on this loop: {installs}"
        await drain()
        assert installs[0].cancelled(), "the vendor install survived the drain"
        assert remaining() == 0
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_drain_cancel_leaves_the_install_itself_alone(drained, monkeypatch) -> None:
    from api import cli_install

    sent, release, thread_done = threading.Event(), threading.Event(), threading.Event()
    cancel_calls: list[object] = []
    killpg_calls: list[object] = []

    def blocking(vendor: str, job: cli_install.InstallJob) -> None:  # the real _run_pinned_install's parameters
        sent.set()
        release.wait(_HANG_GUARD_SECONDS)
        thread_done.set()

    def record_cancel(job: object) -> None:
        cancel_calls.append(job)

    def record_killpg(*args: object, **kwargs: object) -> None:
        killpg_calls.append(args)

    monkeypatch.setattr(cli_install, "_request_cancel", record_cancel)
    monkeypatch.setattr(cli_install.os, "killpg", record_killpg)
    try:
        await _start(monkeypatch, "codex", blocking)
        assert await asyncio.wait_for(asyncio.to_thread(sent.wait, _HANG_GUARD_SECONDS), _HANG_GUARD_SECONDS)
        installs = _tracked("cli_install:vendor_install:codex")
        assert len(installs) == 1, f"vendor installs the keeper tracks on this loop: {installs}"
        job = cli_install._jobs["codex"]
        assert job.cancel_requested is False
        await drain()
        assert installs[0].cancelled(), "the vendor install's task survived the drain"
        assert job.cancel_requested is False, "the drain asked the install to cancel"
        assert cancel_calls == [], f"the drain routed a cancel through _request_cancel: {cancel_calls}"
        assert killpg_calls == [], f"the drain signalled the installer's process: {killpg_calls}"
        assert remaining() == 0
    finally:
        release.set()
    # The installer thread was never signalled: released, it finishes on its own.
    assert await asyncio.wait_for(asyncio.to_thread(thread_done.wait, _HANG_GUARD_SECONDS), _HANG_GUARD_SECONDS)
