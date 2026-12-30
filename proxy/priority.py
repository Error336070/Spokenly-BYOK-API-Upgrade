"""Windows process priority, so other programs' CPU load does not delay a dictation."""
import ctypes
import logging
import sys

log = logging.getLogger("proxy")

ABOVE_NORMAL_PRIORITY_CLASS = 0x8000
_PROCESS_POWER_THROTTLING = 4  # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling


class _PowerThrottling(ctypes.Structure):
    _fields_ = [("version", ctypes.c_ulong), ("control", ctypes.c_ulong), ("state", ctypes.c_ulong)]


def raise_priority() -> bool:
    """Above normal, and exempt from efficiency mode. Task Scheduler starts tasks at below normal by default.

    The proxy is idle except for a few milliseconds per dictation, so this takes no noticeable CPU time from others.
    """
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    process = kernel32.GetCurrentProcess()
    if not kernel32.SetPriorityClass(process, ABOVE_NORMAL_PRIORITY_CLASS):
        log.warning("could not raise the process priority: %s", ctypes.WinError(ctypes.get_last_error()))
        return False
    # control=1 (execution speed) with state=0 turns throttling off. Older Windows versions lack this; ignore that.
    throttling = _PowerThrottling(1, 1, 0)
    kernel32.SetProcessInformation(process, _PROCESS_POWER_THROTTLING, ctypes.byref(throttling),
                                   ctypes.sizeof(throttling))
    return True
