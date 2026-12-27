"""oMLX settings read/write helpers."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from host_access.credential_sanitizer import is_credential_name
from llm.local_setup_auth import SKIP_AUTH_SETTING
from llm.model_metadata import extract_context_length
from llm.providers.omlx_public_auth import public_headers
from llm.providers.omlx_endpoints import (
    _TIMEOUT,
    _api_base,
    ADMIN_KEY_NEEDED,
    NO_ENDPOINT,
    OmlxAdminError,
    admin_request,
    path_name,
)


log = logging.getLogger("llm.providers.omlx")

# oMLX names a cache change by this group in runtime_applied, not by the fields sent.
_CACHE_GROUP = "cache"
CACHE_UNLOAD_NOTE = (
    "Cache settings were applied by unloading every loaded model; each reloads on its next request."
)
# A cache change makes oMLX unload every loaded model before it answers (0.8.5
# admin/routes.py, _apply_cache_settings_runtime), so the admin call's existing
# 10 s answer wait can end before oMLX replies. That ends only CORSIA's wait: oMLX
# has already saved the change and finishes the unload on its own (#4031). Such a
# write is reported as sent and possibly applied, never as unreachable.
SENT_NO_ANSWER = (
    "oMLX took the change but did not answer in time; it may have applied. "
    "Read the settings back before sending it again."
)

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_AUTHORITY_END_RE = re.compile(r"[/?#]")
# A field whose last word is one of these holds a key value whenever that value is text:
# admin_key, access_key, api_keys, tokens. Counts such as max_tokens are numbers and stay.
_KEY_WORD_RE = re.compile(
    r"(?:^|[-_.])(?:keys?|tokens?|secrets?|passwords?|passwd|credentials?)$", re.IGNORECASE,
)
_OMIT = object()


def _holds_key(name: object, item: object) -> bool:
    """Whether a settings field carries a key, token or password value."""
    if is_credential_name(name):
        return True
    text_like = not isinstance(item, (bool, int, float)) and item is not None
    return text_like and bool(_KEY_WORD_RE.search(str(name)))


def _sub_key_label(entry: object) -> dict[str, Any]:
    """A sub key's name and creation date; its value never leaves oMLX."""
    if not isinstance(entry, dict):
        return {}
    return {k: entry[k] for k in ("name", "created_at") if k in entry}


def _without_userinfo(key: str | None, value: str) -> object:
    """A URL without its user:password part; _OMIT when the sign-in part can't be told apart."""
    if "@" not in value:
        return value
    text = value.strip()
    scheme = _SCHEME_RE.match(text)
    if scheme:
        prefix, rest = scheme.group(0), text[scheme.end():]
    elif key and "proxy" in key.casefold():
        prefix, rest = "", text
    else:
        return value
    end = _AUTHORITY_END_RE.search(rest)
    authority = rest[:end.start()] if end else rest
    suffix = rest[len(authority):]
    signs = authority.count("@")
    # The value holds an '@' and the prefix can't, so it sits in the host part or past it.
    # Past the host part it may close a password holding an unencoded '/', '?' or '#';
    # more than one in the host part is ambiguous too. Only one '@', in the host part, is safe.
    if signs != 1 or "@" in suffix:
        return _OMIT
    return prefix + authority.split("@", 1)[1] + suffix


def display_safe(value: Any, key: str | None = None) -> Any:
    """oMLX's settings without key, token or password values, for the person's screen and agents.

    oMLX's /global-settings returns its admin key, every sub key and third-party keys in
    plain text. This drops each credential-named field, keeps only a sub key's name and
    date, and removes sign-in details from any URL such as a proxy.
    """
    if isinstance(value, dict):
        safe: dict[str, Any] = {}
        for name, item in value.items():
            if name == "sub_keys" and isinstance(item, list):
                safe[name] = [_sub_key_label(entry) for entry in item]
                continue
            if _holds_key(name, item):
                continue
            shown = display_safe(item, str(name))
            if shown is not _OMIT:
                safe[name] = shown
        return safe
    if isinstance(value, list):
        return [shown for shown in (display_safe(item, key) for item in value) if shown is not _OMIT]
    if isinstance(value, str):
        return _without_userinfo(key, value)
    return value


