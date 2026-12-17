"""Per-workspace serialization for guidance repository cache initialization."""

import threading
import weakref
from _thread import RLock
from pathlib import Path

_locks: weakref.WeakValueDictionary[Path, RLock] = weakref.WeakValueDictionary()
_guard = threading.Lock()


def cache_lock(workspace: Path) -> RLock:
    """Return the same live lock to all callers using a workspace."""
    with _guard:
        lock = _locks.get(workspace)
        if lock is None:
            lock = RLock()
            _locks[workspace] = lock
        return lock
