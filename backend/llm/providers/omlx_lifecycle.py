"""oMLX server and model lifecycle operations."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from llm.model_metadata import extract_context_length
from llm.providers.omlx_public_auth import OmlxPublicAuthError, public_headers
from llm.providers.omlx_endpoints import (
    _TIMEOUT,
    NO_ENDPOINT,
    _api_base,
    post_model_route,
    _health_url,
    _resolve_endpoint,
)

log = logging.getLogger("llm.providers.omlx")

_LOAD_TIMEOUT = 600.0
# A 202 unload: oMLX 0.8.5 aborts the model's requests, then unloads once its
# current MLX step ends (engine_pool.request_unload / _wait_for_pending_unload).
# Measured on a 0.5B model: 1.36-1.50 s (PR #3962); larger models are unmeasured.
# 10 s is about seven times that, room for a larger model's longer step. It is
# not a cancel: past it nothing is stopped, the result says "Unloading" (not a
# failure) and the next sweep shows the model gone. Worst case for the unload
# route: the POST (up to _TIMEOUT), this wait, and one status read started just
# before the deadline (up to _TIMEOUT), about 30 s; the measured case is ~1.5 s.
_UNLOAD_DRAIN_SECONDS = 10.0
# oMLX itself re-checks every 0.1 s; 0.25 s adds at most a quarter second after
# it finishes and keeps status reads to 40 per unload at the bound.
_UNLOAD_POLL_SECONDS = 0.25
# A clean install can process tens of thousands of uncached prefix tokens.
# Keep connection failure quick while allowing that one bounded warm to finish.
_WARM_TIMEOUT = httpx.Timeout(600.0, connect=10.0)


class OmlxLoadedStateError(RuntimeError):
    """The provider could not prove a model is already loaded."""


class OmlxNoAnswerError(OmlxLoadedStateError):
    """The server gave no answer, so nothing is known about the model."""


class OmlxModelNotLoadedError(OmlxLoadedStateError):
    """The provider authoritatively reported that a model is not loaded."""


async def require_loaded_model(
    api_base: str | None,
    model: str,
    *,
    server_id: str | None = None,
) -> None:
    """Fail closed unless ``model`` is loaded in the live oMLX status snapshot.

    oMLX chat completion implicitly loads a missing model and may evict another
    one to make room. Every CORSIA-owned inference call therefore checks the
    public status surface immediately before dispatch instead of relying on the
    swept catalog cache.
    """
    provider_model_id = str(model or "").removeprefix("openai/")
    base = str(api_base or "").rstrip("/")
    if not base or not provider_model_id:
        raise OmlxLoadedStateError("oMLX loaded-state check requires endpoint and model")

    try:
        headers = await public_headers(
            {"server_id": server_id}, url=f"{base}/models/status",
        ) if server_id else {}
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.get(f"{base}/models/status", headers=headers)
    except httpx.TransportError as exc:
        # Timeouts carry no text of their own, so the error's type is named too.
        reason = ": ".join(filter(None, (type(exc).__name__, str(exc))))
        raise OmlxNoAnswerError(
            f"oMLX loaded-state check failed for {provider_model_id}: no answer ({reason})"
        ) from exc
    except (httpx.HTTPError, OmlxPublicAuthError) as exc:
        raise OmlxLoadedStateError(
            f"oMLX loaded-state check failed for {provider_model_id}: {exc}"
        ) from exc

    if response.status_code != 200:
        raise OmlxLoadedStateError(
            "oMLX loaded-state check failed for "
            f"{provider_model_id}: HTTP {response.status_code}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise OmlxLoadedStateError(
            f"oMLX loaded-state check returned invalid JSON for {provider_model_id}"
        ) from exc
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise OmlxLoadedStateError(
            f"oMLX loaded-state check returned an invalid payload for {provider_model_id}"
        )
    if any(
        isinstance(entry, dict)
        and entry.get("id") == provider_model_id
        and entry.get("loaded") is True
        for entry in models
    ):
        return
    raise OmlxModelNotLoadedError(f"model not loaded: {provider_model_id}")


async def check_server(cfg: dict) -> dict[str, Any]:
    """Ping the server's ``/health`` endpoint. Returns running + endpoint info."""
    health = _health_url(cfg)
    api_base = _api_base(cfg)
    if not health or not api_base:
        return {"running": False, "server_id": cfg.get("server_id"), "error": "Missing host/port"}
    _, port = _resolve_endpoint(cfg)
    try:
        headers = await public_headers(cfg, url=health)
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(health, headers=headers)
            return {
                "running": resp.status_code == 200,
                "api_base": api_base,
                "port": port,
                "server_id": cfg.get("server_id"),
            }
    except Exception:
        return {"running": False, "server_id": cfg.get("server_id")}


