"""Authenticated probes for oMLX public status surfaces."""

from __future__ import annotations

import asyncio

import httpx

from infra.db_async import run_in_db
from llm.network_endpoints import mgmt_status_url, probe_endpoint_status
from llm.providers.omlx_endpoints import _TIMEOUT, _resolve_endpoint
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


def status_in_use(payload: dict) -> bool | None:
    """Whether one ``/api/status`` payload reports a request or a model load; None when it doesn't say."""
    counts, loading = status_queue_counts(payload), payload.get("models_loading")
    return None if counts is None or loading is None else counts != (0, 0) or loading != 0


async def probe_registered_status(
    client: httpx.AsyncClient, server_id: str, host: str, port: int,
) -> tuple[str, int, dict | None] | None:
    """:func:`probe_registered_with_cause` for a caller that needs only the reading."""
    result, _cause = await probe_registered_with_cause(client, server_id, host, port)
    return result


async def read_status(server_id: str) -> dict:
    """One ``/api/status`` answer from the server's current address; empty when it gave none."""
    host, port = await run_in_db(_resolve_endpoint, {"server_id": server_id})
    if not host or not port:
        return {}
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        result = await probe_registered_status(client, server_id, host, int(port))
    return (result[2] if result else None) or {}


async def probe_registered_statuses(
    client: httpx.AsyncClient, server_id: str, endpoints: list[dict], port: int,
) -> list[tuple[str, int, dict | None] | None | BaseException]:
    """Probe every registered managed address for freshness recovery."""
    return await asyncio.gather(
        *(probe_registered_status(client, server_id, endpoint["host"], port) for endpoint in endpoints),
        return_exceptions=True,
    )
