"""Preserve protected-file boundaries when an API accepts a path."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.host_path_policy import ordinary_host_path_denial
from tools.host_path_resolution import canonical, containment_key


def forbidden_path(value: Any, *, for_write: bool) -> bool:
    if isinstance(value, list):
        return any(forbidden_path(item, for_write=for_write) for item in value)
    if not isinstance(value, dict):
        return False
    for key, item in value.items():
        if isinstance(item, str) and (key == "path" or key.endswith("_path") or key == "directory"):
            path = canonical(Path(item))
            if ordinary_host_path_denial(path, for_write=for_write):
                return True
            folded = Path(containment_key(path))
            if folded.name.startswith(".env") or folded.suffix in {".pem", ".key", ".p12"}:
                return True
            if for_write and (
                {".corsia", "context"}.issubset(folded.parts) or {".corsia", "skills"}.issubset(folded.parts)
            ):
                return True
        if forbidden_path(item, for_write=for_write):
            return True
    return False
