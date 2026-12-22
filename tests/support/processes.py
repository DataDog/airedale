# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import ctypes
import os
import sys
import time

import pytest


def assert_reaped(pid: int) -> None:
    if os.name != "nt":
        with pytest.raises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
        return
    if sys.platform != "win32":
        pytest.fail("Windows process API required")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.GetExitCodeProcess.restype = ctypes.c_int
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int
    handle = kernel.OpenProcess(0x101000, 0, pid)
    if not handle:
        assert ctypes.get_last_error() == 87
        return
    try:
        assert kernel.WaitForSingleObject(handle, 2000) == 0
        exit_code = ctypes.c_uint32()
        assert kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        assert exit_code.value != 259
    finally:
        kernel.CloseHandle(handle)


def assert_gone(pid: int, *, within: float = 5.0) -> None:
    if os.name == "nt":
        try:
            assert_reaped(pid)
        except AssertionError:
            pytest.fail(f"process {pid} still runs")
        return

    deadline = time.monotonic() + within
    while True:
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        if time.monotonic() >= deadline:
            pytest.fail(f"process {pid} still runs")
        time.sleep(0.05)
