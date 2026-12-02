"""Canonicalize stored paths with a parent cache scoped to one operation."""

from pathlib import Path


def canonical_path(path: str | Path, parents: dict[Path, Path]) -> Path:
    """Resolve each parent once while preserving resolution of symlink leaves."""
    path = Path(path).expanduser()
    parent = path.parent
    if parent not in parents:
        parents[parent] = parent.resolve(strict=False)
    candidate = parents[parent] / path.name
    if path.name in ('', '..'):
        return candidate.resolve(strict=False)
    try:
        is_link = candidate.is_symlink()
    except OSError:
        # Match realpath(strict=False): an unreadable leaf is not resolved as a link.
        return candidate
    return candidate.resolve(strict=False) if is_link else candidate
