"""Settings restart preparation, durable acquisition, and child launch handoff."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

from fastapi import HTTPException

from api.restart_compensation import (
    await_preparation as _await_preparation,
    compensate_cancelled_acquire as _compensate_cancelled_acquire,
    compensate_preparation_failure as _compensate_preparation_failure,
    discard_prepared_release as _discard_prepared_release,
    discard_stage_after_failed_attempt as _discard_stage_after_failed_attempt,
    failure_detail as _failure_detail,
)
from api.restart_shell import spawn_restart_lifecycle
from api.update_preflight import check_update_backup_room as _check_update_backup_room
from api.update_preflight import fresh_update_target
from api.update_preflight import restamp_staged_target
from api.update_preflight import with_failure_code as _with_failure_code
from infra.log_files import nofollow_log_opener
from infra.update_prepare_output import clean_update_output, run_logged_prepare, terminal_update_summary

logger = logging.getLogger(__name__)
_UPDATE_REQUEST_LOCK = asyncio.Lock()
_RELEASE_FAILURE_NOTE = (
    "Restart control could not be released automatically; "
    "the active operation may still be holding ingress."
)
# Exit codes of `corsia prepare-redeploy`; any other nonzero exit is `prepare_failed`.
_PREPARE_EXIT_CODES = {
    41: "fetch_failed",
    42: "build_failed",
    43: "index_locked",
    44: "checkout_detached",
    45: "checkout_dirty",
    46: "restart_pending",
    47: "checkout_no_upstream",
    48: "checkout_diverged",
}


def _update_log_path(operation_id: str | None = None) -> Path:
    """Return the per-attempt log path for one Update request."""
    from infra.config import LOGS_DIR

    return LOGS_DIR / f"update-{operation_id or uuid.uuid4().hex}.log"


def _prepare_current_release(corsia_script: Path, restart_env: dict[str, str]) -> None:
    """Pull, validate, and stage the serving checkout before any restart."""
    log_path = _update_log_path(restart_env.get("CORSIA_RESTART_OPERATION_ID"))
    try:
        result, log_error = run_logged_prepare(corsia_script, restart_env, log_path)
    except subprocess.TimeoutExpired as exc:
        raise _with_failure_code(
            HTTPException(504, "Update timed out before restart; CORSIA is still running."),
            "update_timed_out",
        ) from exc
    except OSError as exc:
        raise _with_failure_code(
            HTTPException(500, f"Could not start the update: {exc}"), "prepare_failed"
        ) from exc

    stdout = clean_update_output(result.stdout)
    stderr = clean_update_output(result.stderr)
    if log_error is not None and result.returncode != 0:
        raise _with_failure_code(
            HTTPException(
                500,
                "Update stopped before restart, and its full log could not be written; "
                "CORSIA is still running.",
            ),
            _PREPARE_EXIT_CODES.get(result.returncode, "prepare_failed"),
        ) from log_error
    if result.returncode == 0:
        return

    summary = terminal_update_summary(stdout, stderr)
    failure = HTTPException(
        409,
        f"Update stopped before restart: {summary}. Full log: {log_path}",
    )
    _with_failure_code(failure, _PREPARE_EXIT_CODES.get(result.returncode, "prepare_failed"))
    setattr(failure, "update_log_path", log_path)
    raise failure


def _packaged_previous_version(mode: str) -> str | None:
    from infra.build_info import app_version
    from infra.platform_paths import app_bundle_root

    return app_version() if mode == "update" and app_bundle_root() is not None else None


async def _acquire_settings_restart(
    user: dict | None,
    mode: str,
    acquired_ids: list[str],
    *,
    trigger: str | None = None,
    claim: Callable[[object], bool] | None = None,
) -> str | None:
    """Acquire one Settings restart while retaining a committed ID on cancellation."""
    from automation import self_restart
    from infra.db_async import run_in_db

    fresh = await fresh_update_target() if mode == "update" else None

    def _try_acquire() -> str | None:
        version = fresh.target_version if fresh is not None else None
        changes = fresh.changes if fresh is not None else None
        requested_id = uuid.uuid4().hex if mode == "update" else None
        operation_id = self_restart.try_acquire(
            None,
            user.get("id") if user else None,
            None,
            None,
            mode,
            kind="update" if mode == "update" else "restart",
            trigger=trigger if mode == "update" else None,
            target_version=version if mode == "update" else None,
            previous_version=_packaged_previous_version(mode),
            changes=json.dumps(changes) if changes else None,
            operation_id=requested_id,
            claim=claim,
        )
        if operation_id is not None:
            acquired_ids.append(operation_id)
        return operation_id

    operation_id = await run_in_db(_try_acquire)
    if operation_id is None and claim is None:
        raise HTTPException(409, "A restart is already in flight.")
    return operation_id


async def _begin_settings_drain(operation_id: str, mode: str) -> None:
    """Establish the exact durable drain before handing lifecycle to the shell."""
    from automation.restart import begin_restart_drain

    reason = "update and restart" if mode == "update" else "restart"
    try:
        await begin_restart_drain(
            reason,
            operation_id=operation_id,
            allow_hard_cap=True,
        )
    except Exception as exc:
        raise HTTPException(
            409, f"Restart control could not be established: {exc}"
        ) from exc


async def _prepare_owned_release(
    operation_id: str,
    acquired_ids: list[str],
    corsia_script: Path,
    restart_env: dict[str, str],
) -> None:
    """Keep exact restart ownership until preparation settles or is compensated."""
    task = asyncio.create_task(
        asyncio.to_thread(_prepare_current_release, corsia_script, restart_env)
    )
    try:
        await _await_preparation(task)
        await restamp_staged_target(operation_id)
    except asyncio.CancelledError as error:
        await _compensate_cancelled_acquire(acquired_ids, error)
        raise
    except BaseException as error:
        await _compensate_preparation_failure(
            operation_id,
            error,
            failure_code=getattr(error, "update_failure_code", None),
            failure_detail=_failure_detail(error),
        )
        raise


async def _check_room_or_compensate(
    operation_id: str, acquired_ids: list[str],
    *, prepared: tuple[Path, dict[str, str]] | None = None,
) -> None:
    """Refuse an update without backup room, releasing the hold on any failure."""
    try:
        await _check_update_backup_room()
    except BaseException as error:
        from infra.database_migrations import BackupRoomError

        room = {"needed_bytes": error.needed_bytes, "free_bytes": error.free_bytes} if isinstance(error, BackupRoomError) else None
        detail: dict[str, object] = dict(room) if room else {}
        if prepared:
            try:
                cleanup = asyncio.create_task(asyncio.to_thread(
                    _discard_prepared_release, prepared[0], prepared[1]
                ))
                await _await_preparation(cleanup)
            except asyncio.CancelledError as cancellation:
                await _compensate_cancelled_acquire(acquired_ids, cancellation)
                raise
            except Exception:
                logger.exception("Could not discard the prepared update after the room check failed")
            if room:
                log_path = _update_log_path(operation_id)
                if log_path.is_file():
                    detail["log_path"] = str(log_path)
        if isinstance(error, asyncio.CancelledError):
            await _compensate_cancelled_acquire(acquired_ids, error)
            raise
        await _compensate_preparation_failure(
            operation_id,
            error,
            failure_code="disk_space" if room else getattr(error, "update_failure_code", None),
            failure_detail=json.dumps(detail) if room else _failure_detail(error),
        )
        if room:
            raise HTTPException(409, {"code": "disk_space", **room}) from error
        raise


async def _launch_settings_restart(
    operation_id: str,
    prepared: bool,
    corsia_script: Path,
    restart_env: dict[str, str],
    script_args: list[str],
    restart_log_path: Callable[[str], Path],
    *,
    caller_token: str | None = None,
) -> object:
    """Launch the detached lifecycle process or compensate its failed handoff."""
    log_path: Path | None = None
    try:
        log_path = _update_log_path(operation_id) if prepared else restart_log_path("restart.log")
        with open(log_path, "a" if prepared else "w", opener=nofollow_log_opener) as log_fh:
            if prepared:
                from automation.self_restart import record_update_log
                from infra.db_async import run_in_db

                attached = await run_in_db(record_update_log, operation_id, str(log_path))
                if not attached:
                    raise _with_failure_code(
                        HTTPException(409, "The update log could not be recorded."),
                        "update_refused",
                    )
            process = spawn_restart_lifecycle(
                corsia_script,
                script_args,
                restart_env,
                operation_id,
                log_fh,
                caller_credential=caller_token,
            )
    except (OSError, ValueError) as exc:
        from automation.restart import abort_restart_control

        release_failed = False
        try:
            released = await abort_restart_control(
                operation_id,
                error="settings restart launch failed",
                failure_code="launch_failed",
                failure_detail=json.dumps({"log_path": str(log_path) if log_path and log_path.is_file() else None}),
            )
        except Exception:
            release_failed = True
        else:
            release_failed = not released
        detail = (
            "Update completed, but safe restart could not be started; "
            "CORSIA is still running."
            if prepared
            else "Safe restart could not be started; CORSIA is still running."
        )
        if release_failed:
            detail += f" {_RELEASE_FAILURE_NOTE}"
        raise HTTPException(500, detail) from exc
    except asyncio.CancelledError as error:
        await _compensate_cancelled_acquire([operation_id], error)
        raise
    except BaseException as error:
        await _compensate_preparation_failure(
            operation_id, error, failure_code=getattr(error, "update_failure_code", None)
        )
        raise
    return process


async def _issue_lifecycle_caller_token(user: dict, operation_id: str) -> str:
    from infra.db_async import run_in_db
    from infra.token_admin import issue_lifecycle_service_token

    return await run_in_db(issue_lifecycle_service_token, user["id"], operation_id)


async def prelaunch_settings_restart(
    user: dict | None,
    mode: str,
    corsia_script: Path,
    restart_env: dict[str, str],
    script_args: list[str],
    restart_log_path: Callable[[str], Path],
    *,
    caller_token: str | None,
    trigger: str | None = "manual",
    claim: Callable[[object], bool] | None = None,
) -> tuple[str, object] | None:
    """Hand Settings restart ownership from acquisition through child launch."""
    prepared = mode == "update"
    if prepared:
        await _UPDATE_REQUEST_LOCK.acquire()
    try:
        acquired_ids: list[str] = []
        try:
            operation_id = await _acquire_settings_restart(
                user,
                mode,
                acquired_ids,
                trigger=trigger,
                claim=claim,
            )
        except asyncio.CancelledError as error:
            await _compensate_cancelled_acquire(acquired_ids, error)
            raise

        if operation_id is None:
            return None

        # Set before prepare: an app bundle stages its update under this id.
        restart_env["CORSIA_RESTART_OPERATION_ID"] = operation_id
        if prepared:
            await _check_room_or_compensate(operation_id, acquired_ids)
            await _prepare_owned_release(operation_id, acquired_ids, corsia_script, restart_env)
            await _check_room_or_compensate(
                operation_id, acquired_ids, prepared=(corsia_script, restart_env)
            )
            script_args = ["restart-prepared"]
            if caller_token is None:
                try:
                    caller_token = await _issue_lifecycle_caller_token(user, operation_id)
                except asyncio.CancelledError as error:
                    await _discard_stage_after_failed_attempt(lambda: _discard_prepared_release(corsia_script, restart_env))
                    await _compensate_cancelled_acquire(acquired_ids, error)
                    raise
                except BaseException as error:
                    await _discard_stage_after_failed_attempt(lambda: _discard_prepared_release(corsia_script, restart_env))
                    await _compensate_preparation_failure(operation_id, error)
                    raise

        try:
            await _begin_settings_drain(operation_id, mode)
        except BaseException as error:
            # The staged build exists only for an update.
            if prepared:
                await _discard_stage_after_failed_attempt(lambda: _discard_prepared_release(corsia_script, restart_env))
            if isinstance(error, asyncio.CancelledError):
                await _compensate_cancelled_acquire(acquired_ids, error)
            raise

        try:
            process = await _launch_settings_restart(
                operation_id, prepared, corsia_script, restart_env, script_args,
                restart_log_path, caller_token=caller_token,
            )
        except BaseException as error:
            # The spawn's own failure keeps the stage its message calls ready;
            # anything before the spawn is attempted discards it.
            if prepared and not (isinstance(error, HTTPException) and error.status_code == 500):
                await _discard_stage_after_failed_attempt(lambda: _discard_prepared_release(corsia_script, restart_env))
            raise
        return operation_id, process
    finally:
        if prepared:
            _UPDATE_REQUEST_LOCK.release()
