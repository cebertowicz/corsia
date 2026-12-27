"""Cancellation and joining of lifecycle-owned background tasks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable

from app_shutdown_join import join_cleanup
from app_startup_runtime import RUNTIME_LOOP_TASKS
from infra import state


async def shutdown_owned_tasks(
    startup_tasks: list[asyncio.Task | None], logger,
):
    """Cancel and join exact background and finite startup tasks, and stop held vendor and app sign-ins."""
    from connections.account_controls import stop_all_signins
    from connections.google.oauth import stop_all_signins as stop_google_signins
    from connections.microsoft.oauth import stop_all_signins as stop_microsoft_signins
    from jobs.corrections_realtime import shutdown as stop_corrections_classifier
    from llm.local_setup import flight_task
    from llm.local_setup_prepare import prepare_task
    from llm.local_setup_stop import delete_tasks
    from llm.live_cost_map import refresh_task
    from tools.agent_shell_tools import prefetch_task as agent_tool_prefetch_task
    from tools.mcp_oauth_flow import stop_all as stop_app_signins

    owned_tasks = [
        *((label, getattr(state, attr, None)) for label, attr in RUNTIME_LOOP_TASKS),
        (
            "GitHub ownership login refresh",
            getattr(state, "_github_ownership_login_task", None),
        ),
        ("local model setup", flight_task()),
        *(("stopped download delete", task) for task in delete_tasks()),
        ("local model pick", prepare_task()),
        ("agent tool prefetch", agent_tool_prefetch_task()),
        ("LiteLLM cost map refresh", refresh_task()),
        *zip(
            ("provider auto-start", "cloud discovery", "network discovery",
             "harness discovery", "continuity drive", "managed oMLX upgrade"),
            startup_tasks,
            strict=True,
        ),
    ]
    exact_tasks: list[Awaitable[object]] = []
    exact_labels: list[str] = []
    # A startup task that already ended with an exception reported that failure while it ran.
    # Joining it returns the same exception, but nothing here cleaned it up, so calling it a
    # cleanup failure would name a cause this shutdown never had.
    ended_with: dict[int, BaseException] = {}
    for label, task in owned_tasks:
        if (
            task is None
            or not hasattr(task, "__await__")
            or any(task is exact for exact in exact_tasks)
        ):
            continue
        index = len(exact_tasks)
        exact_tasks.append(task)
        exact_labels.append(label)
        if task.done():
            if not task.cancelled() and (exception := task.exception()) is not None:
                ended_with[index] = exception
        else:
            task.cancel()
    if any(
        isinstance(task, asyncio.Future) and task.get_loop() is not asyncio.get_running_loop()
        for task in exact_tasks
    ):
        raise RuntimeError("shutdown task attached to a different loop")
    # A held vendor login must not outlive the backend: Codex's would keep its one callback port.
    exact_tasks.append(stop_all_signins())
    exact_labels.append("account sign-in")
    exact_tasks.append(stop_google_signins())
    exact_labels.append("Google account sign-in")
    exact_tasks.append(stop_microsoft_signins())
    exact_labels.append("Microsoft account sign-in")
    # Likewise a pending connected-app sign-in's loopback listener and its expiry timer.
    exact_tasks.append(stop_app_signins())
    exact_labels.append("connected-app sign-in")
    exact_tasks.append(stop_corrections_classifier())
    exact_labels.append("corrections classifier")
    results, pending_cancel = await join_cleanup(exact_tasks)
    for index, (label, result) in enumerate(zip(exact_labels, results, strict=True)):
        if isinstance(result, BaseException) and not isinstance(
            result, asyncio.CancelledError,
        ):
            # Every failure is still reported here at least once, under what it was.
            if (earlier := ended_with.pop(index, None)) is not None:
                logger.warning(f"shutdown: {label} had already failed: {earlier}")
                continue
            logger.warning(f"shutdown: {label} cleanup failed: {result}")
    return pending_cancel
