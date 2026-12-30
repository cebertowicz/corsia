"""Notice that CORSIA's own oMLX server can no longer see its disk cache, and restart it once.

A running oMLX can lose access to its cache folder. It keeps answering, but re-reads every prompt
from the start, and only a new process gets the folder back. oMLX does not report this:
``ssd_cache_unavailable`` is set at launch and never again.

Two steps, so the costly read is rare:

1. Suspicion, from the totals the health sweep already reads: over the last ``WINDOW_REQUESTS``
   answered requests, less than half of the prompt tokens came from the cache. The first reading
   with an answer after ``IDLE_SECONDS`` without use, or after CORSIA itself started, is judged
   alone: a folder lost while nobody was calling would otherwise cost another 20 slow requests.
   Totals are only subtracted when one process gave both and the later was asked for after the
   earlier arrived. Several sweeps can run at once, so ``Asked`` carries what decides that.
2. Proof, from oMLX itself: the cache files it lists in memory for one model against the ones it
   finds when it walks the folder. A server that lists files and finds none has lost the folder.
   A cache that is merely cold, cleared or small agrees with itself, and one still being written
   to a slow drive, which oMLX lists before the files exist, has some.

The walk happens inside oMLX's settings read and holds up its other answers while it runs, which is
why step 1 comes first and nothing polls it.

A server that something else is using is left running, and its ``Life`` remembers the loss until a new
process starts. A sweep that reads that server idle asks for the restart again, so one that goes quiet
needs no further requests. The restart itself proves that stopping is safe, the same way every time.

One restart per loss needs no counter: a new process builds its list from the folder, so one that
still can't see the folder lists nothing and is never found to have lost it again. For the same
reason a server that could not see the folder when it started is not detected here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, datetime

log = logging.getLogger("llm.providers.omlx.cache_loss")

# How many answered requests make one reading. A few first-time prompts in a row reuse nothing on a
# healthy server. A wrong suspicion costs one settings read, never a restart; this limits no work.
WINDOW_REQUESTS = 20
# How long without use makes the next answer worth judging alone. A new chat's first prompt can look
# like a loss, so this is also the least time between two settings reads that such prompts can cause.
# Its basis is what that read costs others: it held up oMLX's other answers for 0.44 s at 40,000 cache
# files, and an estimated 2 s at most for a full 1 TB cache (measured in #5725), so ten minutes keeps
# it to about 0.3% of the time. It limits no work.
IDLE_SECONDS = 600

_TOTALS = ("total_requests", "total_prompt_tokens", "total_cached_tokens")


@dataclass(frozen=True)
class Asked:
    """What a sweep notes before it asks the server anything."""

    at: float
    process: str  # as the spawn record names it, which is rewritten before a new process can answer


async def about_to_ask(server_id: str) -> Asked:
    process = await asyncio.to_thread(_spawned, server_id)
    return Asked(time.monotonic(), process)


@dataclass
class _Window:
    process: str
    start: tuple[int, ...]
    seen: tuple[int, ...]  # the totals at the last reading
    read_at: float  # when that reading arrived
    used_at: float  # when a reading last showed the server in use
    needed: int = WINDOW_REQUESTS  # answered requests that make the next judgment; 1 judges a reading alone


_windows: dict[str, _Window] = {}


def reuse_looks_lost(server_id: str, payload: dict, asked: Asked) -> bool:
    """Whether the window that ends with this status reading reused too little of its prompt tokens."""
    from llm.providers.omlx_public_probe import status_in_use

    totals = tuple(value for name in _TOTALS if isinstance(value := payload.get(name), int))
    if len(totals) != len(_TOTALS):
        return False
    now = time.monotonic()
    window = _windows.get(server_id)
    if window is None:  # CORSIA just started, and can't tell how long the server has been idle
        _windows[server_id] = _Window(asked.process, totals, totals, now, now, needed=1)
        return False
    if asked.at < window.read_at:  # overlapped the last reading, so it may be the older of the two
        return False
    if asked.process != window.process or any(new < old for new, old in zip(totals, window.seen)):
        _windows[server_id] = _Window(asked.process, totals, totals, now, now)  # oMLX counts from zero again
        return False
    window.read_at = now
    if totals[0] != window.seen[0] or status_in_use(payload):
        if now - window.used_at >= IDLE_SECONDS:
            window.start, window.needed = window.seen, 1
        window.used_at = now
    window.seen = totals
    requests, prompt, cached = (new - old for new, old in zip(totals, window.start))
    if requests < window.needed:
        return False
    # A reading judged alone can hold several answers. The first may have read its whole prompt again and
    # the rest reused it from memory, so what was read is held against one average prompt, not them all.
    prompts = requests if window.needed == 1 else 1
    window.start, window.needed = totals, WINDOW_REQUESTS
    return (prompt - cached) * 2 * prompts > prompt


# A restart erases which process was running, so a loss is logged with it, as the spawn record gives it.
# The line draws no conclusion from it. A record that can't be read says why in its place; it never
# holds up the restart.


def _spawned(server_id: str) -> str:
    """The process CORSIA last started for this server, from its spawn record."""
    from infra.config import RUNTIME_DIR
    from llm.providers.omlx_process import pid_path

    try:
        record = json.loads(pid_path(RUNTIME_DIR, server_id).read_text())
        started = datetime.fromtimestamp(record["create_time"], UTC)
        return f"{record['pid']} started {started.isoformat(timespec='seconds')}"
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        return f"unknown ({exc!r})"


async def cache_out_of_reach(server_id: str) -> bool:
    """Whether oMLX lists cache files that it no longer finds in its folder; False when it can't be told."""
    from llm.providers.omlx_cache import get_cache_stats
    from llm.providers.omlx_settings import get_settings

    cfg = {"server_id": server_id}
    before = await asyncio.to_thread(_spawned, server_id)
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
    evidence = ""
    if lost:
        after = await asyncio.to_thread(_spawned, server_id)
        process = before if after == before else f"{before} before this check, {after} after it"
        evidence = f"; folder {folder}; process on record {process}"
    log.log(logging.WARNING if lost else logging.INFO,
            "oMLX %s reuses little of its cache: it lists %d bytes and finds %d to %d%s",
            server_id, listed, least, most, evidence)
    return lost


async def check_after_sweep(server_id: str, payload: dict | None, asked: Asked) -> None:
    """Restart CORSIA's own server when a sweep shows that it lost its cache, or that it can be asked again."""
    from llm.providers.omlx_public_probe import status_in_use
    from llm.providers.omlx_supervisor import is_restarting, schedule_cache_restart

    if payload is None or is_restarting(server_id):
        return
    if await asyncio.to_thread(_spawned, server_id) != asked.process:
        return  # replaced during the sweep: either process may have given this reading
    if reuse_looks_lost(server_id, payload, asked):
        if await cache_out_of_reach(server_id):
            schedule_cache_restart(server_id)
    elif status_in_use(payload) is False:
        schedule_cache_restart(server_id, again=True)
