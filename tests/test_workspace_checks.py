# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from typing import TYPE_CHECKING

import pytest
from support.processes import assert_gone, assert_reaped

import airedale.harness.pi as pi
import airedale.workspace_checks as checks
from airedale.config.experiment import CommandEvaluatorConfig, EnvConfig
from airedale.config.gateway import GatewayConfig, ProviderGatewayConfig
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


def _entry(script: str, *, name: str = "test", timeout: float = 10, tail: int = 0) -> CommandEvaluatorConfig:
    return CommandEvaluatorConfig(
        type="command",
        name=name,
        run=(sys.executable, "-c", "'airedale-command-check-test'; " + script),
        timeout_seconds=timeout,
        output_tail_bytes=tail,
    )


async def _run(entries, tmp_path, *, env=None, progress=None):
    return await checks.run_command_checks(
        entries, cwd=tmp_path, env=os.environ if env is None else env, cell="model / scenario / task", progress=progress
    )


@pytest.mark.parametrize("exit_code", [0, 7])
async def test_exit_before_deadline_with_pending_exit_poll(tmp_path, monkeypatch, exit_code):
    exited = asyncio.Event()
    original_wait = asyncio.wait

    async def delayed_poll(process):
        await process.wait()
        exited.set()
        await asyncio.Event().wait()

    async def wait(tasks, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        if timeout == 0.05:
            await asyncio.wait_for(exited.wait(), timeout=15)
            assert len(tasks) == 1 and not next(iter(tasks)).done()
            return set(), set(tasks)
        return await original_wait(tasks, timeout=timeout, return_when=return_when)

    monkeypatch.setattr(checks, "_wait_for_exit", delayed_poll)
    monkeypatch.setattr(checks.asyncio, "wait", wait)
    result = (await _run([_entry(f"raise SystemExit({exit_code})", timeout=0.05)], tmp_path))["test"]
    assert result["exit_code"] == exit_code
    assert result["timed_out"] is False


async def test_commands_run_in_order(tmp_path):
    first = _entry("from pathlib import Path; Path('marker').write_text('yes'); raise SystemExit(3)", name="first")
    second = _entry("from pathlib import Path; assert Path('marker').read_text() == 'yes'", name="second")
    result = await _run([first, second], tmp_path)
    assert list(result) == ["first", "second"]
    assert result["first"]["exit_code"] == 3
    assert result["second"]["exit_code"] == 0


def test_command_environment_removes_credentials():
    parent: dict[str, str] = dict.fromkeys(
        (
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "CODEX_API_KEY",
            "CUSTOM_KEY",
            "DD_API_KEY",
            "DATADOG_HOST",
            "PI_SESSION_ID",
            "DD_ENV",
        ),
        "value",
    )
    policy = EnvConfig(allow=("*", "DD_ENV"), set={"EXPLICIT": "yes"})
    gateway = GatewayConfig({"openai": ProviderGatewayConfig("openai", api_key_env="CUSTOM_KEY")})
    env = checks.command_environment(policy, provider="openai", gateway=gateway, parent=parent)
    assert env == {"DD_ENV": "value", "EXPLICIT": "yes"}
    explicit = checks.command_environment(
        EnvConfig(allow=("PATH",), set={"DD_ENV": "set"}), provider="openai", gateway=None, parent={}
    )
    assert explicit == {"DD_ENV": "set"}


def test_command_environment_windows_names():
    names = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT")
    result = checks.command_environment(
        EnvConfig(deny=("*",)),
        provider="openai",
        gateway=None,
        parent={name.lower(): "value" for name in names},
        windows=True,
    )
    assert result == dict.fromkeys(names, "value")


def test_command_environment_empty_parent():
    assert checks.command_environment(EnvConfig(), provider="openai", gateway=None, parent={}) == {}


async def test_child_sees_filtered_environment(tmp_path):
    env = checks.command_environment(
        EnvConfig(set={"AIREDALE_CHECK_SET": "yes"}),
        provider="openai",
        gateway=None,
        parent={**os.environ, "OPENAI_API_KEY": "secret", "DD_API_KEY": "secret"},
    )
    result = (await _run([_entry("import os; print(','.join(sorted(os.environ)))", tail=16384)], tmp_path, env=env))[
        "test"
    ]
    names = result["stdout_tail"].split(",")
    assert "OPENAI_API_KEY" not in names and "DD_API_KEY" not in names
    assert "AIREDALE_CHECK_SET" in names


async def _assert_pipes_closed(pipes):
    async def wait_closed(pipe):
        handle = pipe.get_extra_info("pipe")
        while True:
            try:
                handle.fileno()
            except ValueError:
                return
            await asyncio.sleep(0.01)

    await asyncio.wait_for(asyncio.gather(*(wait_closed(pipe) for pipe in pipes)), timeout=5)


async def test_cleanup_closes_pipes_without_eof(tmp_path, monkeypatch):
    process = await checks._spawn(_entry("import time; time.sleep(60)"), tmp_path, os.environ)
    transport = process._transport  # type: ignore[attr-defined]
    pipes = [transport.get_pipe_transport(fd) for fd in (1, 2)]
    assert all(pipe is not None and not pipe.is_closing() for pipe in pipes)
    assert process.stdout is not None and process.stderr is not None
    readers = [
        asyncio.create_task(checks._read(process.stdout, checks._CountingTail())),
        asyncio.create_task(checks._read(process.stderr, checks._CountingTail())),
    ]
    original_stop = checks._stop_process_group

    async def no_stop(process, job):
        pass

    monkeypatch.setattr(checks, "_stop_process_group", no_stop)
    monkeypatch.setattr(checks, "COMMAND_DRAIN_SECONDS", 0.01)
    try:
        await checks._clean_process(process, None, readers, None)
        assert process.returncode is None
        assert all(pipe is not None and pipe.is_closing() for pipe in pipes)
        assert all(reader.done() for reader in readers)
        await _assert_pipes_closed(pipes)
    finally:
        await _finish_cleanup(original_stop(process, None))


async def test_spawn_cancellation_closes_pipes(tmp_path, monkeypatch):
    created, release = asyncio.Event(), asyncio.Event()
    processes = []
    original_spawn, original_stop = checks._spawn, checks._stop_process_group

    async def delayed_spawn(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        processes.append(process)
        created.set()
        await release.wait()
        return process

    async def no_stop(process, job):
        pass

    monkeypatch.setattr(checks, "_spawn", delayed_spawn)
    monkeypatch.setattr(checks, "_stop_process_group", no_stop)
    task = asyncio.create_task(_run([_entry("import time; time.sleep(60)")], tmp_path))
    try:
        await asyncio.wait_for(created.wait(), timeout=15)
        process = processes[0]
        transport = process._transport  # type: ignore[attr-defined]
        pipes = [transport.get_pipe_transport(fd) for fd in (1, 2)]
        assert all(pipe is not None and not pipe.is_closing() for pipe in pipes)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert process.returncode is None
        assert all(pipe is not None and pipe.is_closing() for pipe in pipes)
        await _assert_pipes_closed(pipes)
    finally:
        release.set()
        for process in processes:
            await _finish_cleanup(original_stop(process, None))


async def test_tails_default_off(tmp_path):
    result = (await _run([_entry("print('output')")], tmp_path))["test"]
    assert result["exit_code"] == 0 and result["report"] == "none"
    assert "stdout_tail" not in result and "stderr_tail" not in result


async def test_tail_keeps_white_space(tmp_path):
    result = (
        await _run([_entry("import os; os.write(1, b'1234  abc  '); os.write(2, b'1234  xyz  ')", tail=8)], tmp_path)
    )["test"]
    assert result["stdout_tail"] == "4  abc  "
    assert result["stderr_tail"] == "4  xyz  "


async def test_counts_are_exact(tmp_path):
    result = (
        await _run([_entry("import os; os.write(1, b'a' * 204800); os.write(2, b'b' * 204800)", tail=8)], tmp_path)
    )["test"]
    assert result["stdout_bytes"] == result["stderr_bytes"] == 204800
    assert result["stdout_tail"] == "a" * 8 and result["stderr_tail"] == "b" * 8


async def test_invalid_utf8_tail(tmp_path):
    result = (await _run([_entry("import os; os.write(1, bytes([255]))", tail=8)], tmp_path))["test"]
    assert result["stdout_tail"] == "\ufffd"


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: private report")
async def test_failed_command_writes_private_report(tmp_path, monkeypatch):
    monkeypatch.setenv("AIREDALE_OUTPUT_DIR", str(tmp_path))
    result = (await _run([_entry("import os; os.write(1, bytes([255, 1])); raise SystemExit(2)")], tmp_path))["test"]
    report = next(tmp_path.glob("command-check-*.log"))
    assert result["report"] == "written"
    assert report.stat().st_mode & 0o777 == 0o600
    assert b"== stdout ==\n\xff\x01" in report.read_bytes()


async def test_report_none_without_output_or_on_success(tmp_path, monkeypatch):
    monkeypatch.setenv("AIREDALE_OUTPUT_DIR", str(tmp_path))
    result = await _run([_entry("raise SystemExit(1)", name="bad"), _entry("print('ok')", name="ok")], tmp_path)
    assert result["bad"]["report"] == result["ok"]["report"] == "none"
    assert not list(tmp_path.glob("command-check-*.log"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: report directory permissions")
async def test_report_not_written_for_refused_directory(tmp_path, monkeypatch, caplog):
    tmp_path.chmod(0o755)
    monkeypatch.setenv("AIREDALE_OUTPUT_DIR", str(tmp_path))
    result = (await _run([_entry("print('secret'); raise SystemExit(1)")], tmp_path))["test"]
    assert result["report"] == "not_written"
    assert "Command check report could not be written" in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.skipif(os.name != "nt", reason="Windows only: private reports unavailable")
async def test_report_not_written_on_windows(tmp_path, monkeypatch):
    monkeypatch.setenv("AIREDALE_OUTPUT_DIR", str(tmp_path))
    result = (await _run([_entry("print('secret'); raise SystemExit(1)")], tmp_path))["test"]
    assert result["report"] == "not_written"


async def test_missing_executable(tmp_path):
    entry = CommandEvaluatorConfig(type="command", name="missing", run=("no-such-airedale-check",))
    result = (await _run([entry], tmp_path))["missing"]
    assert result["error"] == "not_found" and result["exit_code"] is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: execute permission")
async def test_permission_denied(tmp_path):
    executable = tmp_path / "not-executable"
    executable.write_text("#!/bin/sh\n")
    entry = CommandEvaluatorConfig(type="command", name="bad", run=(str(executable),))
    result = (await _run([entry], tmp_path))["bad"]
    assert result["error"] == "permission_denied" and result["exit_code"] is None


async def test_reader_error_is_internal_error(tmp_path, monkeypatch, caplog):
    original = checks._read
    calls = 0

    async def broken(stream, tail):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("private reader error")
        await original(stream, tail)

    monkeypatch.setattr(checks, "_read", broken)
    result = await _run([_entry("print('x')", name="bad"), _entry("pass", name="good")], tmp_path)
    assert result["bad"]["error"] == "internal_error" and result["good"]["exit_code"] == 0
    assert "private reader error" not in caplog.text


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: no-op group stop")
async def test_process_that_does_not_stop_is_internal_error(tmp_path, monkeypatch):
    processes = []
    original_spawn = checks._spawn

    async def spawn(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        processes.append(process)
        return process

    async def no_stop(process, job):
        pass

    monkeypatch.setattr(checks, "_spawn", spawn)
    monkeypatch.setattr(checks, "_stop_process_group", no_stop)
    monkeypatch.setattr(checks, "COMMAND_DRAIN_SECONDS", 0.1)
    try:
        result = (await _run([_entry("import time; time.sleep(60)", timeout=0.2)], tmp_path))["test"]
        assert result["error"] == "internal_error" and result["exit_code"] is None
    finally:
        for process in processes:
            await _finish_cleanup(_stop_process_group(process, None))


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: no Windows Job")
async def test_attach_not_called_on_posix(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("attach called")

    monkeypatch.setattr(WindowsJob, "attach", staticmethod(fail))
    assert (await _run([_entry("pass")], tmp_path))["test"]["exit_code"] == 0


def _tree_script(tmp_path, *, exit_parent=False):
    start, child_ready, pidfile = (tmp_path / name for name in ("start", "child-ready", "pids"))
    child_script = f"'airedale-command-check-test'; import os, pathlib, time; p = pathlib.Path({str(child_ready)!r}); tmp = p.with_suffix('.tmp'); tmp.write_text(str(os.getpid())); tmp.replace(p); time.sleep(60)"
    return f"""import os, pathlib, subprocess, sys, time
start = pathlib.Path({str(start)!r})
while not start.exists(): time.sleep(0.01)
child = subprocess.Popen([sys.executable, '-c', {child_script!r}])
ready = pathlib.Path({str(child_ready)!r})
while not ready.exists(): time.sleep(0.01)
pidfile = pathlib.Path({str(pidfile)!r})
tmp = pidfile.with_suffix('.tmp')
tmp.write_text(str(os.getpid()) + ' ' + str(child.pid))
tmp.replace(pidfile)
{"pass" if exit_parent else "time.sleep(60)"}
"""


def _tree_setup(tmp_path, monkeypatch, *, fallback=False):
    start = tmp_path / "start"
    monkeypatch.setattr(pi, "PI_TERMINATE_GRACE_SECONDS", 0.5)
    monkeypatch.setattr(checks, "COMMAND_PIPE_GRACE_SECONDS", 0.5)
    monkeypatch.setattr(checks, "COMMAND_DRAIN_SECONDS", 0.5)
    monkeypatch.setenv("AIREDALE_OUTPUT_DIR", str(tmp_path))
    calls = []
    if os.name == "nt":
        original_attach = WindowsJob.attach

        def attach(pid, *, role):
            job = None if fallback else original_attach(pid, role=role)
            calls.append((pid, role, job))
            start.touch()
            return job

        monkeypatch.setattr(WindowsJob, "attach", staticmethod(attach))
    else:
        start.touch()
    return calls


async def _wait_pids(tmp_path):
    async with asyncio.timeout(15):
        while not (tmp_path / "pids").exists():
            await asyncio.sleep(0.01)
    return tuple(map(int, (tmp_path / "pids").read_text().split()))


@pytest.fixture
def spawned_commands(monkeypatch):
    processes = []
    original = checks._spawn

    async def spawn(*args, **kwargs):
        process = await original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(checks, "_spawn", spawn)
    return processes


async def test_timeout_stops_tree(tmp_path, monkeypatch, spawned_commands):
    _tree_setup(tmp_path, monkeypatch)
    started = time.monotonic()
    task = asyncio.create_task(_run([_entry(_tree_script(tmp_path), timeout=0.5)], tmp_path))
    parent, child = await _wait_pids(tmp_path)
    result = (await task)["test"]
    assert result["timed_out"] is True
    assert len(spawned_commands) == 1
    assert_reaped(spawned_commands[0].pid)
    assert_gone(parent)
    assert_gone(child)
    assert_gone(int((tmp_path / "child-ready").read_text()))
    assert time.monotonic() - started < 5


async def test_exit_with_child_holding_stdout(tmp_path, monkeypatch):
    _tree_setup(tmp_path, monkeypatch)
    started = time.monotonic()
    task = asyncio.create_task(_run([_entry(_tree_script(tmp_path, exit_parent=True))], tmp_path))
    parent, child = await _wait_pids(tmp_path)
    result = (await task)["test"]
    assert result["exit_code"] == 0
    assert_reaped(parent)
    assert_gone(child)
    assert time.monotonic() - started < 5


async def test_cancellation_stops_tree(tmp_path, monkeypatch):
    _tree_setup(tmp_path, monkeypatch)
    later = _entry("from pathlib import Path; Path('later').touch()", name="later")
    task = asyncio.create_task(_run([_entry(_tree_script(tmp_path)), later], tmp_path))
    parent, child = await _wait_pids(tmp_path)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert_reaped(parent)
    assert_gone(child)
    assert not (tmp_path / "later").exists()
    assert not list(tmp_path.glob("command-check-*.log"))


async def test_second_cancellation_during_stop(tmp_path, monkeypatch):
    _tree_setup(tmp_path, monkeypatch)
    stopping, release = asyncio.Event(), asyncio.Event()
    original = checks._stop_process_group

    async def controlled(process, job):
        stopping.set()
        await release.wait()
        await original(process, job)

    monkeypatch.setattr(checks, "_stop_process_group", controlled)
    task = asyncio.create_task(_run([_entry(_tree_script(tmp_path))], tmp_path))
    parent, child = await _wait_pids(tmp_path)
    task.cancel()
    await stopping.wait()
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert_reaped(parent)
    assert_gone(child)


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: SIGTERM handler")
async def test_sigterm_exit_zero_is_timeout(tmp_path, monkeypatch):
    _tree_setup(tmp_path, monkeypatch)
    script = "import signal, sys, time; signal.signal(signal.SIGTERM, lambda *args: sys.exit(0)); time.sleep(60)"
    result = (await _run([_entry(script, timeout=0.5)], tmp_path))["test"]
    assert result["timed_out"] is True and result["exit_code"] == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows only: Job Object")
async def test_windows_job_role(tmp_path, monkeypatch, spawned_commands):
    calls = _tree_setup(tmp_path, monkeypatch)
    task = asyncio.create_task(_run([_entry(_tree_script(tmp_path), timeout=0.5)], tmp_path))
    parent, child = await _wait_pids(tmp_path)
    result = (await task)["test"]
    assert result["timed_out"] is True
    assert len(spawned_commands) == 1
    assert len(calls) == 1 and calls[0][:2] == (spawned_commands[0].pid, "command check process")
    assert calls[0][2] is not None
    assert_reaped(spawned_commands[0].pid)
    assert_gone(parent)
    assert_gone(child)
    assert_gone(int((tmp_path / "child-ready").read_text()))


@pytest.mark.skipif(os.name != "nt", reason="Windows only: taskkill fallback")
async def test_windows_taskkill_fallback(tmp_path, monkeypatch, spawned_commands):
    calls = _tree_setup(tmp_path, monkeypatch, fallback=True)
    task = asyncio.create_task(_run([_entry(_tree_script(tmp_path), timeout=0.5)], tmp_path))
    parent, child = await _wait_pids(tmp_path)
    result = (await task)["test"]
    assert result["timed_out"] is True
    assert len(spawned_commands) == 1
    assert calls == [(spawned_commands[0].pid, "command check process", None)]
    assert_reaped(spawned_commands[0].pid)
    assert_gone(parent)
    assert_gone(child)
    assert_gone(int((tmp_path / "child-ready").read_text()))