async def _loaded_snapshot(cfg: dict) -> tuple[list[dict], bool]:
    """Read once; retain known loaded rows and say whether the snapshot is complete."""
    models = await read_models_status(cfg)
    if models is None:
        return [], False
    try:
        complete = all(
            isinstance(m, dict) and bool(m.get("id")) and isinstance(m.get("loaded"), bool)
            for m in models
        )
        rows = [
            {
                "identifier": m.get("id", ""),
                "server_id": cfg.get("server_id"),
                "server_name": cfg.get("instance_name"),
                "status": "loaded",
                "size_bytes": int(m.get("estimated_size") or 0),
                "context_length": extract_context_length(m),
                "engine_type": m.get("engine_type"),
                "pinned": m.get("pinned"),
                "thinking_default": m.get("thinking_default"),
                "preserve_thinking_default": m.get("preserve_thinking_default"),
                "last_access": m.get("last_access"),
            }
            for m in models if isinstance(m, dict) and m.get("id") and m.get("loaded") is True
        ]
        return rows, complete
    except (ValueError, TypeError) as e:
        log.warning("oMLX loaded status failed: %s", e)
        return [], False


async def read_loaded(cfg: dict) -> list[dict] | None:
    """Return loaded rows only when the live status is complete."""
    rows, complete = await _loaded_snapshot(cfg)
    return rows if complete else None


async def list_loaded(cfg: dict) -> list[dict]:
    """Return the known loaded rows, or an empty list when the read fails."""
    rows, _complete = await _loaded_snapshot(cfg)
    return rows


async def read_models_status(cfg: dict) -> list | None:
    """Read the complete model status once, or report an unavailable snapshot."""
    api_base = _api_base(cfg)
    if not api_base:
        return None
    try:
        headers = await public_headers(cfg, url=f"{api_base}/models/status")
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(f"{api_base}/models/status", headers=headers)
        if resp.status_code != 200:
            log.warning("oMLX model status failed: HTTP %s", resp.status_code)
            return None
        payload = resp.json()
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            log.warning("oMLX model status failed: invalid model list")
            return None
        return models
    except (httpx.HTTPError, OmlxPublicAuthError, ValueError, TypeError) as e:
        log.warning("oMLX model status failed: %s", e)
        return None


async def list_disk_models(cfg: dict) -> list[dict]:
    """Return discovered-but-not-loaded models from ``GET /v1/models/status``."""
    models = await read_models_status(cfg)
    try:
        return [
            {
                "identifier": m.get("id", ""),
                "size_bytes": int(m.get("estimated_size") or 0),
                "context_length": extract_context_length(m),
                "server_id": cfg.get("server_id"),
                "server_name": cfg.get("instance_name"),
            }
            for m in models or [] if isinstance(m, dict) and m.get("id") and m.get("loaded") is False
        ]
    except (ValueError, TypeError) as e:
        log.warning("oMLX list_disk_models failed: %s", e)
        return []


async def load_model(cfg: dict, model_key: str, **_opts) -> dict[str, Any]:
    """Load a model through the public route (see ``omlx_endpoints.post_model_route``)."""
    api_base = _api_base(cfg)
    if not api_base:
        return {"ok": False, "message": NO_ENDPOINT}
    try:
        resp = await post_model_route(cfg, api_base, model_key, "load", timeout=_LOAD_TIMEOUT)
        if resp.status_code == 200:
            data = resp.json() if resp.content else {}
            return {"ok": True, "message": f"Loaded {model_key}", **data}
        return {
            "ok": False,
            "status": resp.status_code,
            "message": _extract_omlx_error(resp),
        }
    except Exception as e:
        return {"ok": False, "message": str(e)}


def _extract_omlx_error(resp: httpx.Response) -> str:
    """The reason in an oMLX error: admin ``{"detail"}`` or public ``{"error": {"message"}}``."""
    try:
        body = resp.json()
        if isinstance(body, dict) and "detail" in body:
            return str(body["detail"])
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
    except ValueError:
        pass
    return f"HTTP {resp.status_code}: {resp.text[:200]}"


