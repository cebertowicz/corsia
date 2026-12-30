"""Health sweep for one managed (oMLX) server.

Every collaborator is reached through ``network_discovery`` at call time, so
the sweep reads and writes exactly what the rest of the sweep loop does.
"""

from __future__ import annotations

import httpx

from llm.server_observation import record_reachable, record_unreachable, set_key_refusal
from llm.server_observation import record_load


async def sweep_managed(client: httpx.AsyncClient, server: dict) -> None:
    """Ping known endpoints and aggregate the managed (oMLX) server status."""
    from llm import network_discovery as nd
    from llm.managed_omlx_binary import is_corsia_managed_server
    from llm.providers.omlx_cache_loss import about_to_ask, check_after_sweep
    from llm.providers.omlx_public_probe import probe_registered_with_cause

    sid = server["id"]
    generation = nd.observation_generation(sid)
    port = server["port"]
    endpoints = await nd.run_in_db(nd.get_endpoints, sid)
    asked = await about_to_ask(sid) if is_corsia_managed_server(server) else None

    any_ok = False
    fastest_latency: int | None = None
    latest_data: dict | None = None
    causes: set[str] = set()

    for endpoint in endpoints:
        result, cause = await probe_registered_with_cause(client, sid, endpoint["host"], port)
        if cause:
            causes.add(cause)
        if result is None:
            continue
        host, latency_ms, latest_data = result
        await nd.run_in_db(
            nd.upsert_endpoint, sid, host, ok=True, latency_ms=latency_ms,
            generation=generation,
        )
        any_ok = True
        if fastest_latency is None or latency_ms < fastest_latency:
            fastest_latency = latency_ms

    # The one writer of why an oMLX server refuses CORSIA, replaced on every pass: a cause only
    # when no address answered, so a server reachable at any address never shows one.
    set_key_refusal(sid, None if any_ok else ("refused" if "refused" in causes else ("needed" if causes else None)),
                    generation=generation)
    # The same pass's reading of how busy the seat is, which the model catalog reports to agents.
    record_load(sid, latest_data if any_ok else None, generation=generation)

    if any_ok and latest_data is not None:
        loaded = latest_data.get("loaded_models") or []
        await record_reachable(
            server,
            loaded={m for m in loaded if isinstance(m, str) and m},
            generation=generation,
            latency_ms=fastest_latency,
            # oMLX reports the memory its loaded models use, in bytes.
            memory_used_mb=int(latest_data.get("model_memory_used") or 0) // (1024 ** 2),
            gpu_info=latest_data.get("device"),
            machine_id=latest_data.get("machine_id"),
        )
        if asked:
            await check_after_sweep(sid, latest_data, asked)
    else:
        await record_unreachable(server, generation=generation)
