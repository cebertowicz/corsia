"""Durable site records for saved-login fill grants, and the agent fence while a site is cleared.

A record is one site in ``<profile>.grant-sites.json``, with the origins on its domain seen while it was
recorded; never a cookie, value or login. The storage keys of its frames go in a file beside it
(``browser_grant_frames``), written only from here. Each recorded (profile, domain) is in one ``SiteState``:

| State   | Entered by | Left by | On failure |
|---------|------------|---------|------------|
| ARMED   | ``arm``: an approval goes active | ``end`` makes it PENDING | the ``arm`` write raises, so the approval is not granted |
| PENDING | ``end``: an approval ends; or a record with no state in memory (a restart) | ``complete`` after a confirmed clear: the record is removed, or goes back to ARMED while another grant on the site is active | the record stays; the next launch of the profile clears it before serving |

Owners: this module owns the states, the record file and the fence. ``browser_grant_effects`` calls
``arm`` and ``end`` from the grant code. ``browser_grant_cleanup`` runs each clear and calls ``complete``
and ``release``. ``browser_grant_copy`` filters copies and kept sign-ins against PENDING.

The fence: every ``end`` raises it for (profile, domain), also when its record write fails. The clear that
``end`` scheduled lowers it with ``release`` once the site is cleared or its browsers are confirmed closed.
While it is up, agent commands on every browser holding the profile are refused. A clear whose browser
can't be confirmed closed doesn't release it; once no browser holds the profile, ``lift`` lowers it for a
domain still PENDING, since the next launch clears that site before it serves (``browser_grant_cleanup``).

Locks: ``_records_lock`` serializes the record file and the state dicts, is held across that small file's
I/O, and is never taken on the event loop except by ``arm`` and ``end`` where the grant code calls them.
``_fence_lock`` guards only the in-memory fence, so the event loop may take it.
"""
from __future__ import annotations

import asyncio
import enum
import json
import logging
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import urlsplit

from host_access import browser_grant_frames as frame_file
from host_access.browser_domain import url_domain

log = logging.getLogger(__name__)
Key = tuple[str, str]


class SiteState(enum.Enum):
    ARMED = "armed"
    PENDING = "pending"


_records_lock = threading.RLock()
_fence_lock = threading.Lock()
# Process memory only: after a restart every recorded site has no state, which reads as PENDING.
_states: dict[Key, SiteState] = {}
_grants: dict[Key, int] = {}  # active grants on the site in this process
_generation: dict[Key, int] = {}  # changes with each end, and with an origin recorded while PENDING
_fences: dict[Key, int] = {}  # ends whose clear has not released the fence
# Sites recorded in this process whose watch has run since and knows of nothing it missed. After a restart none is:
# the browser may have run on.
_watched: set[Key] = set()
# Sites signed in to inside another site's page while they were not recorded, so which tab that was is not known. Each
# stays, and doesn't count as watched, until a clear of it completes and its record goes.
_signed_in_unrecorded: set[Key] = set()
_listeners: dict[str, list[Callable[[frozenset[str]], None]]] = {}  # by profile; told its recorded domains


def site_origin(site: str) -> str:
    """An http address reduced to its scheme, host and port; ValueError for any other."""
    parts = urlsplit(site)
    if parts.scheme not in ("http", "https") or not parts.hostname or not url_domain(site):
        raise ValueError("invalid site")
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port is not None else "")


def _key(profile: str, site: str) -> tuple[str, Key]:
    site = site_origin(site)
    domain = url_domain(site)
    assert domain is not None
    return site, (profile, domain)


def _path(profile: str) -> Path:
    return Path(f"{profile}.grant-sites.json")


def _data(profile: str) -> tuple[list[str], list[str]]:
    try:
        data = json.loads(_path(profile).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], []
    if not isinstance(data, dict) or not set(data) <= {"sites", "origins"}:
        raise ValueError("invalid browser site journal")
    sites, origins = data.get("sites"), data.get("origins", [])
    if not isinstance(sites, list) or not isinstance(origins, list):
        raise ValueError("invalid browser site journal")
    if any(not isinstance(item, str) or site_origin(item) != item for item in [*sites, *origins]):
        raise ValueError("invalid browser site journal")
    if any(url_domain(origin) not in {url_domain(site) for site in sites} for origin in origins):
        raise ValueError("invalid browser site journal")
    return sites, origins


def _read(profile: str) -> list[str]:
    return _data(profile)[0]


