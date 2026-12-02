"""Canonicalize stored paths with a parent cache scoped to one operation."""

from pathlib import Path


def canonical_path(path: str | Path, parents: dict[Path, Path]) -> Path:
    """Resolve each parent once while preserving resolution of symlink leaves."""
    path = Path(path).expanduser()
    parent = path.parent
    if parent not in parents:
        parents[parent] = parent.resolve(strict=False)
    candidate = parents[parent] / path.name
    return candidate.resolve(strict=False) if path.name in ('', '..') or candidate.is_symlink() else candidate
