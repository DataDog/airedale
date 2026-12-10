# Unless explicitly stated otherwise all files in this repository are licensed under the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def retry_windows_access(operation: Callable[[], object]) -> None:
    deadline = time.monotonic() + 2
    while True:
        try:
            operation()
            return
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33) or time.monotonic() >= deadline:
                raise
            time.sleep(0.005)


def _unavailable(detail: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail(detail)
    pytest.skip(detail)


def make_symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except OSError as exc:
        _unavailable(f"cannot create symbolic link: {exc}")


def make_junction(link: Path, target: Path) -> None:
    try:
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
    except OSError as exc:
        _unavailable(f"cannot create junction: {exc}")
        return
    if result.returncode:
        _unavailable(f"cannot create junction: {result.stderr.decode(errors='replace')}")


def mount_volume_at(path: Path, volume: str) -> None:
    if sys.platform != "win32":
        _unavailable("Windows mount API required")
        return
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    except OSError as exc:
        _unavailable(f"cannot load Windows mount API: {exc}")
        return
    mount = kernel.SetVolumeMountPointW
    mount.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    mount.restype = ctypes.c_int
    if not mount(str(path) + "\\", volume):
        _unavailable(f"cannot mount volume: Windows error {ctypes.get_last_error()}")
