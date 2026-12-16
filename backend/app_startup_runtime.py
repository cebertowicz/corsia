"""Startup of runtime services after MCP discovery and durable recovery."""

import asyncio
import sys

from events.connectors.github_notifications import notifications_poll_loop
from events.connectors.github_pr_quiet_watch import pr_quiet_watch_loop
from events.connectors.mail_poller import mail_poll_loop
from infra import state
from infra.cpu_sampler import apply_cpu_profiler, stop_cpu_sampler
from infra.loop_stall_stacks import loop_stall_stacks_loop
from infra.otel_logs.lifecycle import stop_corsia_logs
from jobs.nightly import nightly_job_loop
from library.producer import library_refresh_loop
from subagents.cc_idle_retirement import idle_retirement_loop
from thread.idle_checkpoint import rearm_idle_checkpoints


# sqlite3 releases the GIL around every prepare and every fetched row, so a
# database read on a busy server waits about one switch interval per handoff
# for each thread competing for the GIL. At 0.1 ms, a Measurement read that
# takes 1.3 s on a quiet server took 19 s with four busy Python threads; at
# 0.02 ms it took 4-5 s, and four CPU-bound threads lost about 8% throughput.
SQLITE_FETCH_SWITCH_INTERVAL_SECONDS = 0.00002


def configure_sqlite_fetch_switch_interval() -> None:
    """Reduce GIL handoff latency before database workers begin running."""
    sys.setswitchinterval(SQLITE_FETCH_SWITCH_INTERVAL_SECONDS)


def log_darwin_resource_policy(logger) -> None:
    """Observe the process and startup thread without changing their policies."""
    if sys.platform != "darwin":
        return
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        get_io = libc.getiopolicy_np
        get_io.argtypes = [ctypes.c_int, ctypes.c_int]
        get_io.restype = ctypes.c_int
        policies = []
        for scope in (0, 1):  # disk; process and startup thread
            value = get_io(0, scope)
            if value < 0:
                raise OSError(ctypes.get_errno(), f"getiopolicy_np scope {scope} failed")
            policies.append(value)
        process, thread = policies
        role, count, default = ctypes.c_int(), ctypes.c_uint(1), ctypes.c_int(0)
        get_task = libc.task_policy_get
        get_task.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                             ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_int)]
        get_task.restype = ctypes.c_int
        task = ctypes.c_uint.in_dll(libc, "mach_task_self_").value
        result = get_task(task, 1, ctypes.byref(role), ctypes.byref(count), ctypes.byref(default))
        if result != 0 or count.value != 1:
            raise RuntimeError(f"task_policy_get failed: {result}, count={count.value}")
        qos_fields = []
        for flavor, label in ((8, "base"), (9, "override")):
            values, qos_count, qos_default = (ctypes.c_int * 2)(), ctypes.c_uint(2), ctypes.c_int(0)
            result = get_task(task, flavor, values, ctypes.byref(qos_count), ctypes.byref(qos_default))
            if result != 0 or qos_count.value != 2:
                raise RuntimeError(f"task_policy_get flavor {flavor} failed: {result}, count={qos_count.value}")
            for index, (kind, prefix) in enumerate((("latency", 0xFF0000), ("throughput", 0xFE0000))):
                raw = values[index] & 0xFFFFFFFF
                names = {0: "UNSPECIFIED", **{prefix | (tier + 1): f"TIER_{tier}" for tier in range(6)}}
                qos_fields.append(f"task_{label}_{kind}=0x{raw:x}({names.get(raw, 'UNKNOWN')})")
            qos_fields.append(f"task_{label}_default={qos_default.value}")
        io_names = {0: "DEFAULT", 1: "IMPORTANT", 2: "PASSIVE", 3: "THROTTLE", 4: "UTILITY", 5: "STANDARD"}
        roles = {-1: "RENICED", 0: "UNSPECIFIED", 1: "FOREGROUND_APPLICATION", 2: "BACKGROUND_APPLICATION",
                 3: "CONTROL_APPLICATION", 4: "GRAPHICS_SERVER", 5: "THROTTLE_APPLICATION",
                 6: "NONUI_APPLICATION", 7: "DEFAULT_APPLICATION", 8: "DARWINBG_APPLICATION",
                 9: "USER_INIT_APPLICATION"}
        logger.info("startup resource policy: io_policy_process={}({}) io_policy_thread={}({}) "
                    "task_role={}({}) task_role_default={} {}", process, io_names.get(process, "UNKNOWN"),
                    thread, io_names.get(thread, "UNKNOWN"), role.value, roles.get(role.value, "UNKNOWN"),
                    default.value, " ".join(qos_fields))
    except Exception as exc:
        logger.warning("startup resource policy unavailable: {}: {}", type(exc).__name__, exc)


