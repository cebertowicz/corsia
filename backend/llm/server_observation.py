"""The one writer of a network server's observed state, fed by every source.

A server's state is its status, its observed model set (``_LOADED_BY_SERVER``,
which a row needs before it reports ``ready``) and, through discovery's
reconcile, each model's ``available`` flag. :func:`record_reachable`,
:func:`record_unreachable` and, for managed oMLX, :func:`forget_loaded_on_exit`
are the observation transitions; the sources differ only in what they observed.
Disabling or removing a server, and the freshness guard's offline flip, also
clear its observed set without a new generation; a late publish there is
harmless because a row reports ``ready`` only while its server is online.

- the health sweep probes managed oMLX and LAN External servers every 10s;
- discovery (add, edit, Test connection, startup) observes a cloud External
  server, which the sweep never probes;
- a real dispatch to a cloud External server observes it too.

Nothing re-probes a cloud server, so only a definitive observation moves it: a
connection loss or timeout on this machine is not evidence the provider is gone,
and an offline state it caused would never clear by itself.

Transition and failure matrix for a cloud External server (EAS35):

======================================  =========================================
Observation                             Effect
======================================  =========================================
discovery lists models                  online; observed set = discovered ids;
                                        reconcile sets ``available`` per listing
discovery or dispatch: 401/403          offline; observed set cleared; models
                                        unavailable until add, edit, Test
                                        connection or startup discovery lists
                                        models again
discovery or dispatch: connection or    no change; the caller still reports its
timeout failure, or a stream stall      own error (the turn, Test connection)
any other failure (404, 429, 5xx, ...)  no change
dispatch succeeds                       no change (an offline cloud server has no
                                        live endpoint, so it is never dispatched)
server disabled or removed              no source revives it
recording a dispatch outcome fails      logged and emitted as a product event;
                                        the turn's result is unchanged and the
                                        state stays as it was
======================================  =========================================
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Iterator
from urllib.parse import urlsplit

from infra.db_async import run_in_db

log = logging.getLogger(__name__)

# Strong references: the loop keeps only weak ones to a running task.
_PENDING: set[asyncio.Task] = set()

# oMLX servers whose models must be listed again: going offline marks every
# row unavailable, and only a discovery that lists the models clears the mark.
# Until then each reach rediscovers, so one failed attempt cannot leave a
# reachable server's models unavailable. The value is the last failure, logged
# once per distinct error rather than on every sweep. External servers keep
# their persisted discovery error and rediscover once per offline-to-online.
_UNLISTED: dict[str, str | None] = {}


# Observation generation per server: a process exit, a server found unreachable (even one
# already offline), or a server turned off or removed, starts a new one. A probe, load or
# key-refusal write captures it before awaiting and publishes only if it is unchanged, so a
# result begun before the server died, was disabled or was removed never revives what it held.
_GENERATION: dict[str, int] = {}


# Why a remote oMLX server's last sweep found no address answering: ``needed`` (401/403 with
# no key sent) or ``refused`` (401/403 with the saved key). The managed sweep is its one
# writer and replaces it whole on every pass, so it holds only what the latest pass saw.
# Kept in memory because that pass runs every 10s; disabling or removing a server drops it,
# as they drop the observed model set. Such a seat is offline and its models leave the
# catalog, so this is what the seat's own settings show, not what an agent's catalog shows.
_KEY_REFUSAL: dict[str, str] = {}


# How busy each managed oMLX server was when its last sweep read it: its active and waiting
# request counts and when it read them, or ``unreadable`` when that pass read a seat that was
# still listed but proved nothing — a status carrying one count and not the other, or no
# reading at all. The managed sweep is its one writer, kept in memory for the same reason as
# the refusal above. Agents read it on the model catalog, which is the only catalog surface
# they can reach: a seat's key stays with CORSIA, so no agent can read a server's own status
# itself. A seat that refuses CORSIA's key or answers nothing is not listed at all — going
# offline withdraws its models — so no reading of it reaches the catalog.
_LOAD: dict[str, dict] = {}


def record_load(server_id: str, payload: dict | None, *, generation: int | None = None) -> None:
    """Replace a managed server's queue reading with what its latest sweep pass saw.

    A reading without both counts is ``unreadable``, so the catalog never reports a count
    nobody read. ``generation`` is the one the pass captured before probing: a pass begun
    before the server was turned off or removed writes nothing, the way ``record_reachable``
    drops a result from an earlier server instance.
    """
    from infra.time import utc_now, utc_storage_iso_to_api
    from llm.providers.omlx_public_probe import status_queue_counts

    if generation is not None and observation_generation(server_id) != generation:
        return
    counts = status_queue_counts(payload or {})
    read_at = utc_storage_iso_to_api(utc_now())
    _LOAD[server_id] = (
        {"active_requests": counts[0], "waiting_requests": counts[1], "read_at": read_at}
        if counts is not None else {"state": "unreadable", "read_at": read_at}
    )


def server_load(server_id: str) -> dict | None:
    """One managed server's last queue reading, or None when no sweep has read it."""
    return _LOAD.get(server_id)


