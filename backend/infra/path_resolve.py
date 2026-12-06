"""Resolve many paths in one pass without re-walking shared directories."""

from __future__ import annotations

import os
from pathlib import Path


def resolve_with_memo(path: str | Path, memo: dict[Path, Path] | None) -> Path:
    """Return ``Path(path).expanduser().resolve(strict=False)``.

    With ``memo``, every directory above ``path`` is resolved once per memo
    and reused by later paths. A realpath walks components left to right, so a
    path resolves to its resolved parent plus its last component, with that
    component followed when it is a symlink. A path whose last component is
    ``..`` (or the root) takes the plain resolve, as does a relative path. The
    memo belongs to one caller's batch; nothing is kept between batches.
    """
    plain = Path(path).expanduser()
    if memo is None or not plain.is_absolute():
        return plain.resolve(strict=False)
    return _resolve_absolute(plain, memo)


def _resolve_absolute(plain: Path, memo: dict[Path, Path]) -> Path:
    """Resolve an absolute path through ``memo``, one ``lstat`` per new component."""
    known = memo.get(plain)
    if known is not None:
        return known
    if plain.name in ("", ".", ".."):
        resolved = plain.resolve(strict=False)
    else:
        leaf = _resolve_absolute(plain.parent, memo) / plain.name
        resolved = leaf.resolve(strict=False) if os.path.islink(leaf) else leaf
    memo[plain] = resolved
    return resolved