#: Every background loop this module starts, as (shutdown label, ``state``
#: attribute). The lifespan cancels and joins exactly these at shutdown.
RUNTIME_LOOP_TASKS: tuple[tuple[str, str], ...] = (
    ("idle checkpoint recovery", "_idle_recovery_task"),
    ("nightly job", "_nightly_job_task"),
    ("network health", "_network_health_task"),
    ("turn-buffer sweeper", "_turn_buffer_sweeper"),
    ("plan liveness", "_plan_liveness_task"),
    ("presence sweep", "_presence_sweep_task"),
    ("cc idle retirement", "_cc_idle_retirement_task"),
    ("github notifications", "_github_notifications_task"),
    ("github head checks re-arm", "_head_checks_rearm_task"),
    ("github agents notifications", "_github_notifications_agents_task"),
    ("mail poller", "_mail_poller_task"),
    ("library refresh", "_library_refresh_task"),
    ("pr quiet watch", "_pr_quiet_watch_task"),
    ("request timing flush", "_request_timing_flush_task"),
    ("live bulletin feed", "_live_bulletin_task"),
    ("loop stall stacks", "_loop_stall_stacks_task"),
)


async def resume_local_setup() -> None:
    """Restore managed-model state and resume durable setup work after a restart.

    Each step is independent and none can stop the app: a failure is logged and
    local inference reports its own state.
    """
    import logging

    from infra.db_async import run_in_db
    from infra.failure_reference import new_reference
    from llm.local_setup import record_resume_failure
    from llm.local_model import backfill_legacy_record
    from llm.local_setup_flow import resume_pending_setup
    from llm.local_setup_runtime import rename_managed_server
    from onboarding.local_download_wake import resume_pending_local_download

    steps = (
        ("name the managed server", lambda: run_in_db(rename_managed_server)),
        ("record an earlier setup's model", lambda: asyncio.to_thread(backfill_legacy_record)),
        ("resume local setup", resume_pending_setup),
        ("resume local download notice", resume_pending_local_download),
    )
    for label, step in steps:
        try:
            await step()
        except Exception:
            ref = new_reference("local")
            logging.getLogger(__name__).warning("Local setup startup step failed (%s) reference=%s", label, ref, exc_info=True)
            if label in {"record an earlier setup's model", "resume local setup", "resume local download notice"}:
                record_resume_failure(ref)


async def _startup_harness_discovery() -> list[dict]:
    """Re-ask Claude/Codex for every signed-in account's catalog once at backend startup."""
    from connections.startup import reask_harness_catalogs

    return await reask_harness_catalogs()


async def _cleanup_terminal_lease_processes(lease: dict) -> None:
    """Terminate exactly the process groups owned by one terminal lease."""
    from host_access.processes import PROCESS_OWNER

    await PROCESS_OWNER.terminate_lease(
        str(lease["id"]),
        reason=f"lease_{lease['state']}",
        shutdown=lease.get("terminal_reason") == "backend_shutdown",
    )


#: Upper bound on how long startup waits for the own-login lookup; the lookup
#: itself times out at 2 s, so this only guards a wedged worker thread.
_OWN_LOGIN_STARTUP_WAIT_SECONDS = 3.0


async def _start_github_ownership_refresh() -> None:
    """Resolve GitHub ownership identity before any event is routed.

    The server accepts webhooks only after startup completes, and the
    notifications poller starts below, so a bounded wait here means the
    first routed PR event already sees the login when ``gh`` is reachable.
    """
    from events.connectors.github_ownership import refresh_own_login

    task = asyncio.create_task(asyncio.to_thread(refresh_own_login))
    state._github_ownership_login_task = task
    await asyncio.wait({task}, timeout=_OWN_LOGIN_STARTUP_WAIT_SECONDS)


