"""Adopt supervised oMLX processes and start the managed upgrade before fan-out."""

from __future__ import annotations

import asyncio

from infra.db_async import run_in_db


def _reconcile_servers(servers: list[dict], logger) -> dict[str, int]:
    """Adopt or clear each oMLX pid record and return adopted server IDs and PIDs."""
    from llm.providers.omlx_supervisor import reconcile

    adopted: dict[str, int] = {}
    for server in servers:
        if server.get("provider") != "omlx":
            continue
        result = reconcile({"server_id": server["id"]})
        if result.get("adopted"):
            adopted[server["id"]] = result["pid"]
            logger.info(f"oMLX supervisor: adopted pid {result['pid']} for {server['id']}")
        elif result.get("cleared"):
            logger.info(f"oMLX supervisor: cleared stale pid {result['pid']} for {server['id']}")
    return adopted


async def _stop_removed(server_id: str, logger) -> None:
    from llm.providers.omlx_supervisor import stop_confirmed

    if not await stop_confirmed(server_id):
        logger.warning(f"oMLX supervisor: could not confirm that removed server {server_id} stopped")


async def adopt_and_upgrade(logger) -> asyncio.Task | None:
    """Adopt and gate an outdated managed server before startup work can run.

    One turned off in CORSIA but still running is not replaced; it is only asked to require its key.
    One removed from CORSIA but still running is stopped: nothing in Settings can reach it.
    """
    from llm.local_sources import corsia_omlx_server
    from llm.network_discovery import get_servers
    from llm.providers.omlx_settings import require_key
    from llm.providers.omlx_supervisor import schedule_startup_upgrade, watch

    servers = await run_in_db(get_servers)
    adopted = await run_in_db(_reconcile_servers, servers or [], logger)
    managed = corsia_omlx_server(servers or [], include_disabled=True)
    server_id = managed["id"] if managed and managed["id"] in adopted else None
    # A queued exit callback cannot run before the managed admission gate closes.
    for adopted_id, pid in adopted.items():
        watch(adopted_id, pid)
    if managed is None:
        removed = corsia_omlx_server(await run_in_db(get_servers, "omlx", "removed"))
        return asyncio.create_task(_stop_removed(removed["id"], logger)) if removed else None
    if server_id is None:
        return None
    if managed.get("status") == "disabled":
        return asyncio.create_task(require_key(server_id))
    return schedule_startup_upgrade(server_id)
