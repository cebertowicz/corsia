"""The file of storage keys seen on a recorded site's frames, beside its site record.

A frame's saved data sits under its own storage key, like "https://frame.example/^0https://page.example", which no
address or cookie names once the frame has closed. ``<profile>.grant-frames.json`` keeps, for each recorded domain,
the keys seen and whether every frame was watched while the site was recorded. It is a file of its own because an
older build refuses a site record with a field it doesn't know, and then can't start the browser.

``browser_grant_records`` owns the site states and calls everything here under its records lock. A key also names the
page around the frame, so no key goes in a log, an event or an error; the recorded domain may. A domain with no entry,
or a file that can't be read, counts as not fully watched, and never stops a launch or a clear.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from host_access.browser_domain import url_domain

log = logging.getLogger(__name__)
Entry = tuple[list[str], bool]  # the keys, and whether every frame was watched
NOT_WATCHED: Entry = ([], False)


def _path(profile: str) -> Path:
    return Path(f"{profile}.grant-frames.json")


def key_domain(key: object) -> str | None:
    """The registrable domain whose data a storage key names: its own origin's, not the outer page's."""
    if not isinstance(key, str) or not key.startswith(("http://", "https://")):
        return None
    return url_domain(key.split("^")[0])


def _load(profile: str) -> dict[str, Entry]:
    try:
        data = json.loads(_path(profile).read_text(encoding="utf-8"))
        entries = {domain: (entry["keys"], entry["watched"]) for domain, entry in data.items()}
        for domain, (keys, watched) in entries.items():
            if not isinstance(watched, bool) or not isinstance(keys, list) or any(key_domain(key) != domain for key in keys):
                raise ValueError("invalid frame record")
        return entries
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.warning("browser frame record could not be read (%s)", type(exc).__name__)
        return {}


def _save(profile: str, entries: dict[str, Entry]) -> None:
    path = _path(profile)
    if not entries:
        path.unlink(missing_ok=True)
        return
    from host_access.browser_identity import ensure_private_dir
    from host_access.browser_session_launch import _write_private_json

    ensure_private_dir(path.parent)
    _write_private_json(path, {domain: {"keys": sorted(set(keys)), "watched": watched}
                               for domain, (keys, watched) in entries.items()})


def entry(profile: str, domain: str) -> Entry:
    return _load(profile).get(domain, NOT_WATCHED)


def begin(profile: str, domain: str) -> None:
    """Start a newly recorded site's entry, replacing anything an earlier record of it left."""
    _save(profile, {**_load(profile), domain: ([], True)})


def add(profile: str, domain: str, key: str) -> bool:
    """Keep one key of a recorded domain; False when it is there already."""
    entries = _load(profile)
    keys, watched = entries.get(domain, NOT_WATCHED)
    if key in keys:
        return False
    _save(profile, {**entries, domain: ([*keys, key], watched)})
    return True


def missed(profile: str, domain: str) -> None:
    """Note that a frame of the site may have gone unseen."""
    entries = _load(profile)
    keys, watched = entries.get(domain, NOT_WATCHED)
    if watched:
        _save(profile, {**entries, domain: (keys, False)})


def cleared(profile: str, domain: str, *, recorded: bool) -> None:
    """Drop a cleared site's keys: the whole entry, or only the keys while another approval keeps it recorded."""
    entries = _load(profile)
    _, watched = entries.pop(domain, NOT_WATCHED)
    if recorded:
        entries[domain] = ([], watched)
    _save(profile, entries)
