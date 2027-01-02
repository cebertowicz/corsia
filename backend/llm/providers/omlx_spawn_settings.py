"""What CORSIA keeps in a spawn record of the settings it started its own server with."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: The only settings kept. Never a key.
_KEPT = (
    "port", "log_level", "max_concurrent_requests", "paged_ssd_cache_dir",
    "paged_ssd_cache_max_size", "hot_cache_max_size", "initial_cache_blocks", "no_cache",
)


def kept_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """The listed settings of one managed launch, with whether its disk cache is off."""
    off = bool(settings.get("no_cache")) or settings.get("paged_ssd_cache_dir") is None
    kept = {**settings, "no_cache": off}
    return {name: kept[name] for name in _KEPT if isinstance(kept.get(name), (str, int, float))}


def recorded_settings(record_path: Path) -> dict[str, Any] | None:
    """None when the record is older than this field, or gone."""
    try:
        record = json.loads(record_path.read_text())
    except (OSError, ValueError):
        return None
    kept = record.get("started_with") if isinstance(record, dict) else None
    return kept if isinstance(kept, dict) else None