def _write(profile: str, sites: list[str], origins: list[str] | None = None) -> None:
    path = _path(profile)
    if not sites:
        path.unlink(missing_ok=True)
        return
    from host_access.browser_identity import ensure_private_dir
    from host_access.browser_session_launch import _write_private_json

    ensure_private_dir(path.parent)
    if origins is None:
        _, origins = _data(profile)
    domains = {url_domain(site) for site in sites}
    kept = sorted({origin for origin in origins if url_domain(origin) in domains})
    data = {"sites": sorted(set(sites))}
    if kept:
        data["origins"] = kept
    _write_private_json(path, data)


def _state(key: Key) -> SiteState:
    return _states.get(key, SiteState.PENDING)


def observe(profile: str, url: object) -> None:
    """Record a new matching origin. A failure doesn't interrupt the navigation; the site then counts as partly watched."""
    from host_access.browser_site_clear import _origin
    if not isinstance(url, str):
        return
    domain = url_domain(url)
    if not domain or not (origin := _origin(url, domain)):
        return
    try:
        with _records_lock:
            sites, origins = _data(profile)
            if not any(url_domain(site) == domain for site in sites) or origin in origins:
                return
            _write(profile, sites, [*origins, origin])
            if _state((profile, domain)) is SiteState.PENDING:
                _generation[(profile, domain)] = _generation.get((profile, domain), 0) + 1
    except Exception as exc:
        frame_missed(profile, domain)
        log.warning("could not record origin for %s (%s)", domain, type(exc).__name__)


async def observe_session(profile: str | None, url: object) -> None:
    """Record an observed origin for the session's saved profile, held by the caller (no lookup per navigation)."""
    if profile is None:
        return
    try:
        await asyncio.to_thread(observe, profile, url)
    except Exception as exc:
        domain = url_domain(url)
        if domain:
            log.warning("could not record origin for %s (%s)", domain, type(exc).__name__)


def origins(profile: str, domain: str) -> list[str]:
    with _records_lock:
        return [origin for origin in _data(profile)[1] if url_domain(origin) == domain]


def _frame_keys(profile: str) -> frame_file.Keys:
    """The profile's frame keys. A file that can't be read stops nothing: its sites no longer count as fully watched."""
    try:
        return frame_file.load(profile)
    except (OSError, ValueError) as exc:
        log.warning("browser frame record could not be read (%s)", type(exc).__name__)
        _watched.difference_update({key for key in _watched if key[0] == profile})
        return {}


def _drop_frame_keys(profile: str, domain: str) -> None:
    keys = _frame_keys(profile)
    keys.pop(domain, None)
    frame_file.save(profile, keys)


def observe_frames(profile: str, seen: Iterable[str]) -> None:
    """Record the storage keys of frames on recorded sites, in one write; any other site's are dropped."""
    named = {key: domain for key in seen if (domain := frame_file.key_domain(key))}
    try:
        with _records_lock:
            recorded, keys = _domains(_read(profile)), _frame_keys(profile)
            known = {key for rows in keys.values() for key in rows}
            new = [key for key, domain in named.items() if domain in recorded and key not in known]
            if not new:
                return
            for key in new:
                keys.setdefault(named[key], []).append(key)
            frame_file.save(profile, keys)
            for domain in {named[key] for key in new}:
                if _state((profile, domain)) is SiteState.PENDING:
                    _generation[(profile, domain)] = _generation.get((profile, domain), 0) + 1
    except Exception as exc:
        for domain in set(named.values()):
            frame_missed(profile, domain)
            log.warning("could not record a frame for %s (%s)", domain, type(exc).__name__)


def frame_missed(profile: str, domain: str) -> None:
    """Note that a frame of a recorded site may have gone unseen, so its clear says so."""
    with _records_lock:
        _watched.discard((profile, domain))


def frame_signing_in(profile: str, domain: str) -> None:
    """Before a login is filled in a frame of the site: remember it when the site isn't recorded, or that can't be read."""
    with _records_lock:
        try:
            recorded = domain in _domains(_read(profile))
        except (OSError, ValueError):
            recorded = False
        if not recorded:
            _signed_in_unrecorded.add((profile, domain))
            _watched.discard((profile, domain))


def frames(profile: str, domain: str) -> tuple[tuple[str, ...], bool]:
    """The storage keys recorded for the site's frames, and whether the watch ran throughout and knows of nothing it missed."""
    with _records_lock:
        keys = tuple(_frame_keys(profile).get(domain, ()))
        return keys, (profile, domain) in _watched


def _domains(sites: Iterable[str]) -> frozenset[str]:
    return frozenset(domain for site in sites if (domain := url_domain(site)))


def listen(profile: str, listener: Callable[[frozenset[str]], None]) -> None:
    """Tell ``listener`` the profile's recorded domains, now and after each ``arm`` and each site cleared.

    ``end`` tells it nothing, also for a site it is the first to record: the clear it leads to reads what is open.
    It is called under the records lock, on whichever thread made the change, so it must only pass the domains on.
    """
    with _records_lock:
        domains = _domains(_read(profile))
        _listeners.setdefault(profile, []).append(listener)
        listener(domains)


