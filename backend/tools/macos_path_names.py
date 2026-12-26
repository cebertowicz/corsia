"""One name for a place on macOS, where the same file answers to several paths.

Besides its plain path, a file under ``/Users`` also opens as
``/System/Volumes/Data/Users/...``, ``/.vol/<device>/<file number>``,
``/.nofollow/Users/...`` and ``/.resolve/<flags>/Users/...``. None of these is a
symbolic link, so ``Path.resolve`` keeps them as written.
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
import os
from pathlib import Path
import struct
import sys

_DIRECTORY = 2  # VDIR
_NOFOLLOW = 1  # FSOPT_NOFOLLOW
# struct attrlist: five attribute groups, asking for ATTR_CMN_OBJTYPE and ATTR_CMN_FULLPATH.
_WANTED = struct.pack("=HHIIIII", 5, 0, 0x08000008, 0, 0, 0, 0)
_REPLY = struct.Struct("=IIiI")  # reply size, object type, then the name's offset and length
_NAME_FIELD = 8  # the name's offset counts from its own field


@lru_cache(maxsize=1)
def _getattrlist():
    call = ctypes.CDLL(None, use_errno=True).getattrlist
    call.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32]
    return call


def _ask(path: Path) -> tuple[int, Path] | None:
    """The object type and name the system reports, without opening the file; None when it can't be read."""
    reply = ctypes.create_string_buffer(_REPLY.size + 4096)
    if "\0" in str(path) or _getattrlist()(os.fsencode(path), _WANTED, reply, len(reply), _NOFOLLOW):
        return None
    _size, kind, offset, length = _REPLY.unpack_from(reply)
    return kind, Path(os.fsdecode(reply.raw[_NAME_FIELD + offset:_NAME_FIELD + offset + length].rstrip(b"\0")))


def without_prefix(path: Path) -> Path:
    """Drop the prefixes that only change how links are followed, and name a leading file number."""
    parts = path.parts
    if sys.platform != "darwin" or not path.is_absolute() or len(parts) < 2 or parts[1] not in {".nofollow", ".resolve", ".vol"}:
        return path
    while len(parts) > 1 and parts[1] in {".nofollow", ".resolve"}:
        parts = (parts[0], *parts[2 if parts[1] == ".nofollow" else 3:])
    if len(parts) > 3 and parts[1] == ".vol" and (named := _ask(Path(*parts[:4]))):
        return named[1].joinpath(*parts[4:])
    return Path(*parts)


def system_name(path: Path) -> Path:
    """Return ``path`` by the system's own name when it is written through another route.

    The nearest folder is named and the rest appended: a file that does not
    exist yet has no name, and a file with two hard links could be given the
    other one. Any other path, one that differs only by letter case included, is
    returned as written.
    """
    plain = without_prefix(path)
    if sys.platform != "darwin" or [part.casefold() for part in plain.parts[1:4]] != ["system", "volumes", "data"]:
        return plain
    for folder in (plain, *plain.parents):
        if (named := _ask(folder)) and named[0] == _DIRECTORY:
            return named[1] / plain.relative_to(folder)
    return plain