async def _wait_until_unloaded(cfg: dict, model_key: str) -> bool:
    """Wait, at most ``_UNLOAD_DRAIN_SECONDS``, for an accepted unload to finish."""
    deadline = asyncio.get_running_loop().time() + _UNLOAD_DRAIN_SECONDS
    while True:
        rows, complete = await _loaded_snapshot(cfg)
        if complete and model_key not in {row["identifier"] for row in rows}:
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(_UNLOAD_POLL_SECONDS)


async def unload_model(cfg: dict, model_key: str) -> dict[str, Any]:
    """Unload a model through the public route (see ``omlx_endpoints.post_model_route``).

    oMLX answers 202 when the model is serving requests: it has accepted the
    unload, is stopping those requests, and unloads once they end. Waiting for
    that lets the caller's next read show the model unloaded.
    """
    api_base = _api_base(cfg)
    if not api_base:
        return {"ok": False, "message": NO_ENDPOINT}
    try:
        resp = await post_model_route(cfg, api_base, model_key, "unload", timeout=_TIMEOUT)
        if resp.status_code == 202:
            done = await _wait_until_unloaded(cfg, model_key)
            return {"ok": True, "message": f"{'Unloaded' if done else 'Unloading'} {model_key}"}
        if resp.status_code == 200:
            return {"ok": True, "message": f"Unloaded {model_key}"}
        return {"ok": False, "message": f"HTTP {resp.status_code}: {resp.text[:200]}"}
    except Exception as e:
        return {"ok": False, "message": str(e)}


async def warm_cache(
    cfg: dict,
    model_id: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    chat_template_kwargs: dict[str, Any] | None = None,
    thinking_budget: int | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Pre-warm a loaded model under the same replacement admission as a Turn call."""
    from llm.providers.omlx_supervisor import request_slot

    async with request_slot(cfg.get("server_id")):
        api_base = _api_base(cfg)
        if not api_base:
            return {"ok": False, "message": "Server has no reachable endpoint"}
        if not model_id:
            return {"ok": False, "message": "warm_cache requires explicit model_id"}

        loaded = await list_loaded(cfg)
        loaded_ids = {m.get("identifier", "") for m in loaded}
        if model_id not in loaded_ids:
            return {
                "ok": False,
                "message": f"model not loaded: {model_id}",
                "loaded_models": sorted(loaded_ids),
            }

        body: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "max_tokens": 1,
            "stream": False,
        }
        if tools:
            body["tools"] = tools
        if chat_template_kwargs:
            body["chat_template_kwargs"] = chat_template_kwargs
        if thinking_budget is not None:
            body["thinking_budget"] = thinking_budget
        # The chat template injects the effort level into the prompt, so warming
        # without it would build a different prefix than the turn sends.
        if reasoning_effort is not None:
            body["reasoning_effort"] = reasoning_effort

        try:
            headers = await public_headers(cfg, url=f"{api_base}/chat/completions")
            async with httpx.AsyncClient(timeout=_WARM_TIMEOUT) as client:
                resp = await client.post(
                    f"{api_base}/chat/completions", headers=headers, json=body,
                )
                if resp.status_code == 200:
                    usage = (resp.json() or {}).get("usage", {}) or {}
                    return {
                        "ok": True,
                        "model": model_id,
                        "ttft_seconds": usage.get("time_to_first_token"),
                        "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                        "prompt_tokens": usage.get("prompt_tokens"),
                    }
                return {"ok": False, "message": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        except Exception as e:
            log.warning("warm_cache failed: %s", e)
            return {"ok": False, "message": str(e)}


async def start_server(cfg: dict) -> dict[str, Any]:
    """Spawn an ``omlx serve`` subprocess for this network-servers row."""
    from llm.providers.omlx_supervisor import start_server as _start
    return await _start(cfg)


async def stop_server(cfg: dict) -> dict[str, Any]:
    """Stop the oMLX subprocess spawned for this row."""
    from llm.providers.omlx_supervisor import stop_server as _stop
    return await _stop(cfg)


async def _check_single(server: dict) -> dict[str, Any]:
    """Run a per-server health check for the network-server test route."""
    return await check_server({"server_id": server.get("id")})


async def shutdown(_cfg: dict) -> dict[str, Any]:
    """Return the HTTP shutdown unsupported envelope."""
    return {"ok": False, "message": "Shutdown not supported via oMLX HTTP API; signal the process directly"}
