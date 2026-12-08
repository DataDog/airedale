# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Start an agent CLI with a filtered environment."""

from __future__ import annotations

import contextlib
import ctypes
import importlib.metadata
import json
import os
import signal
import subprocess
import sys

from airedale.agent_env import LAUNCH_VARIABLE, EnvRules, identity, inherited, valid_entry
from airedale.windows_job import WindowsJob


def _strings(value: object, *, patterns: bool = False) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not valid_entry(item, pattern=patterns) for item in value
    ):
        raise ValueError
    return value


def _read_spec(raw: str) -> tuple[list[str], set[str], EnvRules]:
    if len(raw) > 32000:
        raise ValueError
    spec = json.loads(raw)
    if not isinstance(spec, dict) or set(spec) != {"version", "target", "keep", "rules"}:
        raise ValueError
    if spec["version"] != importlib.metadata.version("airedale"):
        raise ValueError
    target = spec["target"]
    if (
        not isinstance(target, list)
        or not target
        or any(not isinstance(item, str) or "\x00" in item for item in target)
    ):
        raise ValueError
    if not os.path.isabs(target[0]):
        raise ValueError
    rules = spec["rules"]
    if not isinstance(rules, dict) or set(rules) != {"allow", "deny", "always_remove"}:
        raise ValueError
    allow = _strings(rules["allow"], patterns=True)
    deny = _strings(rules["deny"], patterns=True)
    removed = _strings(rules["always_remove"])
    keep = _strings(spec["keep"])
    windows = os.name == "nt"
    return (
        target,
        {identity(name, windows=windows) for name in keep},
        EnvRules(tuple(allow), tuple(deny), tuple(n.upper() for n in removed)),
    )


def _kernel32():
    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        raise OSError("Windows API unavailable")
    api = win_dll("kernel32", use_last_error=True)
    handle = ctypes.c_void_p
    api.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    api.OpenProcess.restype = handle
    api.WaitForMultipleObjects.argtypes = [ctypes.c_uint32, ctypes.POINTER(handle), ctypes.c_int, ctypes.c_uint32]
    api.WaitForMultipleObjects.restype = ctypes.c_uint32
    api.CloseHandle.argtypes = [handle]
    api.CloseHandle.restype = ctypes.c_int
    return api


def _windows_failure() -> int:
    print("agent environment launcher: Windows process error", file=sys.stderr)
    return 2


def _run_windows(target, env, *, api=None, popen=None, attach=None):
    api = api or _kernel32()
    popen = popen or subprocess.Popen
    attach = attach or WindowsJob.attach
    parent = api.OpenProcess(0x00100000, False, os.getppid())
    if not parent:
        return _windows_failure()
    try:
        process = popen(target, env=env, stdin=sys.stdin.buffer, stdout=sys.stdout.buffer, stderr=sys.stderr.buffer)
        job = attach(process.pid)
        if job is None:
            with contextlib.suppress(OSError):
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
            with contextlib.suppress(OSError):
                process.kill()
            process.wait()
            return _windows_failure()
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            handles = (ctypes.c_void_p * 2)(int(getattr(process, "_handle", 0)), parent)
            result = api.WaitForMultipleObjects(2, handles, False, 0xFFFFFFFF)
            if result != 0:
                job.terminate()
            if result not in (0, 1):
                process.wait()
                return _windows_failure()
            return process.wait()
        finally:
            job.close()
    finally:
        api.CloseHandle(parent)


def main() -> int:
    try:
        raw = os.environ.get(LAUNCH_VARIABLE)
        if raw is None:
            raise ValueError
        target, keep, rules = _read_spec(raw)
        windows = os.name == "nt"
        env = {
            name: value
            for name, value in os.environ.items()
            if name != LAUNCH_VARIABLE
            and (identity(name, windows=windows) in keep or inherited(name, rules, windows=windows))
        }
        command = [*target, *sys.argv[1:]]
        if windows:
            return _run_windows(command, env)
        os.execve(target[0], command, env)
    except (OSError, ValueError, TypeError, json.JSONDecodeError, importlib.metadata.PackageNotFoundError):
        sys.stderr.buffer.write(b"agent environment launcher: invalid spec or target\n")
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