async def get_settings(cfg: dict) -> dict[str, Any]:
    """Read server-wide admin settings for display, with every key value removed."""
    try:
        resp = await admin_request(cfg, "GET", "/global-settings")
    except OmlxAdminError as e:
        if str(e) in (ADMIN_KEY_NEEDED, NO_ENDPOINT):
            return {"ok": True, "settings": {}, "readonly": True}
        return {"ok": False, "message": str(e)}
    except Exception as e:
        return {"ok": False, "message": str(e)}
    if resp.status_code == 200:
        return {"ok": True, "settings": display_safe(resp.json() or {}), "readonly": True}
    return {"ok": False, "message": f"HTTP {resp.status_code}"}


async def update_settings(_cfg: dict, _body: Any) -> dict[str, Any]:
    """Reject writes to CLI-owned server-wide settings."""
    return {
        "ok": False,
        "message": (
            "Server-wide oMLX settings are configured via oMLX CLI flags "
            "(--memory-guard, --paged-ssd-cache-dir, --hot-cache-max-size). "
            "Use per-model settings for runtime model controls."
        ),
    }


# Not changed through this route by anyone: where oMLX listens (every tls_ setting included),
# and its sign-in switches.
_LISTENER_FIELDS = {"host", "port"}
_SIGN_IN_FIELDS = {SKIP_AUTH_SETTING, "allow_unauthenticated_inference"}
# What an agent may change: how much the server caches, how it takes requests, uses memory and
# samples by default. Any other name takes the signed-in person: the folder the cache is written
# to, and any setting a later oMLX adds.
_AGENT_FIELDS = {
    "cache_enabled", "ssd_cache_max_size", "hot_cache_only", "hot_cache_write_through",
    "hot_cache_max_size", "initial_cache_blocks",
    "max_concurrent_requests", "embedding_batch_size", "chunked_prefill", "prefill_priority",
    "concurrent_priority", "decode_fairness", "burst_decode_mode",
    "memory_prefill_memory_guard", "memory_guard_tier", "memory_guard_custom_ceiling_gb", "idle_timeout_seconds",
    "sampling_max_context_window", "sampling_max_context_window_policy", "sampling_max_tokens",
    "sampling_temperature", "sampling_top_p", "sampling_top_k", "sampling_repetition_penalty",
}


def refused_setting(value: Any) -> str | None:
    """A short reason when a settings body names a field nobody may change here, else None; checks nested fields."""
    if not isinstance(value, dict):
        return None
    for name, item in value.items():
        if _holds_key(name, item):
            return "Settings can't carry keys, tokens or passwords."
        if str(name).casefold() in _LISTENER_FIELDS or str(name).casefold().startswith("tls_"):
            return "Where oMLX listens (host, port and TLS) can't be changed here."
        if str(name).casefold() in _SIGN_IN_FIELDS:
            return "oMLX's sign-in check can't be changed here."
        if (reason := refused_setting(item)) is not None:
            return reason
    return None


def person_only_setting(body: dict) -> tuple[str, str] | None:
    """The first server-wide setting in ``body`` only the person may change, with what to tell an agent, else None."""
    name = next((name for name in body if name not in _AGENT_FIELDS), None)
    if name is None:
        return None
    return name, (
        f"Only the signed-in person can change {name} on this server, and CORSIA has no screen for it. "
        f"An agent can change {', '.join(sorted(_AGENT_FIELDS))}."
    )


