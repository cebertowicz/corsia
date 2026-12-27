"""FastAPI startup and shutdown lifecycle."""

from __future__ import annotations

import asyncio
import sys
import app_startup_init
from contextlib import asynccontextmanager

from fastapi import FastAPI
from app_shutdown_idle_timers import fold_idle_checkpoint_shutdown, remaining_idle_timers
from app_shutdown_join import join_cleanup_owner, count_shutdown_owner
from app_shutdown_owned_tasks import shutdown_owned_tasks as _shutdown_owned_tasks
from app_shutdown_refreshes import shutdown_refresh_owners
from app_startup_runtime import (
    _start_runtime_services, _startup_harness_discovery as _startup_harness_discovery,
    _startup_cloud_discovery as _startup_cloud_discovery,
    configure_sqlite_fetch_switch_interval, resume_local_setup, start_head_checks_rearm, stop_runtime_logs,
)
from app_stop_signals import chain_stop_signals
from app_shutdown_native import remaining_native_owners, shutdown_native_turns
import infra.app_loop as app_loop
import infra.child_launch as child_launch
import infra.startup_progress as startup_progress
from infra.background_tasks import remaining as background_remaining
from infra.darwin_resource_policy import log_darwin_resource_policy
from infra.db_async import run_in_db
from infra.database import shutdown_pool
from infra.otel_logs.lifecycle import start_corsia_logs
from llm.providers.omlx_startup import adopt_and_upgrade
from llm.providers.omlx_supervisor import stop_watching as stop_watching_omlx


async def _discover_network_servers(logger) -> int:
    from llm.network_discovery import _discover_and_notify
    from llm.server_observation import startup_discovery_targets

    online = await run_in_db(startup_discovery_targets)
    tasks = [asyncio.create_task(_discover_and_notify(server["id"])) for server in online]
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for server, result in zip(online, results, strict=True):
            if isinstance(result, BaseException):
                logger.warning(f"network discovery startup failed for {server['id']}: {result}")
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return len(online)


async def _startup_network_discovery() -> None:
    from llm.network_discovery import _sweep_all_servers, get_servers
    from loguru import logger

    try:
        servers = await run_in_db(get_servers)
        if not servers:
            return
        await _sweep_all_servers()
        online_count = await _discover_network_servers(logger)
        logger.info(
            f"network discovery startup: probed {len(servers)} server(s), "
            f"{online_count} online, discovery complete"
        )
    except Exception as exc:
        logger.warning(f"network discovery startup failed: {exc}")


