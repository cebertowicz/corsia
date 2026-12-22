"""Inputs wait while CORSIA installs the harness copy they need, then run or fail visibly (#2791)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.unavailable_model_support import HELD, admit_held_candidate, message_row

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

MODEL = "claude-code/test"


def _set_connection(status: str) -> None:
    from infra.database import get_db

    db = get_db()
    try:
        db.execute("UPDATE connections SET status=? WHERE provider='claude-code'", (status,))
        db.commit()
    finally:
        db.close()


def _seed_missing_harness() -> None:
    """A signed-in account and an available model whose CLI copy is not on disk."""
    from infra.database import get_db
    from vendor_account_fixtures import signed_in_default

    db = get_db()
    try:
        db.execute(
            "INSERT INTO models (id,harness,provider,provider_model_id,"
            "litellm_model,display_name,backend,enabled,available,"
            "context_window,created_at,updated_at) "
            "VALUES (?,'claude-code','claude-code','test',?,'Test','cc',1,1,32768,'t0','t0')",
            (MODEL, MODEL),
        )
        signed_in_default("claude-code", db=db, models=(MODEL,))
        db.commit()
    finally:
        db.close()
    _set_connection("not_installed")


@pytest.fixture
def install(monkeypatch):
    """The real install task, whose download waits for ``release`` and may be told to fail."""
    import infra.app_loop as app_loop
    from connections import pinned_harness
    from tools import managed_runtime

    class Install:
        release = threading.Event()
        error: Exception | None = None

    state = Install()

    def download(_vendor):
        assert state.release.wait(timeout=10)
        if state.error is not None:
            raise state.error
        return Path("/pinned/cli")

    async def record(vendor):
        if vendor == "claude-code":
            _set_connection("available")

    monkeypatch.setattr(managed_runtime, "installed_runtime_path", lambda *_a, **_k: None)
    monkeypatch.setattr(pinned_harness, "_installs", {})
    monkeypatch.setattr(pinned_harness, "vendor_in_use", lambda *_a, **_k: True)
    monkeypatch.setattr(pinned_harness, "install_pinned", download)
    monkeypatch.setattr("connections.source_state.check_harness_source", record)
    monkeypatch.setattr(app_loop, "_LOOP", None)
    monkeypatch.setattr("infra.unavailable_model_recovery._TASK", None)
    yield state
    state.release.set()


async def _until(condition) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


async def _hold_during_startup_install(message_id: str = "m1"):
    """Start the installs as startup does, then drive a claimed turn as its recovery does."""
    import infra.app_loop as app_loop
    import infra.unavailable_model_recovery as recovery
    from connections import pinned_harness
    from infra.turn_admission_driver import drive_turn_admission

    app_loop.capture(asyncio.get_running_loop())
    _seed_missing_harness()
    batch = admit_held_candidate("t", MODEL, message_id)
    installs = asyncio.create_task(pinned_harness.install_used_harnesses())
    await _until(lambda: pinned_harness.install_running("claude-code"))

    await drive_turn_admission(batch)

    # The hold looks once more by itself; let that end, so only the install's end can release it.
    await _until(lambda: recovery._TASK is not None and recovery._TASK.done())
    assert message_row(message_id) == HELD
    return installs


@pytest.mark.asyncio
async def test_input_waits_for_the_install_and_then_runs(isolated_db, monkeypatch, install) -> None:
    import infra.thread_execution as execution
    import infra.unavailable_model_recovery as recovery

    installs = await _hold_during_startup_install()
    await recovery._resume_held_heads()  # any catalog change meanwhile keeps it held
    assert message_row("m1") == HELD

    run = AsyncMock()
    monkeypatch.setattr(execution, "execute_claimed_batch", run)
    install.release.set()
    await installs
    await _until(lambda: run.await_count)

    run.assert_awaited_once()
    assert run.await_args_list[0].args[0].items[-1].message_id == "m1"


@pytest.mark.asyncio
async def test_input_fails_visibly_when_the_install_fails(isolated_db, install) -> None:
    from tools.managed_runtime import ManagedRuntimeDownloadError

    installs = await _hold_during_startup_install()

    install.error = ManagedRuntimeDownloadError("download failed: URLError")
    install.release.set()
    await installs
    await _until(lambda: message_row("m1")[0] == "failed")
    assert message_row("m1")[2] != "selected_model_unavailable"


@pytest.mark.asyncio
async def test_every_missing_copy_counts_as_installing_from_the_start(install) -> None:
    """Codex must not read as absent while Claude Code is still downloading."""
    from connections import pinned_harness

    installs = asyncio.create_task(pinned_harness.install_used_harnesses())
    await _until(lambda: pinned_harness.install_running("claude-code"))
    assert pinned_harness.install_running("codex")

    install.release.set()
    await installs
    assert not pinned_harness.install_running("claude-code")
    assert not pinned_harness.install_running("codex")