def stop_runtime_logs(logger) -> None:
    """Stop diagnostics, then detach log capture before storage teardown."""
    stop_cpu_sampler()
    stop_corsia_logs(logger)


def _apply_saved_cpu_profiler() -> None:
    """Start the sampler at boot when the saved flag (or the env override) asks."""
    from infra.settings import get_feature_flags

    apply_cpu_profiler(bool(get_feature_flags().get("cpu_profiler", False)))


def report_classifier_download_failure(state: dict) -> None:
    """Tell the owner, through the existing classifier failure notice, when a startup download ends with nothing installed.

    An installed version keeps serving and is noticed by the worker if it is damaged, so a failure then stays a warning.
    """
    import infra.app_loop as app_loop
    from automation.update_failure_notice import tell_conductor_about_corrections_classifier_failure
    from core.corrections_asset_files import newest_pin
    from jobs.corrections_assets import installed

    if installed():
        return
    try:
        app_loop.submit(tell_conductor_about_corrections_classifier_failure(
            newest_pin(), str(state.get("code") or "download failed"), str(state.get("reason") or "The download failed."),
        ))
    except app_loop.AppLoopUnavailable:
        from loguru import logger

        logger.warning("Corrections classifier failure notice not sent: no live event loop")


def _start_current_corrections_classifier() -> None:
    """Carry on a download setup asked for, and adopt a missing pinned classifier once the first account exists.

    Disposable test runs fetch nothing unless they point the flight at their own release host.
    """
    import os

    from core.corrections_asset_download import BASE_URL_ENV
    from core.corrections_asset_download import FLIGHT as classifier_download
    from core.corrections_asset_files import current_asset_verified
    from infra import accounts

    if os.environ.get("CORSIA_TEST_MODE") == "1" and not os.environ.get(BASE_URL_ENV):
        return
    classifier_download.resume(on_failure=report_classifier_download_failure)
    if accounts.has_users() and not current_asset_verified():
        classifier_download.start(on_failure=report_classifier_download_failure)


def _schedule_pinned_harness_install() -> None:
    """Install CORSIA's Claude Code and Codex copies off the startup path; nothing waits on the download.

    Disposable test runs fetch nothing.
    """
    import os

    import infra.app_loop as app_loop
    from connections.pinned_harness import install_used_harnesses

    if os.environ.get("CORSIA_TEST_MODE") == "1":
        return
    app_loop.submit(install_used_harnesses())


def _schedule_comment_search_fill() -> None:
    """Index chat comments stored before their search index existed, off the startup path, in short batches."""
    import infra.app_loop as app_loop
    from infra.comment_search_fill import run_fill

    app_loop.submit(run_fill())


def _schedule_pane_census() -> None:
    """TEMPORARY with ``registry/pane_census.py``: log the file-list row counts on the bulk read lane.

    Scheduled after restart recovery and the workspace passes, so the counts see what those passes
    left, and nothing on the startup path waits on the scan.
    """
    import infra.app_loop as app_loop
    from infra.db_async import run_bulk
    from registry.pane_census import log_census

    async def census() -> None:
        await run_bulk(log_census)

    app_loop.submit(census())


def _schedule_current_corrections_classifier() -> None:
    """Reconcile off the startup path: verifying the installed asset hashes its files, and nothing waits on the result."""
    import infra.app_loop as app_loop

    async def reconcile() -> None:
        await asyncio.to_thread(_start_current_corrections_classifier)

    app_loop.submit(reconcile())


def _configure_helper_pool() -> None:
    """Open the helper pool for this lifespan and choose, once, which callers may use it."""
    from infra.agent_pool import activate as activate_agent_pool
    from infra.agent_pool_route import configure as configure_agent_pool_route
    from infra.search_pool_route import configure as configure_search_pool_route

    activate_agent_pool()
    configure_search_pool_route()
    configure_agent_pool_route()


