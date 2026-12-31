import subprocess
import sys
from pathlib import Path

import pytest

from proxy import priority


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_raises_a_below_normal_process():
    code = ("import ctypes; from proxy.priority import raise_priority; assert raise_priority();"
            "k = ctypes.WinDLL('kernel32'); k.GetCurrentProcess.restype = ctypes.c_void_p;"
            "k.GetPriorityClass.argtypes = [ctypes.c_void_p]; print(hex(k.GetPriorityClass(k.GetCurrentProcess())))")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                         text=True, timeout=30, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    assert out.stdout.strip() == "0x8000", out.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_restores_low_memory_priority():
    code = ("import ctypes; from proxy.priority import raise_priority; k = ctypes.WinDLL('kernel32');"
            "k.GetCurrentProcess.restype = ctypes.c_void_p; p = ctypes.c_void_p(k.GetCurrentProcess());"
            "v = ctypes.c_ulong(2); assert k.SetProcessInformation(p, 0, ctypes.byref(v), 4);"
            "raise_priority(); assert k.GetProcessInformation(p, 0, ctypes.byref(v), 4); print(v.value)")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                         text=True, timeout=30)
    assert out.stdout.strip() == "5", out.stderr


def test_does_nothing_off_windows(monkeypatch):
    monkeypatch.setattr(priority.sys, "platform", "linux")
    assert priority.raise_priority() is False