def forget_load(server_id: str) -> None:
    """Drop a server that was turned off or removed; no reading of it is reported again."""
    _LOAD.pop(server_id, None)


def key_refusal(server_id: str) -> str | None:
    """``needed`` or ``refused`` when the server's last sweep was refused for its key, else None."""
    return _KEY_REFUSAL.get(server_id)


def set_key_refusal(server_id: str, cause: str | None, *, generation: int | None = None) -> None:
    """Replace the server's cause with what this sweep saw; tell subscribers when it changed.

    ``generation`` is the one the pass captured before probing, so a pass begun before the
    server was turned off or removed writes nothing instead of undoing what that dropped.
    """
    if generation is not None and observation_generation(server_id) != generation:
        return
    before = _KEY_REFUSAL.get(server_id)
    if cause is None:
        _KEY_REFUSAL.pop(server_id, None)
    else:
        _KEY_REFUSAL[server_id] = cause
    if cause != before:
        from llm import network_discovery as nd

        nd._notify_models_changed_safe()


def forget_key_refusal(server_id: str) -> None:
    """Drop the cause of a server that was turned off or removed; no sweep reads it again."""
    _KEY_REFUSAL.pop(server_id, None)


def observation_generation(server_id: str) -> int:
    """The current generation, captured before an asynchronous probe or load."""
    return _GENERATION.get(server_id, 0)


def advance_observation_generation(server_id: str) -> None:
    """Invalidate asynchronous observations from an earlier server instance."""
    _GENERATION[server_id] = observation_generation(server_id) + 1


def forget_loaded_on_exit(server_id: str) -> set[str]:
    """Clear the observed set on process exit and return it for reload."""
    from llm import network_discovery as nd

    advance_observation_generation(server_id)
    loaded = nd._LOADED_BY_SERVER.get(server_id, set())
    nd._LOADED_BY_SERVER[server_id] = set()
    nd._notify_models_changed_safe()
    return set(loaded)


async def record_reachable(
    server: dict, *, loaded: set[str] | None, rediscover: bool = True,
    generation: int | None = None, **status: Any,
) -> None:
    """A source reached ``server``. ``loaded`` replaces its observed model set.

    ``generation``, when given, is the one captured before probing; a newer one
    means the server exited or went offline meanwhile, so the result is dropped.
    """
    from llm import network_discovery as nd

    sid = server["id"]
    if generation is not None and observation_generation(sid) != generation:
        return
    if generation is not None:
        status["generation"] = generation
    await run_in_db(nd.update_server_status, sid, status="online", **status)
    if generation is not None and observation_generation(sid) != generation:
        return
    if loaded is not None:
        changed = nd._LOADED_BY_SERVER.get(sid, set()) != loaded
        nd._LOADED_BY_SERVER[sid] = set(loaded)
        if changed:
            nd._notify_models_changed_safe()
        from llm.local_setup import settle_load_failure

        await settle_load_failure(server, loaded)
    if rediscover and (server.get("status") == "offline" or sid in _UNLISTED):
        _schedule(nd._discover_and_notify(sid))


async def record_unreachable(server: dict, *, generation: int | None = None) -> None:
    """A source could not reach ``server``, or was refused by it."""
    from llm import network_discovery as nd

    provider = server.get("provider") or ("external" if server.get("kind") == "external" else "omlx")
    args = (server, provider) if generation is None else (server, provider, generation)
    committed = await run_in_db(nd._record_server_offline, *args)
    if committed is False or (generation is not None and observation_generation(server["id"]) != generation):
        return
    advance_observation_generation(server["id"])
    nd._LOADED_BY_SERVER.pop(server["id"], None)
    if server.get("kind") != "external":
        _UNLISTED.setdefault(server["id"], None)
    if server.get("status") != "offline":
        nd._notify_models_changed_safe()


def record_discovery(server_id: str, result: dict) -> bool:
    """Clear an oMLX server's relist mark when discovery listed it, else keep it.

    True when the outcome is new: it listed, or it failed with a different
    error. A retry that fails the same way changes nothing anyone sees.
    """
    if result.get("ok"):
        _UNLISTED.pop(server_id, None)
        return True
    error = result.get("error")
    changed = server_id not in _UNLISTED or _UNLISTED[server_id] != error
    if changed:
        log.warning("discovery of %s listed no models: %s", server_id, error)
    _UNLISTED[server_id] = error
    return changed


