"""Authenticated probes for oMLX public status surfaces."""

from __future__ import annotations

import asyncio

import httpx

from llm.network_endpoints import mgmt_status_url, probe_endpoint_status
from llm.providers.omlx_public_auth import OmlxPublicAuthError, public_headers


async def probe_registered_with_cause(
    client: httpx.AsyncClient, server_id: str, host: str, port: int,
) -> tuple[tuple[str, int, dict | None] | None, str | None]:
    """Probe one registered oMLX status endpoint with its current public key.

    Returns the reading (None when unhealthy) and why the endpoint refused it for its key:
    ``needed`` (401/403, no key sent), ``refused`` (401/403 with the saved key), else None.
    """
    url = mgmt_status_url(host, port)
    try:
        headers = await public_headers({"server_id": server_id}, url=url)
    except OmlxPublicAuthError:
        return None, None
    result, status = await probe_endpoint_status(
        client, host=host, url=url, headers=headers, external=False,
    )
    if status not in (401, 403):
        return result, None
    return result, "refused" if "Authorization" in headers else "needed"


def status_queue_counts(payload: dict) -> tuple[int, int] | None:
    """The ``(active, waiting)`` request counts one ``/api/status`` payload reports, else None.

    Both or neither: a reading that carries only one of them proves nothing about how busy the
    seat is, and every reader of these counts needs that one rule.
    """
    active, waiting = payload.get("active_requests"), payload.get("waiting_requests")
    return None if active is None or waiting is None else (active, waiting)


async def probe_registered_status(
    client: httpx.AsyncClient, server_id: str, host: str, port: int,
) -> tuple[str, int, dict | None] | None:
    """:func:`probe_registered_with_cause` for a caller that needs only the reading."""
    result, _cause = await probe_registered_with_cause(client, server_id, host, port)
    return result


async def probe_registered_statuses(
    client: httpx.AsyncClient, server_id: str, endpoints: list[dict], port: int,
) -> list[tuple[str, int, dict | None] | None | BaseException]:
    """Probe every registered managed address for freshness recovery."""
    return await asyncio.gather(
        *(probe_registered_status(client, server_id, endpoint["host"], port) for endpoint in endpoints),
        return_exceptions=True,
    )
