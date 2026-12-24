"""A failed attempt after staging discards the staged update (#3274).

Each test drives the real ``prelaunch_settings_restart``: the failure comes
from a substituted external boundary (the token store, the drain, the update
log), the stage is real filesystem state, and the discard is the real
``discard_redeploy_build`` from ``runtime.sh``. The person's next Update must
prepare afresh instead of meeting a restart that will never come.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service_script_fixtures import fake_checkout

pytestmark = pytest.mark.usefixtures("newer_build_available")

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNTIME = REPO_ROOT / "scripts" / "corsia.d" / "runtime.sh"


def _quiet_side_effects(monkeypatch, tmp_path: Path) -> None:
    from infra import config

    (tmp_path / "logs").mkdir(exist_ok=True)
    monkeypatch.setattr(config, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr("infra.drain.cancel_drain_projection", lambda: None)
    monkeypatch.setattr("automation.restart_settlement.resume_threads_detached", lambda *_args: None)
    monkeypatch.setattr("automation.update_failure_notice.tell_conductor_detached", lambda *_args: None)


@pytest.fixture
def staged_checkout(tmp_path, monkeypatch):
    """A source-checkout stage, and a script whose discard is the real one."""
    from api import settings_restart

    checkout = tmp_path / "checkout"
    stage = checkout / "frontend" / "node_modules" / ".corsia-dist-stage"
    marker = stage.with_name(stage.name + ".prepared")
    script = tmp_path / "corsia"
    script.write_text(
        "#!/bin/bash\n"
        f"source {shlex.quote(str(RUNTIME))}\n"
        f"discard_redeploy_build {shlex.quote(str(checkout))}\n"
    )
    script.chmod(0o755)

    async def prepare(*_args):
        stage.mkdir(parents=True)
        marker.touch()

    monkeypatch.setattr(settings_restart, "_prepare_owned_release", prepare)
    monkeypatch.setattr(settings_restart, "_check_update_backup_room", AsyncMock())
    _quiet_side_effects(monkeypatch, tmp_path)
    return script, stage, marker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [sqlite3.OperationalError("token store unavailable"), asyncio.CancelledError()],
    ids=["fail", "cancel"],
)
async def test_sign_in_failure_discards_the_staged_update(
    isolated_db, staged_checkout, monkeypatch, failure
):
    from api import settings_restart
    from automation import self_restart
    from infra import token_admin

    script, stage, marker = staged_checkout

    def mint(_user_id: str, _operation_id: str) -> str:
        raise failure

    monkeypatch.setattr(token_admin, "issue_lifecycle_service_token", mint)
    env: dict[str, str] = {}
    with pytest.raises(type(failure)):
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token=None,
        )
    assert not stage.exists()
    assert not marker.exists()
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == (
        "cancelled" if isinstance(failure, asyncio.CancelledError) else "failed"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [RuntimeError("drain unavailable"), asyncio.CancelledError()],
    ids=["fail", "cancel"],
)
async def test_drain_failure_discards_the_staged_update(
    isolated_db, staged_checkout, monkeypatch, failure
):
    from api import settings_restart
    from automation import self_restart
    from infra import drain

    script, stage, marker = staged_checkout

    def explode(_reason):
        raise failure

    monkeypatch.setattr(drain, "start_drain_projection", explode)
    env: dict[str, str] = {}
    if isinstance(failure, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            await settings_restart.prelaunch_settings_restart(
                {"id": "owner"}, "update", script, env, ["restart"],
                lambda name: Path(name), caller_token="test",
            )
        expected = "cancelled"
    else:
        with pytest.raises(HTTPException) as raised:
            await settings_restart.prelaunch_settings_restart(
                {"id": "owner"}, "update", script, env, ["restart"],
                lambda name: Path(name), caller_token="test",
            )
        assert raised.value.status_code == 409
        assert "Restart control could not be established" in str(raised.value.detail)
        expected = "failed"
    assert not stage.exists()
    assert not marker.exists()
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == expected


@pytest.mark.asyncio
async def test_update_log_refusal_discards_the_staged_update(
    isolated_db, staged_checkout, monkeypatch
):
    from api import settings_restart
    from automation import self_restart

    script, stage, marker = staged_checkout
    monkeypatch.setattr(self_restart, "record_update_log", lambda *_args: False)
    spawn = Mock(side_effect=AssertionError("spawn attempted"))
    monkeypatch.setattr(settings_restart, "spawn_restart_lifecycle", spawn)
    env: dict[str, str] = {}
    with pytest.raises(HTTPException) as raised:
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token="test",
        )
    assert raised.value.status_code == 409
    assert getattr(raised.value, "update_failure_code", None) == "update_refused"
    spawn.assert_not_called()
    assert not stage.exists()
    assert not marker.exists()
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == "failed"


@pytest.mark.asyncio
async def test_the_spawn_failure_is_marked_and_keeps_its_stage(
    isolated_db, staged_checkout, monkeypatch
):
    """The spawn's own failure carries launch_failed, so the wrapper keeps the stage.

    The wrapper tells that failure apart by its code, not by any 500, so a
    different 500 raised inside launch would still discard its stage.
    """
    from api import settings_restart
    from automation import self_restart

    script, stage, marker = staged_checkout
    # Reach the spawn: the update log attaches, then the spawn itself fails.
    monkeypatch.setattr(self_restart, "record_update_log", lambda *_args: True)

    def fail_spawn(*_args, **_kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(settings_restart, "spawn_restart_lifecycle", fail_spawn)
    env: dict[str, str] = {}
    with pytest.raises(HTTPException) as raised:
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token="test",
        )
    assert raised.value.status_code == 500
    assert getattr(raised.value, "update_failure_code", None) == "launch_failed"
    # The staged build is still there: its message tells the person it is ready.
    assert stage.exists()
    assert marker.exists()


@pytest.mark.asyncio
async def test_a_discard_failure_during_cancellation_still_cancels_and_reports(
    isolated_db, staged_checkout, monkeypatch, caplog
):
    """The discard failing never replaces the cancellation the caller sees."""
    from api import settings_restart
    from automation import self_restart
    from infra import drain

    script, stage, marker = staged_checkout
    # The real discard fails: the management script refuses the verb.
    script.write_text("#!/bin/sh\nexit 1\n")
    script.chmod(0o755)

    def explode(_reason):
        raise asyncio.CancelledError()

    monkeypatch.setattr(drain, "start_drain_projection", explode)
    env: dict[str, str] = {}
    with caplog.at_level(logging.ERROR, logger="api.settings_restart"):
        with pytest.raises(asyncio.CancelledError):
            await settings_restart.prelaunch_settings_restart(
                {"id": "owner"}, "update", script, env, ["restart"],
                lambda name: Path(name), caller_token="test",
            )
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == "cancelled"
    assert "Could not discard the prepared update after the failed attempt" in caplog.text


@pytest.mark.asyncio
async def test_the_next_real_prepare_after_a_failed_attempt_is_not_restart_pending(
    isolated_db, tmp_path, monkeypatch
):
    """The issue's signal: no leftover marker, so the next prepare never exits 46."""
    from api import settings_restart
    from infra import config, drain

    checkout = fake_checkout(tmp_path / "checkout", python=Path(sys.executable))
    subprocess.run(
        ["git", "init", "-q", "--initial-branch=main", str(checkout)],
        check=True, capture_output=True,
    )
    # Everything except this file is disposable, so the checkout stays clean
    # with the staged build sitting under frontend/node_modules.
    (checkout / ".gitignore").write_text("/*\n!/.gitignore\n")
    for args in (["add", ".gitignore"],
                 ["-c", "user.name=test", "-c", "user.email=test@localhost", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(checkout), *args], check=True, capture_output=True)

    stage = checkout / "frontend" / "node_modules" / ".corsia-dist-stage"
    marker = stage.with_name(stage.name + ".prepared")

    _quiet_side_effects(monkeypatch, tmp_path)

    async def prepare(*_args):
        stage.mkdir(parents=True)
        marker.touch()

    monkeypatch.setattr(settings_restart, "_prepare_owned_release", prepare)
    monkeypatch.setattr(settings_restart, "_check_update_backup_room", AsyncMock())

    def explode(_reason):
        raise RuntimeError("drain unavailable")

    monkeypatch.setattr(drain, "start_drain_projection", explode)

    # The discard the failed attempt runs: the real runtime.sh discard.
    discard_script = tmp_path / "corsia"
    discard_script.write_text(
        "#!/bin/bash\n"
        f"source {shlex.quote(str(RUNTIME))}\n"
        f"discard_redeploy_build {shlex.quote(str(checkout))}\n"
    )
    discard_script.chmod(0o755)

    env: dict[str, str] = {}
    with pytest.raises(HTTPException) as raised:
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", discard_script, env, ["restart"],
            lambda name: tmp_path / name, caller_token="test",
        )
    assert raised.value.status_code == 409
    assert not stage.exists()
    assert not marker.exists()

    result = subprocess.run(
        ["bash", str(checkout / "scripts" / "corsia"), "prepare-redeploy"],
        env={
            "HOME": str(tmp_path / "home"),
            "PATH": os.environ["PATH"],
            "CORSIA_WORKSPACE": str(tmp_path / "workspace"),
            "CORSIA_STATE_DIR": str(tmp_path / "state"),
            "BACKEND_PORT": "43999",
        },
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode != 46, result.stdout + result.stderr


def _record_call_order(monkeypatch) -> list[str]:
    """Wrap the real discard and abort so their call order is observable.

    Both call through to the real functions, so the operation is genuinely
    released and the staged build genuinely removed; the wrapper only records
    the moment each runs. ``automation.restart.abort_restart_control`` is the
    single boundary both ``_abort_after`` and the compensation helpers resolve
    at call time, so one wrap observes every abort.
    """
    from api import settings_restart
    from automation import restart as restart_module

    order: list[str] = []

    real_discard = settings_restart._discard_prepared_release

    def record_discard(*args, **kwargs):
        order.append("discard")
        return real_discard(*args, **kwargs)

    real_abort = restart_module.abort_restart_control

    async def record_abort(operation_id, **kwargs):
        order.append("abort")
        return await real_abort(operation_id, **kwargs)

    monkeypatch.setattr(
        settings_restart, "_discard_prepared_release", record_discard
    )
    monkeypatch.setattr(restart_module, "abort_restart_control", record_abort)
    return order


@pytest.mark.asyncio
async def test_drain_failure_discards_before_releasing_the_operation(
    isolated_db, staged_checkout, monkeypatch
):
    """A drain failure discards the stage while the op is still held, then aborts."""
    from api import settings_restart
    from automation import self_restart
    from infra import drain

    order = _record_call_order(monkeypatch)

    def explode(_reason):
        raise RuntimeError("drain unavailable")

    monkeypatch.setattr(drain, "start_drain_projection", explode)

    script, stage, marker = staged_checkout
    env: dict[str, str] = {}
    with pytest.raises(HTTPException) as raised:
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token="test",
        )
    assert raised.value.status_code == 409
    assert "Restart control could not be established" in str(raised.value.detail)
    assert order.index("discard") < order.index("abort")
    assert not stage.exists()
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == "failed"


