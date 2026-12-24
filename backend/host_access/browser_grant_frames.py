"""The file of storage keys seen on a recorded site's frames, beside its site record.

A frame's saved data sits under its own storage key, like "https://frame.example/^0https://page.example", which no
address or cookie names once the frame has closed. ``<profile>.grant-frames.json`` keeps the keys seen for each
recorded domain. It is a file of its own because an older build refuses a site record with a field it doesn't know,
and then can't start the browser.

``browser_grant_records`` owns the site states and calls everything here under its records lock. A key also names the
page around the frame, so no key goes in a log, an event or an error; the recorded domain may.
"""
from __future__ import annotations

import json
from pathlib import Path

from host_access.browser_domain import url_domain

Keys = dict[str, list[str]]  # recorded domain -> the storage keys seen on its frames


def _path(profile: str) -> Path:
    return Path(f"{profile}.grant-frames.json")


def key_domain(key: object) -> str | None:
    """The registrable domain whose data a storage key names: its own origin's, not the outer page's."""
    if not isinstance(key, str) or not key.startswith(("http://", "https://")):
        return None
    return url_domain(key.split("^")[0])


def _all_on(domain: str, keys: object) -> bool:
    """Whether these are storage keys of this domain. Thousands of keys can share one origin, so each is checked once."""
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        return False
    return all(key_domain(origin) == domain for origin in {key.split("^")[0] for key in keys})


def load(profile: str) -> Keys:
    """Every domain's keys; OSError or ValueError when the file is there and can't be read."""
    try:
        data = json.loads(_path(profile).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not all(_all_on(domain, keys) for domain, keys in data.items()):
        raise ValueError("invalid frame record")
    return data


def save(profile: str, keys: Keys) -> None:
    path = _path(profile)
    if not any(keys.values()):
        path.unlink(missing_ok=True)
        return
    from host_access.browser_identity import ensure_private_dir
    from host_access.browser_session_launch import _write_private_json

    ensure_private_dir(path.parent)
    _write_private_json(path, {domain: sorted(set(rows)) for domain, rows in keys.items() if rows})