def person_only_model_setting(value: Any) -> tuple[str, str] | None:
    """The first model setting only the person may change, with what to tell an agent, else None; checks nested values."""
    if isinstance(value, list):
        return next((refused for item in value if (refused := person_only_model_setting(item))), None)
    if not isinstance(value, dict):
        return None
    for name, item in value.items():
        if str(name).casefold() == "trust_remote_code" and item is not None and item is not False:
            return name, (
                "Only the signed-in person can let a model run its own code. "
                "CORSIA has no button for it. On an oMLX server they run themselves, they can turn it on in "
                "oMLX's own settings; otherwise use a model that doesn't need it."
            )
        if str(name).casefold() == "model_type_override":
            return name, (
                "Only the signed-in person can change what kind of model this is treated as, "
                "and CORSIA has no screen for it."
            )
        if (refused := person_only_model_setting(item)) is not None:
            return refused
    return None


async def save_global_settings(cfg: dict, pairs: dict[str, Any]) -> dict[str, Any]:
    """The sole oMLX global-settings writer, returning only safe status data."""
    try:
        response = await admin_request(cfg, "POST", "/global-settings", json=pairs)
    except OmlxAdminError as e:
        message = str(e) if str(e) == ADMIN_KEY_NEEDED else "oMLX is unreachable"
        return {"ok": False, "status": 503, "message": message}
    except httpx.ReadTimeout:
        # The request reached oMLX; only its answer is missing, so the change may be saved.
        log.warning("oMLX global-settings write sent but unanswered within %.0f s", _TIMEOUT)
        return {"ok": False, "status": 504, "message": SENT_NO_ANSWER}
    except Exception as e:
        log.warning("oMLX global-settings write failed: %s", type(e).__name__)
        return {"ok": False, "status": 503, "message": "oMLX is unreachable"}
    if response.status_code != 200:
        # CORSIA's own status: oMLX's 401 must not read as the caller's sign-in failing.
        return {"ok": False, "status": 502,
                "message": f"oMLX could not save settings (oMLX HTTP {response.status_code})"}
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    applied = payload.get("runtime_applied", []) if isinstance(payload, dict) else []
    applied = applied if isinstance(applied, list) else []
    result: dict[str, Any] = {
        "ok": True,
        "runtime_applied": [key for key in applied if key in pairs or key == _CACHE_GROUP],
    }
    if _CACHE_GROUP in applied:
        result["note"] = CACHE_UNLOAD_NOTE
    return result


async def get_model_config(cfg: dict, model_id: str) -> dict[str, Any]:
    """Read per-model generation config for the model details UI."""
    try:
        resp = await admin_request(cfg, "GET", f"/models/{path_name(model_id)}/generation_config")
    except OmlxAdminError as e:
        if str(e) in (ADMIN_KEY_NEEDED, NO_ENDPOINT):
            return {"ok": True, "config": {}}
        return {"ok": False, "message": str(e)}
    except Exception as e:
        return {"ok": False, "message": str(e)}
    if resp.status_code == 200:
        return {"ok": True, "config": resp.json() or {}}
    return {"ok": False, "message": f"HTTP {resp.status_code}"}


async def get_model_runtime_info(cfg: dict, model_id: str) -> dict[str, Any]:
    """Read public runtime state from ``GET /v1/models/status``."""
    api_base = _api_base(cfg)
    if not api_base:
        return {"ok": False, "message": "Server has no reachable endpoint"}
    try:
        headers = await public_headers(cfg, url=f"{api_base}/models/status")
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(f"{api_base}/models/status", headers=headers)
            if resp.status_code != 200:
                return {"ok": False, "message": f"HTTP {resp.status_code}"}
            for m in (resp.json().get("models") or []):
                if m.get("id") == model_id:
                    return {
                        "ok": True,
                        "loaded": bool(m.get("loaded")),
                        "pinned": m.get("pinned"),
                        "last_access": m.get("last_access"),
                        "engine_type": m.get("engine_type"),
                        "context_length": extract_context_length(m),
                        "thinking_default": m.get("thinking_default"),
                        "preserve_thinking_default": m.get("preserve_thinking_default"),
                    }
            return {"ok": False, "message": f"Model not found: {model_id}"}
    except Exception as e:
        return {"ok": False, "message": str(e)}