@pytest.mark.asyncio
async def test_drain_cancellation_discards_before_releasing_the_operation(
    isolated_db, staged_checkout, monkeypatch
):
    """A drain cancellation discards first; the later compensation is a no-op abort."""
    from api import settings_restart
    from automation import self_restart
    from infra import drain

    order = _record_call_order(monkeypatch)

    def explode(_reason):
        raise asyncio.CancelledError()

    monkeypatch.setattr(drain, "start_drain_projection", explode)

    script, stage, marker = staged_checkout
    env: dict[str, str] = {}
    with pytest.raises(asyncio.CancelledError):
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token="test",
        )
    # The discard and the drain's own abort lead; the second abort is the
    # cancelled-acquire compensation, which matches no row the first abort won.
    assert order[:2] == ["discard", "abort"]
    assert order.count("discard") == 1
    assert not stage.exists()
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == "cancelled"


@pytest.mark.asyncio
async def test_update_refusal_discards_before_releasing_the_operation(
    isolated_db, staged_checkout, monkeypatch
):
    """A launch-path refusal discards the stage before the abort releases the op."""
    from api import settings_restart
    from automation import self_restart

    order = _record_call_order(monkeypatch)

    # The real drain succeeds; the launch path then refuses the update log.
    monkeypatch.setattr(self_restart, "record_update_log", lambda *_args: False)
    spawn = Mock(side_effect=AssertionError("spawn attempted"))
    monkeypatch.setattr(settings_restart, "spawn_restart_lifecycle", spawn)

    script, stage, marker = staged_checkout
    env: dict[str, str] = {}
    with pytest.raises(HTTPException) as raised:
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token="test",
        )
    assert raised.value.status_code == 409
    assert getattr(raised.value, "update_failure_code", None) == "update_refused"
    spawn.assert_not_called()
    assert order.index("discard") < order.index("abort")
    assert not stage.exists()
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == "failed"


