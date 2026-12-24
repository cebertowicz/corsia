"""Read macOS resource policies and temporarily lower the calling thread's disk priority.

Policy values come from the SDK headers named below.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import ctypes
from functools import cache
import sys

from loguru import logger

from infra.thread_cpu import KERN_RETURN_T, KERN_SUCCESS, MACH_MSG_TYPE_NUMBER_T, MACH_PORT_T

_IOPOL_TYPE_DISK = 0  # <sys/resource.h> IOPOL_TYPE_DISK: the disk I/O policy
_IOPOL_SCOPE_PROCESS = 0  # <sys/resource.h> IOPOL_SCOPE_PROCESS: this process
_IOPOL_SCOPE_THREAD = 1  # <sys/resource.h> IOPOL_SCOPE_THREAD: the calling thread
_IOPOL_THROTTLE = 3  # <sys/resource.h> IOPOL_THROTTLE: background disk I/O
# <sys/resource.h> IOPOL_DEFAULT to IOPOL_STANDARD, in that order.
_IO_POLICY_NAMES = {0: "DEFAULT", 1: "IMPORTANT", 2: "PASSIVE", 3: "THROTTLE", 4: "UTILITY", 5: "STANDARD"}

_TASK_CATEGORY_POLICY = 1  # <mach/task_policy.h> TASK_CATEGORY_POLICY: the task's role
# <mach/task_policy.h> TASK_CATEGORY_POLICY_COUNT: struct task_category_policy is one integer_t.
_TASK_CATEGORY_POLICY_COUNT = 1
_TASK_BASE_QOS_POLICY = 8  # <mach/task_policy.h> TASK_BASE_QOS_POLICY: the task's base QoS
_TASK_OVERRIDE_QOS_POLICY = 9  # <mach/task_policy.h> TASK_OVERRIDE_QOS_POLICY: the task's overridden QoS
# <mach/task_policy.h> TASK_QOS_POLICY_COUNT: struct task_qos_policy is latency and throughput.
_TASK_QOS_POLICY_COUNT = 2
_LATENCY_QOS_TIER_MASK = 0xFF << 16  # <mach/task_policy.h> LATENCY_QOS_TIER_n is (0xFF << 16) | n
_THROUGHPUT_QOS_TIER_MASK = 0xFE << 16  # <mach/task_policy.h> THROUGHPUT_QOS_TIER_n is (0xFE << 16) | n
_QOS_TIER_UNSPECIFIED = 0  # <mach/task_policy.h> LATENCY_QOS_TIER_UNSPECIFIED, likewise throughput
_QOS_TIER_FIRST = 1  # <mach/task_policy.h>: the numbered tiers are 1 to 6, named TIER_0 to TIER_5
_QOS_TIER_COUNT = 6  # <mach/task_policy.h>: six numbered tiers in each QoS policy
# <mach/task_policy.h> enum task_role, whose values run from TASK_RENICED to TASK_USER_INIT_APPLICATION.
_TASK_ROLE_NAMES = {
    -1: "RENICED", 0: "UNSPECIFIED", 1: "FOREGROUND_APPLICATION", 2: "BACKGROUND_APPLICATION",
    3: "CONTROL_APPLICATION", 4: "GRAPHICS_SERVER", 5: "THROTTLE_APPLICATION", 6: "NONUI_APPLICATION",
    7: "DEFAULT_APPLICATION", 8: "DARWINBG_APPLICATION", 9: "USER_INIT_APPLICATION",
}
_INTEGER_T_MASK = 0xFFFFFFFF  # <mach/vm_types.h>: integer_t is a signed 32-bit int, printed unsigned


def _disk_policy_reader(libc: ctypes.CDLL):
    # int getiopolicy_np(int type, int scope), <sys/resource.h>.
    get_io = libc.getiopolicy_np
    get_io.argtypes = [ctypes.c_int, ctypes.c_int]
    get_io.restype = ctypes.c_int
    return get_io


@cache
def _thread_disk_policy_libc() -> ctypes.CDLL:
    libc = ctypes.CDLL(None, use_errno=True)
    _disk_policy_reader(libc)
    # int setiopolicy_np(int type, int scope, int policy), <sys/resource.h>.
    libc.setiopolicy_np.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    libc.setiopolicy_np.restype = ctypes.c_int
    return libc


@contextmanager
def background_disk_io() -> Iterator[None]:
    """Throttle file work on this thread and restore its prior disk policy before returning."""
    if sys.platform != "darwin":
        yield
        return

    changed = False
    try:
        libc = _thread_disk_policy_libc()
        previous = libc.getiopolicy_np(_IOPOL_TYPE_DISK, _IOPOL_SCOPE_THREAD)
        if previous < 0:
            raise OSError(ctypes.get_errno(), "getiopolicy_np failed")
        if previous != _IOPOL_THROTTLE:
            if libc.setiopolicy_np(_IOPOL_TYPE_DISK, _IOPOL_SCOPE_THREAD, _IOPOL_THROTTLE) != 0:
                raise OSError(ctypes.get_errno(), "setiopolicy_np failed")
            changed = True
    except (AttributeError, OSError) as error:
        logger.warning("background disk priority unavailable: {}", type(error).__name__)

    try:
        yield
    finally:
        if changed and libc.setiopolicy_np(_IOPOL_TYPE_DISK, _IOPOL_SCOPE_THREAD, previous) != 0:
            # The cleanup worker must stop before opening another write transaction.
            raise SystemExit("file cleanup worker could not restore disk priority")


def log_darwin_resource_policy(logger) -> None:
    """Observe the process and startup thread without changing their policies."""
    if sys.platform != "darwin":
        return
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        get_io = _disk_policy_reader(libc)
        policies = []
        for scope in (_IOPOL_SCOPE_PROCESS, _IOPOL_SCOPE_THREAD):
            value = get_io(_IOPOL_TYPE_DISK, scope)
            if value < 0:
                raise OSError(ctypes.get_errno(), f"getiopolicy_np scope {scope} failed")
            policies.append(value)
        process, thread = policies
        # kern_return_t task_policy_get(task, flavor, policy_info, policy_infoCnt, get_default)
        # takes a mach_port_t, a natural_t flavor, an integer_t array, a mach_msg_type_number_t
        # count and a boolean_t default flag (<mach/task.h>, <mach/vm_types.h>, <mach/boolean.h>).
        role = ctypes.c_int()
        count = MACH_MSG_TYPE_NUMBER_T(_TASK_CATEGORY_POLICY_COUNT)
        default = ctypes.c_int()
        get_task = libc.task_policy_get
        get_task.argtypes = [MACH_PORT_T, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                             ctypes.POINTER(MACH_MSG_TYPE_NUMBER_T), ctypes.POINTER(ctypes.c_int)]
        get_task.restype = KERN_RETURN_T
        task = MACH_PORT_T.in_dll(libc, "mach_task_self_").value  # <mach/mach_init.h>
        result = get_task(task, _TASK_CATEGORY_POLICY, ctypes.byref(role), ctypes.byref(count),
                          ctypes.byref(default))
        if result != KERN_SUCCESS or count.value != _TASK_CATEGORY_POLICY_COUNT:
            raise RuntimeError(f"task_policy_get failed: {result}, count={count.value}")
        qos_fields = []
        for flavor, label in ((_TASK_BASE_QOS_POLICY, "base"), (_TASK_OVERRIDE_QOS_POLICY, "override")):
            values = (ctypes.c_int * _TASK_QOS_POLICY_COUNT)()
            qos_count = MACH_MSG_TYPE_NUMBER_T(_TASK_QOS_POLICY_COUNT)
            qos_default = ctypes.c_int()
            result = get_task(task, flavor, values, ctypes.byref(qos_count), ctypes.byref(qos_default))
            if result != KERN_SUCCESS or qos_count.value != _TASK_QOS_POLICY_COUNT:
                raise RuntimeError(f"task_policy_get flavor {flavor} failed: {result}, count={qos_count.value}")
            for index, (kind, mask) in enumerate((("latency", _LATENCY_QOS_TIER_MASK),
                                                  ("throughput", _THROUGHPUT_QOS_TIER_MASK))):
                raw = values[index] & _INTEGER_T_MASK
                names = {_QOS_TIER_UNSPECIFIED: "UNSPECIFIED",
                         **{mask | (_QOS_TIER_FIRST + tier): f"TIER_{tier}"
                            for tier in range(_QOS_TIER_COUNT)}}
                qos_fields.append(f"task_{label}_{kind}=0x{raw:x}({names.get(raw, 'UNKNOWN')})")
            qos_fields.append(f"task_{label}_default={qos_default.value}")
        logger.info("startup resource policy: io_policy_process={}({}) io_policy_thread={}({}) "
                    "task_role={}({}) task_role_default={} {}", process,
                    _IO_POLICY_NAMES.get(process, "UNKNOWN"), thread,
                    _IO_POLICY_NAMES.get(thread, "UNKNOWN"), role.value,
                    _TASK_ROLE_NAMES.get(role.value, "UNKNOWN"), default.value, " ".join(qos_fields))
    except Exception as exc:
        logger.warning("startup resource policy unavailable: {}: {}", type(exc).__name__, exc)