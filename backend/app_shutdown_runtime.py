"""Runtime-owner shutdown helpers used by the application lifespan."""

from __future__ import annotations


async def shutdown_agent_pool(logger, pending_cancel, run_cleanup_owner):
    """Reap the pool's children before storage and timing are torn down."""
    from infra.agent_pool import shutdown

    failure, cancelled = await run_cleanup_owner("agent pool", shutdown(), logger)
    return failure, pending_cancel or cancelled


async def shutdown_handoffs_and_background_tasks(logger, pending_cancel, run_cleanup_owner):
    """Drain the awaited handoffs, then the background work they left behind."""
    from infra.app_loop import drain_awaited
    from infra.background_tasks import drain as drain_background_tasks

    handoff_failure, handoff_cancel = await run_cleanup_owner(
        "awaited application handoffs", drain_awaited(), logger,
    )
    background_failure, background_cancel = await run_cleanup_owner(
        "background tasks", drain_background_tasks(), logger,
    )
    return handoff_failure, background_failure, pending_cancel or handoff_cancel or background_cancel


async def shutdown_fork_owners():
    """Join shared forks, then what a finished checkpoint starts: wakes and size saves."""
    from core.checkpoint_runtime import shutdown_checkpoint_wakes
    from core.checkpoint_sizes import shutdown_saves
    from core.fork_runtime import shutdown_forks

    try:
        await shutdown_forks()
    finally:
        await shutdown_checkpoint_wakes()
        await shutdown_saves()


async def shutdown_devices(logger, pending_cancel, run_cleanup_owner):
    """Join the Devices runtime before later lifecycle owners tear down."""
    from core.devices_runtime import runtime as devices_runtime

    failure, cancelled = await run_cleanup_owner(
        "devices listener", devices_runtime.disable(), logger,
    )
    return failure, pending_cancel or cancelled


async def shutdown_otlp_listener(logger, pending_cancel, run_cleanup_owner):
    """Stop the loopback measure receiver so no outside tool writes during teardown."""
    from infra.otlp_listener import listener as otlp_listener

    failure, cancelled = await run_cleanup_owner(
        "otlp listener", otlp_listener.stop(), logger,
    )
    return failure, pending_cancel or cancelled


async def shutdown_relay_connection(logger, pending_cancel, run_cleanup_owner):
    """Close the relay connection; the relay keeps whatever this side had not acknowledged."""
    from infra.relay_client import client as relay_client

    failure, cancelled = await run_cleanup_owner("relay connection", relay_client.stop(), logger)
    return failure, pending_cancel or cancelled


async def shutdown_listeners(logger, pending_cancel, run_cleanup_owner):
    """Stop Devices, the relay connection, then the measure receiver; each owner keeps its own failure."""
    devices_failure, pending_cancel = await shutdown_devices(logger, pending_cancel, run_cleanup_owner)
    relay_failure, pending_cancel = await shutdown_relay_connection(logger, pending_cancel, run_cleanup_owner)
    otlp_failure, pending_cancel = await shutdown_otlp_listener(logger, pending_cancel, run_cleanup_owner)
    return (devices_failure, relay_failure, otlp_failure), pending_cancel