@pytest.mark.asyncio
async def test_cancellation_during_launch_discards_before_releasing_the_operation(
    isolated_db, staged_checkout, monkeypatch
):
    """A cancel inside launch discards the stage before the abort releases the op."""
    from api import settings_restart
    from automation import self_restart

    order = _record_call_order(monkeypatch)

    def cancel_log(*_args):
        raise asyncio.CancelledError()

    monkeypatch.setattr(self_restart, "record_update_log", cancel_log)
    spawn = Mock(side_effect=AssertionError("spawn attempted"))
    monkeypatch.setattr(settings_restart, "spawn_restart_lifecycle", spawn)

    script, stage, marker = staged_checkout
    env: dict[str, str] = {}
    with pytest.raises(asyncio.CancelledError):
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token="test",
        )
    assert order.index("discard") < order.index("abort")
    assert not stage.exists()
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == "cancelled"


@pytest.mark.asyncio
async def test_a_raising_discard_hook_still_releases_with_the_drain_error(
    isolated_db, staged_checkout, monkeypatch
):
    """A discard hook that raises never replaces the drain's own failure.

    The abort runs in the hook's ``finally``, so the operation is still
    released and the person sees the drain's error, not the hook's. The hook
    failure is logged through loguru, so it is asserted by effect, not by caplog.
    """
    from api import settings_restart
    from automation import self_restart
    from infra import drain

    async def explode_hook(_discard):
        raise RuntimeError("hook exploded")

    monkeypatch.setattr(
        settings_restart, "_discard_stage_after_failed_attempt", explode_hook
    )

    def explode(_reason):
        raise RuntimeError("drain unavailable")

    monkeypatch.setattr(drain, "start_drain_projection", explode)

    script, stage, marker = staged_checkout
    env: dict[str, str] = {}
    with pytest.raises(HTTPException) as raised:
        await settings_restart.prelaunch_settings_restart(
            {"id": "owner"}, "update", script, env, ["restart"],
            lambda name: Path(name), caller_token="test",
        )
    assert raised.value.status_code == 409
    # The drain's error survives; the hook's does not replace it.
    assert "drain unavailable" in str(raised.value.detail)
    assert "hook exploded" not in str(raised.value.detail)
    # The abort ran despite the hook raising, so the operation is released.
    row = self_restart.operation_by_id(env["CORSIA_RESTART_OPERATION_ID"])
    assert row["status"] == "failed"