async def _reconcile_startup_forks() -> None:
    """Checkpoints, review forks and side runs: none survives a restart, each settled in this order."""
    from core.artifact_review_capture import reconcile_startup_reviews
    from core.checkpoint_runtime import reconcile_startup_checkpoints
    from core.comment_side_run_runtime import reconcile_startup_side_runs

    await reconcile_startup_checkpoints()
    await reconcile_startup_reviews()
    await reconcile_startup_side_runs()


async def _start_runtime_services() -> None:
    # First, so a stall anywhere in the startup work below is recorded too.
    state._loop_stall_stacks_task = asyncio.create_task(loop_stall_stacks_loop())
    _configure_helper_pool()
    # The database is initialized by now; capture already started in the
    # lifespan, before the first database write.
    await asyncio.to_thread(_apply_saved_cpu_profiler)
    await _start_github_ownership_refresh()
    try:
        from llm.network_discovery import health_sweep_loop

        state._network_health_task = asyncio.create_task(health_sweep_loop())
    except Exception as exc:
        from loguru import logger

        logger.warning(f"Health sweep startup failed: {exc}")
    from automation.continuation.recovery import startup_recover

    await startup_recover()
    await _reconcile_startup_forks()
    from connections.mailhost.check import settle_after_restart

    await settle_after_restart()
    from core import placement_worker

    placement_worker.poke()
    state._idle_recovery_task = asyncio.create_task(rearm_idle_checkpoints())
    state._nightly_job_task = asyncio.create_task(nightly_job_loop())
    from core.corrections_asset_download import recover_interrupted_install
    from core.corrections_asset_signals import set_corrections_waker
    from jobs.corrections_realtime import startup_scan

    set_corrections_waker(startup_scan)
    recover_interrupted_install()
    _schedule_current_corrections_classifier()
    _schedule_pinned_harness_install()
    _schedule_comment_search_fill()
    _schedule_pane_census()
    startup_scan()
    from automation.plan_liveness import plan_liveness_sweep_loop

    state._plan_liveness_task = asyncio.create_task(plan_liveness_sweep_loop())
    from ws.presence_control import presence_sweep_loop

    state._presence_sweep_task = asyncio.create_task(presence_sweep_loop())
    state._cc_idle_retirement_task = asyncio.create_task(idle_retirement_loop())
    state._github_notifications_task = asyncio.create_task(notifications_poll_loop())
    state._github_notifications_agents_task = asyncio.create_task(notifications_poll_loop(agents=True))
    from events.connectors.github_head_checks import rearm_pending_heads

    state._head_checks_rearm_task = asyncio.create_task(rearm_pending_heads())
    # TODO(99e36462316848ccb9dbe2e8299ed066): wire repo-activity polling after lifecycle approval.
    state._mail_poller_task = asyncio.create_task(mail_poll_loop())
    state._library_refresh_task = asyncio.create_task(library_refresh_loop())
    state._pr_quiet_watch_task = asyncio.create_task(pr_quiet_watch_loop())
    from infra.request_timing import start_flush_loop

    state._request_timing_flush_task = start_flush_loop()
    from infra.bulletin_live import live_bulletin_loop

    state._live_bulletin_task = asyncio.create_task(live_bulletin_loop())
    from infra.state import turn_buffers as state_turn_buffers

    state._turn_buffer_sweeper = state_turn_buffers.start_sweeper()
    from host_access.supervisor import (
        configure_host_access_terminal_callback,
        recover_host_access_supervisors,
    )

    configure_host_access_terminal_callback(_cleanup_terminal_lease_processes)
    from automation.managed_process_events import install as install_process_events

    install_process_events()
    await recover_host_access_supervisors()


async def _startup_cloud_discovery() -> None:
    from infra.db_async import run_in_db
    from infra.key_store_providers import provider_keys
    from llm.catalog import discover_cloud_models
    from loguru import logger

    keys = await run_in_db(provider_keys)
    for provider, key in (
        ("openai", keys.get("openai")),
        ("anthropic", keys.get("anthropic")),
    ):
        if not key:
            continue
        try:
            result = await discover_cloud_models(provider, key)
            if result["ok"]:
                logger.info(
                    f"{provider} cloud discovery: {len(result['models'])} models"
                )
        except Exception as exc:
            logger.warning(f"{provider} cloud discovery error: {exc}")
