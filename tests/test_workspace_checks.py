# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from typing import TYPE_CHECKING

import pytest
from support.processes import assert_gone, assert_reaped

from airedale.harness.pi import _finish_cleanup, _stop_process_group
from airedale.windows_job import WindowsJob

if TYPE_CHECKING:
    from pathlib import Path


async def _check_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, fallback: bool) -> None:
    start = tmp_path / "start"
    child_ready = tmp_path / "child-ready"
    pidfile = tmp_path / "child-pid"
    child_script = f"""
'airedale-command-check-test'
import pathlib, time
pathlib.Path({str(child_ready)!r}).touch()
time.sleep(60)
"""
    script = f"""
'airedale-command-check-test'
import pathlib, subprocess, sys, time
start = pathlib.Path({str(start)!r})
while not start.exists():
    time.sleep(0.01)
child = subprocess.Popen([sys.executable, '-c', {child_script!r}])
pidfile = pathlib.Path({str(pidfile)!r})
tmp = pidfile.with_suffix('.tmp')
tmp.write_text(str(child.pid))
tmp.replace(pidfile)
time.sleep(60)
"""
    windows = os.name == "nt"
    original_attach = WindowsJob.attach
    calls: list[tuple[int, str]] = []

    def attach(pid: int, *, role: str) -> WindowsJob | None:
        calls.append((pid, role))
        job = None if fallback else original_attach(pid, role=role)
        start.touch()
        return job

    if windows:
        monkeypatch.setattr(WindowsJob, "attach", staticmethod(attach))
    else:
        start.touch()

    process = await asyncio.create_subprocess_exec(sys.executable, "-c", script, start_new_session=not windows)
    job: WindowsJob | None = None
    success = False
    try:
        if windows:
            job = WindowsJob.attach(process.pid, role="command check process")
            assert calls == [(process.pid, "command check process")]
            assert (job is None) == fallback
        async with asyncio.timeout(15):
            while not (pidfile.exists() and child_ready.exists()):
                assert process.returncode is None
                await asyncio.sleep(0.01)
        child_pid = int(pidfile.read_text())
        await _finish_cleanup(_stop_process_group(process, job))
        if job is not None:
            job.close()
        assert_reaped(process.pid)
        assert_gone(child_pid)
        success = True
    finally:
        if process.returncode is None:
            await _finish_cleanup(_stop_process_group(process, job))
        if job is not None:
            job.close()
        if not success and pidfile.exists():
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(int(pidfile.read_text()), signal.SIGTERM)


class TestStopHelpersOnACommandTree:
    async def test_group_or_job_stop_kills_grandchild(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        await _check_tree(tmp_path, monkeypatch, fallback=False)

    @pytest.mark.skipif(os.name != "nt", reason="Windows only: taskkill fallback")
    async def test_taskkill_fallback_kills_live_tree(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        await _check_tree(tmp_path, monkeypatch, fallback=True)

    async def test_assert_gone_detects_live_process(self) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "'airedale-command-check-test'; import time; time.sleep(60)"
        )
        try:
            with pytest.raises(pytest.fail.Exception, match=f"process {process.pid} still runs"):
                assert_gone(process.pid, within=0.2)
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()
        assert_gone(process.pid, within=0.2)