async def _begin_startup(app: FastAPI, logger) -> None:
    """Start log capture, run startup init off the loop, then bind loop services.

    Capture starts first, so startup's own phase timings and errors reach the conductor log
    store. It never raises: a failure leaves capture off. This runs before ``lifespan``'s ``try``, so a
    failure here stops capture itself, draining the writer so the failure's own records reach the store.
    """
    await asyncio.to_thread(start_corsia_logs)
    try:
        log_darwin_resource_policy(logger)
        configure_sqlite_fetch_switch_interval()
        with startup_progress.publishing():
            await app_startup_init.initialize_startup_off_loop(logger)
        app_loop.capture(asyncio.get_running_loop())
        child_launch.install(asyncio.get_running_loop())
        from connections.mail.draft_format_conversion import convert_open_drafts
        await convert_open_drafts()
        from llm.live_cost_map import start_refresh

        if not getattr(app.state, "litellm_cost_map_offline", False):
            start_refresh()
    except BaseException:
        stop_runtime_logs(logger)
        raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start and stop backend runtime services for the FastAPI app."""
    from loguru import logger

    if hasattr(sys, "_is_gil_enabled"):
        logger.info("backend startup: GIL enabled={}", sys._is_gil_enabled())
    await _begin_startup(app, logger)
    startup_tasks: list[asyncio.Task | None] = [None, None, None, None, None, None]
    body_cancel: asyncio.CancelledError | None = None
    restore_signals = chain_stop_signals()
    try:
        from api.usage_rollup import schedule_refresh as schedule_usage_rollup_refresh
        from automation import restart_startup
        from doceditor.live_runtime import start_documents
        from connections.account_leftovers import remove_startup_leftovers
        from llm.lifecycle import autostart_local_providers
        from tools.agent_shell_tools import start_prefetch
        from tools.mcp_runtime import start_connected_app_runtime
        from host_access import browser_copy_sweep, browser_download, browser_file_chooser, browser_orphan
        from host_access.processes import PROCESS_OWNER

        try:
            startup_tasks[5] = await adopt_and_upgrade(logger)
        except Exception as exc:
            logger.warning(f"oMLX startup reconciliation failed: {exc}")
        try:
            await asyncio.to_thread(browser_orphan.close_dead_sessions, PROCESS_OWNER.browser_sessions().socket_dir)
            for sweep in (browser_copy_sweep.sweep, browser_download.sweep_abandoned, browser_file_chooser.sweep_abandoned):
                await asyncio.to_thread(sweep)
        except Exception:
            logger.warning("browser orphan cleanup failed; startup continues", exc_info=True)
        await remove_startup_leftovers()
        start_prefetch()
        await start_connected_app_runtime()

        startup_tasks[0] = asyncio.create_task(autostart_local_providers())
        startup_tasks[1] = asyncio.create_task(_startup_cloud_discovery())
        startup_tasks[2] = asyncio.create_task(_startup_network_discovery())
        startup_tasks[3] = asyncio.create_task(_startup_harness_discovery())
        recovered, wakes, rolled_back_operation = await restart_startup.run_startup_reconcile(logger)
        await _start_runtime_services()
        from core.devices_runtime import runtime as devices_runtime
        from infra.settings import get_devices_enabled, get_devices_outside_address
        enabled, outside_address = await asyncio.gather(run_in_db(get_devices_enabled), run_in_db(get_devices_outside_address))
        await devices_runtime.restore(app, enabled, outside_address)
        await _start_otlp_listener()
        from infra.relay_client import client as relay_client
        await relay_client.restore()
        await start_documents()
        await resume_local_setup()
        schedule_usage_rollup_refresh()
        from infra.usage_summary import record_current_install_week

        await run_in_db(record_current_install_week)
        startup_tasks[4] = asyncio.create_task(
            restart_startup.run_startup_drive(
                startup_tasks[3], recovered, wakes, rolled_back_operation, logger,
            ),
        )
        start_head_checks_rearm()
        startup_progress.finish()
        yield
    except asyncio.CancelledError as exc:
        body_cancel = exc
    finally:
        startup_progress.fail("startup stopped before it finished")
        app_loop.clear()
        restore_signals()
        try:
            await _shutdown_runtime_services(startup_tasks)
        except BaseException as cleanup_failure:
            if body_cancel is not None:
                raise body_cancel from cleanup_failure
            raise
    if body_cancel is not None:
        raise body_cancel


async def _run_cleanup_owner(name: str, awaitable, logger):
    """Run one async cleanup owner without letting it skip later owners."""
    result, pending_cancel = await join_cleanup_owner(awaitable)
    failure = result if isinstance(result, BaseException) else None
    if isinstance(result, asyncio.CancelledError):
        logger.warning(f"shutdown: {name} cancelled")
    elif failure is not None:
        logger.warning(f"shutdown: {name} failed: {failure}")
    return failure, pending_cancel


async def _shutdown_forks(logger):
    """Stop disposable forks before provider transports and checkpoint wakes."""
    try:
        from app_shutdown_runtime import shutdown_fork_owners

        return await _run_cleanup_owner("fork cleanup", shutdown_fork_owners(), logger)
    except Exception as exc:
        logger.warning(f"shutdown: fork cleanup failed: {exc}")
        return exc, None


async def _shutdown_host_access(logger):
    """Gracefully detach exact lease supervisors before storage teardown."""
    try:
        from host_access.supervisor import shutdown_host_access_supervisors

        return await _run_cleanup_owner(
            "host-access supervisor cleanup",
            shutdown_host_access_supervisors(),
            logger,
        )
    except Exception as exc:
        logger.warning(f"shutdown: host-access supervisor cleanup failed: {exc}")
        return exc, None


async def _shutdown_host_processes(logger):
    """Terminate all owned host process groups after harness quiescence."""
    from host_access.processes import PROCESS_OWNER
    from host_access.supervisor import configure_host_access_terminal_callback

    try:
        return await _run_cleanup_owner(
            "host process cleanup",
            PROCESS_OWNER.shutdown(),
            logger,
        )
    except Exception as exc:
        logger.warning(f"shutdown: host process cleanup failed: {exc}")
        return exc, None
    finally:
        configure_host_access_terminal_callback(None)


def _fork_task_count() -> int:
    from core.fork_runtime import fork_task_count

    return fork_task_count()


def _host_access_owner_count() -> int:
    from host_access.supervisor import host_access_supervisor_count

    return host_access_supervisor_count()


def _host_process_owner_count() -> int:
    from host_access.processes import PROCESS_OWNER

    return PROCESS_OWNER.live_count()


async def _shutdown_harnesses(logger):
    """Attempt both harness owners and return the first shutdown failure."""
    pending_cancel = None
    failures = []
    try:
        from subagents.cc_runtime import shutdown_all as shutdown_cc

        cc_failure, cc_cancel = await _run_cleanup_owner(
            "cc subagent shutdown_all", shutdown_cc(), logger,
        )
    except Exception as exc:
        logger.warning(f"shutdown: cc subagent shutdown_all failed: {exc}")
        cc_failure, cc_cancel = exc, None
    if cc_failure is not None:
        failures.append(cc_failure)
    pending_cancel = pending_cancel or cc_cancel

    try:
        from subagents.codex_runtime import shutdown_all as shutdown_codex

        codex_failure, codex_cancel = await _run_cleanup_owner(
            "codex subagent shutdown_all", shutdown_codex(), logger,
        )
    except Exception as exc:
        logger.warning(f"shutdown: codex subagent shutdown_all failed: {exc}")
        codex_failure, codex_cancel = exc, None
    if codex_failure is not None:
        failures.append(codex_failure)
    pending_cancel = pending_cancel or codex_cancel
    return (failures[0] if failures else None), pending_cancel


def _validate_shutdown_owners(
    remaining: dict[str, object],
    failures: tuple[BaseException | None, ...],
    *,
    process_failure,
    pending_cancel,
    logger,
) -> None:
    owner_failure = next((failure for failure in failures if failure is not None), None)
    has_remaining = any(remaining.values())
    if not has_remaining and owner_failure is None:
        return
    if has_remaining:
        logger.error(f"shutdown retained live owners: {remaining}")
    if pending_cancel is not None:
        raise pending_cancel
    if has_remaining:
        raise RuntimeError(f"shutdown retained live owners: {remaining}") from owner_failure
    assert owner_failure is not None
    if owner_failure is not process_failure:
        raise owner_failure
    logger.error(
        "shutdown process cleanup reported a failure after retaining no live "
        f"owners; process exit will continue: {owner_failure}"
    )


async def _start_otlp_listener() -> None:
    """Open the loopback measure receiver; tests start it only when CORSIA_OTLP_PORT names a port."""
    import os

    from infra.otlp_listener import PORT_ENV, listener

    if os.environ.get("CORSIA_TEST_MODE") == "1" and PORT_ENV not in os.environ:
        return
    await listener.start()


async def _shutdown_mcp_sessions(logger):
    from tools.mcp_runtime import stop_mcp_runtime

    return await _run_cleanup_owner("MCP sessions", stop_mcp_runtime(), logger)


async def _shutdown_runtime_services(startup_tasks: list[asyncio.Task | None]) -> None:
    """Quiesce exact runtime owners before product and storage teardown."""
    from loguru import logger as _log_shutdown

    stop_watching_omlx()  # an oMLX exit during shutdown is never a crash
    from app_shutdown_runtime import (
        shutdown_agent_pool, shutdown_handoffs_and_background_tasks, shutdown_listeners,
    )

    pending_cancel = await _shutdown_owned_tasks(startup_tasks, _log_shutdown)
    listener_failures, pending_cancel = await shutdown_listeners(
        _log_shutdown, pending_cancel, _run_cleanup_owner,
    )
    host_access_failure, host_access_cancel = await _shutdown_host_access(_log_shutdown)
    pending_cancel = pending_cancel or host_access_cancel
    fork_failure, fork_cancel = await _shutdown_forks(_log_shutdown)
    pending_cancel = pending_cancel or fork_cancel
    (rollup_failure, refresh_failure), refresh_cancel = await shutdown_refresh_owners(
        _log_shutdown, _run_cleanup_owner,
    )
    pending_cancel = pending_cancel or refresh_cancel
    native_cancel = await shutdown_native_turns(_log_shutdown)
    pending_cancel = pending_cancel or native_cancel
    harness_failure, harness_cancel = await _shutdown_harnesses(_log_shutdown)
    pending_cancel = pending_cancel or harness_cancel

    mcp_failure, mcp_cancel = await _shutdown_mcp_sessions(_log_shutdown)
    pending_cancel = pending_cancel or mcp_cancel

    pending_cancel = await fold_idle_checkpoint_shutdown(_log_shutdown, pending_cancel)

    process_failure, process_cancel = await _shutdown_host_processes(_log_shutdown)
    pending_cancel = pending_cancel or process_cancel

    handoff_failure, background_failure, pending_cancel = await shutdown_handoffs_and_background_tasks(
        _log_shutdown, pending_cancel, _run_cleanup_owner,
    )

    pool_failure, pending_cancel = await shutdown_agent_pool(_log_shutdown, pending_cancel, _run_cleanup_owner)
    from infra.agent_pool import live_children as pool_live_children

    remaining_forks, fork_count_failure = count_shutdown_owner(
        "fork", _fork_task_count, _log_shutdown,
    )
    remaining_host_access, host_access_count_failure = count_shutdown_owner(
        "host-access", _host_access_owner_count, _log_shutdown,
    )
    remaining_processes, process_count_failure = count_shutdown_owner(
        "host process", _host_process_owner_count, _log_shutdown,
    )
    _validate_shutdown_owners(
        {
            "agent_pool_children": pool_live_children(),
            "native": remaining_native_owners(),
            "awaited_handoffs": app_loop.awaited_count(),
            "background_tasks": background_remaining(),
            "forks": remaining_forks,
            "host_access": remaining_host_access,
            "host_processes": remaining_processes,
            "idle_checkpoint_timers": remaining_idle_timers(),
        },
        (
            fork_failure, fork_count_failure, host_access_count_failure,
            process_count_failure, rollup_failure, refresh_failure, harness_failure,
            process_failure, host_access_failure, *listener_failures, mcp_failure,
            handoff_failure, background_failure, pool_failure,
        ),
        process_failure=process_failure,
        pending_cancel=pending_cancel,
        logger=_log_shutdown,
    )

    from app_shutdown_storage import finish_storage_shutdown
    await finish_storage_shutdown(
        _log_shutdown, pending_cancel, run_cleanup_owner=_run_cleanup_owner, shutdown_pool=shutdown_pool,
    )