def _failure_records(caplog) -> list[logging.LogRecord]:
    """The helper's failure records, whatever their level."""
    return [
        record for record in caplog.records
        if "the prepared update after the failed attempt" in record.getMessage()
    ]


# Hang guard only, not a timing expectation: both events are normally set within
# milliseconds of the discard thread starting. The bound is generous so a slow,
# loaded CI runner never fails falsely, while a real hang fails with a named
# message instead of stalling the run.
_HANG_GUARD_SECONDS = 30


async def _cancel_the_caller_while_the_discard_is_running(
    discard: Callable[[], None], caplog
) -> None:
    """Run the helper in a task and cancel the caller while the discard runs.

    The discard blocks on an event until the cancellation has been delivered,
    so the test exercises the real cancel-during-discard window rather than a
    stand-in for it.
    """
    from api.restart_compensation import discard_stage_after_failed_attempt

    started = threading.Event()
    release = threading.Event()
    release_waited: list[bool] = []

    def gated_discard() -> None:
        started.set()
        # Recorded, not asserted here: the helper absorbs exceptions from the discard.
        release_waited.append(release.wait(_HANG_GUARD_SECONDS))
        discard()

    caller = asyncio.create_task(discard_stage_after_failed_attempt(gated_discard))
    with caplog.at_level(logging.WARNING):
        started_wait = await asyncio.to_thread(
            started.wait, _HANG_GUARD_SECONDS
        )  # the discard is running
        assert started_wait, "the discard thread never started"
        caller.cancel()
        release.set()
        await caller  # the helper absorbs the cancellation; it never raises
    assert not caller.cancelled()
    assert release_waited == [True], (
        "the cancel was never delivered while the discard was running"
    )


@pytest.mark.asyncio
async def test_cancelling_the_caller_after_a_successful_discard_logs_no_failure(caplog):
    """A cancel is not a discard failure: the stage is gone, nothing went wrong."""
    ran = threading.Event()

    def discard():
        ran.set()

    await _cancel_the_caller_while_the_discard_is_running(discard, caplog)
    assert ran.is_set()
    assert _failure_records(caplog) == []


@pytest.mark.asyncio
async def test_cancelling_the_caller_over_a_failed_discard_logs_its_cause(caplog):
    """A discard that raises under the caller's cancel is logged with its cause."""
    boom = RuntimeError("discard exploded")

    def discard():
        raise boom

    await _cancel_the_caller_while_the_discard_is_running(discard, caplog)
    records = _failure_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    exc_info = records[0].exc_info
    assert exc_info is not None
    assert exc_info[1] is boom