async def require_key(server_id: str) -> None:
    """Have CORSIA's managed oMLX ask every request for its key.

    oMLX applies it at once and saves it. Written at every start, so a start that
    couldn't write it still runs and the next one writes it.
    """
    result = await save_global_settings({"server_id": server_id}, {SKIP_AUTH_SETTING: False})
    if not result.get("ok"):
        log.warning("oMLX key check not confirmed for %s; the next start writes it again: %s",
                    server_id, result.get("message"))


_OMLX_FIELD_ALIASES = {
    "pinned": "is_pinned",
    "idle_timeout_seconds": "ttl_seconds",
}
_OMLX_FIELD_ALIASES_REVERSE = {v: k for k, v in _OMLX_FIELD_ALIASES.items()}


async def get_model_settings(cfg: dict, model_id: str) -> dict[str, Any]:
    """Read per-model admin settings, and the model's ``thinking_default``, from the model list endpoint.

    A failure carries CORSIA's ``status``: 404 when oMLX lists no such model, 503 with
    the admin call's own fixed reason (no admin key, no endpoint, unreachable, sign-in
    refused), and 502 for anything else, whose message is upstream detail for the log.
    """
    try:
        resp = await admin_request(cfg, "GET", "/models")
    except OmlxAdminError as e:
        return {"ok": False, "status": 503, "message": str(e)}
    except Exception as e:
        return {"ok": False, "status": 502, "message": str(e)}
    try:
        if resp.status_code != 200:
            return {"ok": False, "status": 502, "message": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        data = resp.json() or {}
        models = data if isinstance(data, list) else data.get("models", [])
        for m in models:
            if m.get("id") == model_id:
                raw = m.get("settings") or {}
                public = {
                    _OMLX_FIELD_ALIASES_REVERSE.get(k, k): v
                    for k, v in raw.items()
                }
                return {"ok": True, "settings": display_safe(public), "thinking_default": m.get("thinking_default")}
        return {"ok": False, "status": 404, "message": f"Model not found: {model_id}"}
    except Exception as e:
        return {"ok": False, "status": 502, "message": str(e)}


async def update_model_settings(
    cfg: dict, model_id: str, settings: dict[str, Any],
) -> dict[str, Any]:
    """Update per-model admin settings.

    A value sent as None (JSON null) resets that field to its own default; an
    omitted field is left as it is. A failure carries oMLX's ``status``;
    ``model_missing`` is oMLX's own answer that it has no such model. Both are
    upstream oMLX's ``PUT /admin/api/models/{model_id}/settings``
    (github.com/jundot/omlx, tag v0.7.1rc1, ``omlx/admin/routes.py`` 2691-2730:
    ``model_fields_set`` at 2730 tells a sent null from an omitted field, and an
    unknown model is the 404 ``Model not found: {model_id}`` at 2723).
    """
    wire = {_OMLX_FIELD_ALIASES.get(k, k): v for k, v in settings.items()}
    try:
        resp = await admin_request(cfg, "PUT", f"/models/{path_name(model_id)}/settings", json=wire)
        if resp.status_code == 200:
            resp_json = resp.json() or {}
            if "settings" in resp_json and isinstance(resp_json["settings"], dict):
                raw = resp_json["settings"]
                resp_json["settings"] = {
                    _OMLX_FIELD_ALIASES_REVERSE.get(k, k): v for k, v in raw.items()
                }
            return {"ok": True, **resp_json}
        return {"ok": False, "status": resp.status_code,
                "model_missing": resp.status_code == 404 and _detail(resp) == f"Model not found: {model_id}",
                "message": f"HTTP {resp.status_code}: {resp.text[:200]}"}
    except Exception as e:
        return {"ok": False, "message": str(e)}


def _detail(resp: Any) -> object:
    """FastAPI's error ``detail`` from an oMLX response, else None."""
    try:
        body = resp.json()
    except ValueError:
        return None
    return body.get("detail") if isinstance(body, dict) else None
