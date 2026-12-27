"""Run a command that may bind or connect TCP on one port only (Linux Landlock).

Usage: python -I -S linux_network_guard.py PORT COMMAND [ARG ...]

The rules apply to this process, survive ``exec`` and pass to every descendant.
A refused call fails with EACCES. Without kernel support the command never starts.
"""

from __future__ import annotations

import ctypes
import os
import sys

# linux/landlock.h; the syscall numbers are the same on x86_64 and arm64.
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_NET_PORT = 2
_BIND_TCP, _CONNECT_TCP = 1, 2
_FIRST_ABI_WITH_TCP_RULES = 4
_PR_SET_NO_NEW_PRIVS = 38


class _Ruleset(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64), ("handled_access_net", ctypes.c_uint64)]


class _NetPort(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64)]


def _checked(result: int, step: str) -> int:
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, f"{step}: {os.strerror(code)}")
    return result


def restrict_tcp_to(port: int) -> None:
    """Limit this process and its future children to TCP on ``port``."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    number, size, pointer = ctypes.c_long, ctypes.c_size_t, ctypes.byref

    abi = _checked(
        libc.syscall(number(_CREATE_RULESET), None, size(0), ctypes.c_uint32(_CREATE_RULESET_VERSION)),
        "Landlock is unavailable",
    )
    if abi < _FIRST_ABI_WITH_TCP_RULES:
        raise RuntimeError(f"Landlock ABI {abi} has no TCP rules; refusing to run unguarded")

    access = _BIND_TCP | _CONNECT_TCP
    ruleset = _Ruleset(0, access)
    descriptor = _checked(
        libc.syscall(number(_CREATE_RULESET), pointer(ruleset), size(ctypes.sizeof(ruleset)), ctypes.c_uint32(0)),
        "create the Landlock ruleset",
    )
    try:
        rule = _NetPort(access, port)
        _checked(
            libc.syscall(number(_ADD_RULE), ctypes.c_int(descriptor), ctypes.c_int(_RULE_NET_PORT),
                         pointer(rule), ctypes.c_uint32(0)),
            "allow the fixture port",
        )
        unused = ctypes.c_ulong(0)
        _checked(libc.prctl(_PR_SET_NO_NEW_PRIVS, ctypes.c_ulong(1), unused, unused, unused), "set no_new_privs")
        _checked(
            libc.syscall(number(_RESTRICT_SELF), ctypes.c_int(descriptor), ctypes.c_uint32(0)),
            "apply the Landlock ruleset",
        )
    finally:
        os.close(descriptor)


if __name__ == "__main__":
    restrict_tcp_to(int(sys.argv[1]))
    os.execvp(sys.argv[2], sys.argv[2:])
