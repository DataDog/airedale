# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import ctypes
import importlib.metadata
import json
import os
import subprocess
import sys
import time

import pytest
from test_env_launcher import LAUNCHER, SCRIPT, base_env, invoke

from airedale.agent_env import LAUNCH_VARIABLE, launch_spec, resolve

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows executable semantics")


def test_standard_handles(tmp_path):
    process, record = invoke(tmp_path, base_env())
    assert process.returncode == 0 and process.stdout == b"round trip"
    assert record is not None


def test_terminating_executable_stops_cli(tmp_path):
    record = tmp_path / "record.json"
    parent = base_env()
    result = resolve(parent, provider="openai")
    parent[LAUNCH_VARIABLE] = launch_spec(
        version=importlib.metadata.version("airedale"),
        target=[sys.executable, str(SCRIPT), str(record), "[]", "0"],
        keep=result.keep,
        rules=result.rules,
    )
    proc = subprocess.Popen(
        [str(LAUNCHER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=parent
    )
    win_dll = getattr(ctypes, "WinDLL", None)
    assert win_dll is not None
    api = win_dll("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    api.OpenProcess.restype = ctypes.c_void_p
    api.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    api.WaitForSingleObject.restype = ctypes.c_uint32
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = None
    try:
        deadline = time.monotonic() + 15
        pid = None
        while time.monotonic() < deadline:
            try:
                pid = json.loads(record.read_text())["pid"]
                break
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(0.05)
        assert pid is not None
        handle = api.OpenProcess(0x00100000, False, pid)
        assert handle
        proc.terminate()
        proc.wait(timeout=5)
        assert api.WaitForSingleObject(handle, 5000) == 0
    finally:
        if handle:
            api.CloseHandle(handle)
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=10)
