"""oMLX prompt-cache reads: block-level probe and server cache stats."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from llm.providers.omlx_endpoints import OmlxAdminError, admin_request

log = logging.getLogger("llm.providers.omlx")


async def probe_cache(
    cfg: dict,
    model_id: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    chat_template_kwargs: dict[str, Any] | None = None,
    thinking_budget: int | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Probe oMLX block-level cache state for a prefix without running prefill."""
    if not model_id:
        return {"ok": False, "message": "probe_cache requires explicit model_id"}

    body: dict[str, Any] = {"model_id": model_id, "messages": messages}
    if tools:
        body["tools"] = tools
    if chat_template_kwargs:
        body["chat_template_kwargs"] = chat_template_kwargs
    if thinking_budget is not None:
        body["thinking_budget"] = thinking_budget
    # Same reason as warm_cache: a probe that omits the effort measures a
    # different prefix than the one the turn will actually send.
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort

    try:
        resp = await admin_request(cfg, "POST", "/cache/probe", json=body)
        if resp.status_code != 200:
            return {"ok": False, "message": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        data = resp.json() or {}
        return {
            "ok": True,
            "model_id": data.get("model_id"),
            "model_loaded": data.get("model_loaded", False),
            "total_tokens": data.get("total_tokens", 0),
            "block_size": data.get("block_size", 0),
            "total_blocks": data.get("total_blocks", 0),
            "blocks_ssd_hot": data.get("blocks_ssd_hot", 0),
            "blocks_ssd_disk": data.get("blocks_ssd_disk", 0),
            "blocks_cold": data.get("blocks_cold", 0),
            "ssd_hit_tokens": data.get("ssd_hit_tokens", 0),
            "cold_tokens": data.get("cold_tokens", 0),
        }
    except (httpx.HTTPError, ValueError, OmlxAdminError) as e:
        log.warning("probe_cache failed: %s", e)
        return {"ok": False, "message": str(e)}


async def get_cache_stats(cfg: dict) -> dict[str, Any]:
    """Fetch SSD + hot-cache stats via admin ``/stats``. Requires api_key."""
    try:
        resp = await admin_request(cfg, "GET", "/stats")
        if resp.status_code == 200:
            return {"ok": True, **(resp.json() or {})}
        return {"ok": False, "message": f"HTTP {resp.status_code}"}
    except Exception as e:
        log.warning("get_cache_stats failed: %s", e)
        return {"ok": False, "message": str(e)}