async def observe_discovery(
    server: dict, model_ids: list[str] | None, error: BaseException | None = None,
) -> None:
    """Feed one discovery outcome for a server the sweep does not observe."""
    from llm.network_endpoints import is_cloud_external

    if not await run_in_db(is_cloud_external, server):
        return
    if model_ids is not None:
        await record_reachable(server, loaded=set(model_ids), rediscover=False)
    elif error is not None and endpoint_failure_of(error):
        await record_unreachable(server)


def startup_discovery_targets() -> list[dict]:
    """Servers to discover at startup: every online one, and every offline cloud one.

    No sweep ever probes a cloud server, so startup discovery is its
    observation whatever the last one was: a key fixed outside CORSIA, or a row
    an earlier build took offline, recovers here.
    """
    from llm.network_discovery import get_servers
    from llm.network_endpoints import is_cloud_external

    return [
        server for server in get_servers()
        if server.get("status") == "online"
        or (server.get("status") == "offline" and is_cloud_external(server))
    ]


def endpoint_failure_of(error: BaseException) -> str | None:
    """``auth`` when ``error`` proves the endpoint refuses this key, else None.

    Read from the exception's HTTP status only, never its message (see
    :func:`http_status_of`). 401/403 is ``auth``; any other (404, 429, 5xx) is
    not an endpoint failure, nor is a connection loss, a timeout or a stream
    stall.
    """
    return "auth" if http_status_of(error) in (401, 403) else None


def http_status_of(error: BaseException) -> int | None:
    """The first HTTP status on ``error``'s :func:`exception_chain`, else None.

    Never imports a client library: this runs on the event loop (a provider-error
    path), and a cold import there froze it for seconds the first time a fresh
    process hit a provider error.
    """
    for current in exception_chain(error):
        status = _http_status(current)
        if status is not None:
            return status
    return None


def exception_chain(error: BaseException) -> Iterator[BaseException]:
    """``error`` and what it wraps, in traceback order.

    A provider SDK wraps the HTTP or transport error, so the chain is walked
    the way a traceback shows it: ``__cause__``, then ``__context__`` unless
    ``raise ... from None`` suppressed it.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )


def _loaded_class(library: str, name: str) -> Any:
    """``library``'s class ``name``, or ``()``, which nothing is an instance of.

    An exception can be of that class only once it exists, so a library that is
    not loaded, or that another thread is still importing, has none to match.
    """
    return getattr(sys.modules.get(library), name, ())


def _http_status(error: Any) -> int | None:
    # litellm's catch-all APIConnectionError carries a synthetic 500.
    if isinstance(error, _loaded_class("litellm", "APIConnectionError")):
        return None
    if isinstance(error, (_loaded_class("openai", "APIStatusError"), _loaded_class("anthropic", "APIStatusError"))):
        return error.status_code
    if isinstance(error, _loaded_class("httpx", "HTTPStatusError")):
        return error.response.status_code
    return None


def observe_dispatch(api_base: str | None, outcome: Any) -> None:
    """Schedule recording one dispatch's outcome; never touches the response path."""
    if api_base:
        _schedule(_record_dispatch(api_base, outcome))


def cloud_server_for_base(api_base: str) -> dict | None:
    """The enabled cloud External server a dispatch went to, read from its base URL.

    The dispatch path carries the provider-wire model (``openai/<id>``), not the
    catalog id. The base is the identity instead: an External server is keyed by
    its URL's host, port and path, so one base names one server.
    """
    from llm.network_discovery import get_servers
    from llm.network_endpoints import anthropic_root, configured_api_base, is_cloud_external

    target = api_base.rstrip("/")
    for server in get_servers():
        if server.get("kind") != "external" or server.get("status") == "disabled":
            continue
        base = configured_api_base(server["id"])
        if base and target in (base, anthropic_root(base)) and is_cloud_external(server):
            return server
    return None


def _schedule(coro) -> None:
    task = asyncio.create_task(coro)
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)


async def _record_dispatch(api_base: str, outcome: Any) -> None:
    try:
        await _apply_dispatch(api_base, outcome)
    except Exception as exc:
        # The turn already has its result; the server keeps its prior state,
        # the same outcome a missed sweep tick had.
        log.exception("recording a cloud dispatch outcome failed for %s", api_base)
        from infra.product_events import emit_product_event

        emit_product_event(
            "external_endpoint", "observation_failed",
            properties={"source": "dispatch", "error": type(exc).__name__},
        )


async def _apply_dispatch(api_base: str, outcome: Any) -> None:
    from llm.network_endpoints import classify_host

    host = urlsplit(api_base).hostname
    if not host or classify_host(host) != "public":
        return  # managed oMLX and LAN External: the sweep observes those
    server = await run_in_db(cloud_server_for_base, api_base)
    if server is None:
        return
    if isinstance(outcome, BaseException):
        failure = endpoint_failure_of(outcome)
    else:
        failure = getattr(outcome, "endpoint_failure", None)
    if failure:
        await record_unreachable(server)