def unlisten(profile: str, listener: Callable[[frozenset[str]], None]) -> None:
    with _records_lock:
        listeners = [item for item in _listeners.pop(profile, []) if item != listener]
        if listeners:
            _listeners[profile] = listeners


def _tell(profile: str, sites: Iterable[str]) -> None:
    for listener in _listeners.get(profile, ()):
        listener(_domains(sites))


def arm(profile: str, site: str) -> None:
    """Write the record before a grant becomes active: ARMED, or still PENDING if a clear is owed."""
    site, key = _key(profile, site)
    with _records_lock:
        sites = _read(profile)
        _write(profile, [*sites, site])
        if key[1] not in _domains(sites):
            try:
                _drop_frame_keys(profile, key[1])  # any an earlier record left
                if key not in _signed_in_unrecorded:
                    _watched.add(key)
            except Exception as exc:  # The site doesn't count as fully watched; the approval goes on.
                log.warning("could not start the frame record for %s (%s)", key[1], type(exc).__name__)
        _tell(profile, [*sites, site])
        if not _grants.get(key, 0) and any(url_domain(old) == key[1] for old in sites):
            _states[key] = SiteState.PENDING  # left by an earlier process or an unfinished clear
        _states.setdefault(key, SiteState.ARMED)
        _grants[key] = _grants.get(key, 0) + 1


def end(profile: str, site: str, *, counted: bool = True) -> int:
    """Raise the fence and make the site PENDING before the grant end commits."""
    site, key = _key(profile, site)
    with _records_lock:
        try:
            _write(profile, [*_read(profile), site])
        except Exception:
            _raise_fence(key)  # Without a durable record this process admits no more agent commands there.
            raise
        if counted and _grants.get(key, 0):
            _grants[key] -= 1
        _states[key] = SiteState.PENDING
        _raise_fence(key)
        _generation[key] = _generation.get(key, 0) + 1
        return _generation[key]


def drop_grant(profile: str, site: str) -> None:
    """Remove one active grant after its end commits."""
    _, key = _key(profile, site)
    with _records_lock:
        if _grants.get(key, 0):
            _grants[key] -= 1


def _raise_fence(key: Key) -> None:
    with _fence_lock:
        _fences[key] = _fences.get(key, 0) + 1


def release(profile: str, domain: str) -> None:
    """Lower one end's fence once its clear has finished or its browsers are confirmed closed."""
    with _fence_lock:
        remaining = _fences.get((profile, domain), 0) - 1
        if remaining > 0:
            _fences[(profile, domain)] = remaining
        else:
            _fences.pop((profile, domain), None)


def lift(profile: str, domains: Iterable[str]) -> list[str]:
    """Lower the fence for each of ``domains`` (still PENDING, with no browser holding the profile); the lowered ones."""
    with _fence_lock:
        return [domain for domain in domains if _fences.pop((profile, domain), None) is not None]


def fenced(profile: str | None) -> bool:
    """Whether agent commands on browsers holding this profile are refused; memory only."""
    if profile is None:
        return False
    with _fence_lock:
        return any(key[0] == profile for key in _fences)


def pending(profile: str) -> dict[str, tuple[list[str], int]]:
    """Return PENDING domains with their sites and generation."""
    with _records_lock:
        result: dict[str, tuple[list[str], int]] = {}
        for site in _read(profile):
            domain = url_domain(site)
            assert domain is not None
            if _state((profile, domain)) is SiteState.ARMED:
                continue
            sites, _ = result.setdefault(domain, ([], _generation.get((profile, domain), 0)))
            sites.append(site)
        return result


def snapshot(profile: str) -> tuple[set[str], int]:
    """PENDING domains, and a version that changes with every end or origin recorded on the profile."""
    with _records_lock:
        version = sum(value for key, value in _generation.items() if key[0] == profile)
        return set(pending(profile)), version


def complete(profile: str, domain: str, generation: int) -> bool:
    """After a confirmed clear, remove the record, or re-arm it while a grant is active; False if superseded."""
    key = (profile, domain)
    with _records_lock:
        if _generation.get(key, 0) != generation:
            return False
        if _grants.get(key, 0):  # Its frames' keys stay: one may have saved again under the same key since the deletes.
            _states[key] = SiteState.ARMED
            return True
        _drop_frame_keys(profile, domain)
        sites = [site for site in _read(profile) if url_domain(site) != domain]
        _write(profile, sites)
        _watched.discard(key)
        _signed_in_unrecorded.discard(key)
        _states.pop(key, None)
        _grants.pop(key, None)
        _tell(profile, sites)
        return True
