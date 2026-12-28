"""Notice that CORSIA's own oMLX server can no longer see its disk cache, and restart it once.

A running oMLX can lose access to its cache folder. It keeps answering, but re-reads every prompt
from the start, and only a new process gets the folder back. oMLX does not report this:
``ssd_cache_unavailable`` is set at launch and never again.

Two steps, so the costly read is rare:

1. Suspicion, from the totals the health sweep already reads: over the last ``WINDOW_REQUESTS``
   answered requests, less than half of the prompt tokens came from the cache.
2. Proof, from oMLX itself: the cache files it lists in memory for one model against the ones it
   finds when it walks the folder. A server that lists files and finds none has lost the folder.
   A cache that is merely cold, cleared or small agrees with itself, and one still being written
   to a slow drive, which oMLX lists before the files exist, has some.

The walk happens inside oMLX's settings read and holds up its other answers while it runs, which is
why step 1 comes first and nothing polls it.

A server that something else is using is left running, and its ``Life`` remembers the loss until a new
process starts. Once the sweeps have read it idle for ``IDLE_GAP_SECONDS`` they ask for the restart again,
so a server that goes quiet needs no further requests. Those are the two spaced readings that any restart
needs, taken by the sweep, so CORSIA's own calls are not held between them.

One restart per loss needs no counter: a new process builds its list from the folder, so one that
still can't see the folder lists nothing and is never found to have lost it again. For the same
reason a server that could not see the folder when it started is not detected here.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time

log = logging.getLogger("llm.providers.omlx.cache_loss")

# How many answered requests make one reading. A few first-time prompts in a row reuse nothing on a
# healthy server. A wrong suspicion costs one settings read, never a restart; this limits no work.
WINDOW_REQUESTS = 20

_TOTALS = ("total_requests", "total_prompt_tokens", "total_cached_tokens")
_window_start: dict[str, tuple[int, ...]] = {}
_idle_since: dict[str, tuple[int, float]] = {}  # requests answered by then, and when it was first read idle since


def reuse_looks_lost(server_id: str, payload: dict) -> bool:
    """Whether the window that ends with this status reading reused less than half its prompt tokens."""
    totals = tuple(value for name in _TOTALS if isinstance(value := payload.get(name), int))
    if len(totals) != len(_TOTALS):
        return False
    start = _window_start.setdefault(server_id, totals)
    requests, prompt, cached = (now - then for now, then in zip(totals, start))
    if requests < 0:  # a new process counts from zero
        _window_start[server_id] = totals
        return False
    if requests < WINDOW_REQUESTS:
        return False
    _window_start[server_id] = totals
    return prompt > 0 and cached * 2 < prompt


def stayed_idle(server_id: str, payload: dict) -> bool:
    """Whether every reading for ``IDLE_GAP_SECONDS`` found the server idle, with nothing answered in between."""
    from infra.carry_in_capacity import IDLE_GAP_SECONDS
    from llm.providers.omlx_public_probe import status_queue_counts

    answered, now = payload.get("total_requests"), time.monotonic()
    before, since = _idle_since.pop(server_id, (None, now))
    if status_queue_counts(payload) != (0, 0) or payload.get("models_loading") or answered is None:
        return False
    _idle_since[server_id] = answered, since if answered == before else now
    return now - _idle_since[server_id][1] >= IDLE_GAP_SECONDS


async def cache_out_of_reach(server_id: str) -> bool:
    """Whether oMLX lists cache files that it no longer finds in its folder; False when it can't be told."""
    from llm.providers.omlx_cache import get_cache_stats
    from llm.providers.omlx_settings import get_settings

    cfg = {"server_id": server_id}
    stats = await get_cache_stats(cfg)
    if not stats.get("ok"):
        log.warning("oMLX %s reuses little of its cache and its cache list could not be read: %s",
                    server_id, stats.get("message"))
        return False
    cache = stats.get("runtime_cache") or {}
    # One model's files, not oMLX's total: the total adds the Splash engine's own folder, which the
    # walk leaves out. The largest model stands for the rest, so no file is counted twice.
    listed = max((row.get("total_size_bytes") or 0 for row in cache.get("models") or []
                  if row.get("cache_tier") != "splash"), default=0)
    folder = cache.get("ssd_cache_dir")
    if not listed or not folder:
        return False
    try:
        # oMLX reports (free space + files found) / 2. Free space read on both sides of its walk
        # gives the least and the most it can have found, whatever was written or deleted meanwhile.
        free_before = (await asyncio.to_thread(shutil.disk_usage, folder)).free
        settings = await get_settings(cfg)
        free_after = (await asyncio.to_thread(shutil.disk_usage, folder)).free
    except OSError as exc:  # the drive itself is gone, which a restart can't bring back
        log.warning("oMLX %s reuses little of its cache and its folder can't be read: %s", server_id, exc)
        return False
    half = ((settings.get("settings") or {}).get("cache") or {}).get("ssd_cache_auto_size_bytes")
    if not isinstance(half, int):
        log.warning("oMLX %s reuses little of its cache and its cache size could not be read: %s",
                    server_id, settings.get("message") or "no size in its settings")
        return False
    least = max(0, half * 2 - max(free_before, free_after))
    most = max(0, half * 2 - min(free_before, free_after))
    lost = least == 0 and most * 2 < listed
    log.log(logging.WARNING if lost else logging.INFO,
            "oMLX %s reuses little of its cache: it lists %d bytes and finds %d to %d", server_id, listed, least, most)
    return lost


async def check_after_sweep(server_id: str, payload: dict | None) -> None:
    """Restart CORSIA's own server when this sweep's reading shows that it lost its cache.

    ``payload`` is None when the server didn't answer.
    """
    from llm.providers.omlx_supervisor import is_restarting, schedule_cache_restart

    if payload is None or is_restarting(server_id):
        _idle_since.pop(server_id, None)
        return
    idle = stayed_idle(server_id, payload)
    if reuse_looks_lost(server_id, payload):
        if await cache_out_of_reach(server_id):
            schedule_cache_restart(server_id)
    elif idle:
        schedule_cache_restart(server_id, again=True)
