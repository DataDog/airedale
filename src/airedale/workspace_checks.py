# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from airedale.agent_env import resolve
from airedale.harness.base import _notify
from airedale.harness.pi import _finish_cleanup, _resolve_windows_program, _stop_process_group, _wait_for_exit
from airedale.private_report import open_private_report
from airedale.safe_log import exception_summary
from airedale.windows_job import WindowsJob

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from airedale.config.experiment import CommandEvaluatorConfig, EnvConfig
    from airedale.config.gateway import GatewayConfig
    from airedale.harness.base import ProgressCallback

logger = logging.getLogger(__name__)
COMMAND_JOB_ROLE = "command check process"
COMMAND_PIPE_GRACE_SECONDS = 5.0
COMMAND_DRAIN_SECONDS = 2.0


class _CountingTail:
    def __init__(self, limit: int = 65536) -> None:
        self.limit = limit
        self.total = 0
        self._data = bytearray()

    def append(self, chunk: bytes) -> None:
        self.total += len(chunk)
        self._data.extend(chunk)
        if len(self._data) > self.limit:
            del self._data[: len(self._data) - self.limit]

    def tail(self, n: int) -> bytes:
        return bytes(self._data[-n:]) if n > 0 else b""


def command_environment(
    policy: EnvConfig,
    *,
    provider: str,
    gateway: GatewayConfig | None,
    parent: Mapping[str, str] | None = None,
    windows: bool | None = None,
) -> dict[str, str]:
    names = [entry.api_key_env for entry in gateway.providers.values() if entry.api_key_env] if gateway else []
    return resolve(
        os.environ if parent is None else parent,
        provider=provider,
        gateway_credential=True,
        gateway_names=names,
        pi=True,
        allow=policy.allow,
        deny=policy.deny,
        set_values=policy.set,
        windows=windows,
    ).env


def internal_error_record(entry: CommandEvaluatorConfig) -> dict[str, Any]:
    record: dict[str, Any] = {
        "exit_code": None,
        "timed_out": False,
        "duration_ms": 0.0,
        "stdout_bytes": 0,
        "stderr_bytes": 0,
        "report": "none",
        "error": "internal_error",
    }
    if entry.output_tail_bytes:
        record.update(stdout_tail="", stderr_tail="")
    return record


async def _read(stream: asyncio.StreamReader, tail: _CountingTail) -> None:
    while chunk := await stream.read(65536):
        tail.append(chunk)


def _write_report(
    entry: CommandEvaluatorConfig, cell: str, record: dict[str, Any], stdout: _CountingTail, stderr: _CountingTail
) -> str:
    if not (stdout.total or stderr.total):
        return "none"
    try:
        now = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        fd, path = open_private_report(f"command-check-{now}-{secrets.token_hex(8)}.log")
        out, err = stdout.tail(65536), stderr.tail(65536)
        header = (
            "Raw output of a failed command check. It can hold credentials: keep this file private.\n"
            f"cell: {cell}\nlabel: {entry.name}\nrun: {json.dumps(entry.run)}\n"
            f"exit code: {record['exit_code'] if record['exit_code'] is not None else 'none'}\n"
            f"timed out: {'yes' if record['timed_out'] else 'no'}\n"
            f"stdout: {stdout.total} bytes, last {len(out)} kept\n"
            f"stderr: {stderr.total} bytes, last {len(err)} kept\n"
        )
        with os.fdopen(fd, "wb") as report:
            report.write(header.encode("utf-8"))
            report.write(b"== stdout ==\n" + out + b"\n== stderr ==\n" + err)
        logger.info("Command check report written to %s", path)
        return "written"
    except Exception:  # noqa: BLE001
        logger.warning("Command check report could not be written")
        return "not_written"


async def _clean_process(
    process: asyncio.subprocess.Process,
    job: WindowsJob | None,
    readers: list[asyncio.Task[None]],
    exit_task: asyncio.Task[int] | None,
) -> None:
    try:
        await _stop_process_group(process, job)
        if readers:
            await asyncio.wait(readers, timeout=COMMAND_DRAIN_SECONDS)
    finally:
        if exit_task is not None and not exit_task.done():
            exit_task.cancel()
        for task in readers:
            if not task.done():
                task.cancel()
        try:
            await asyncio.gather(*readers, *([exit_task] if exit_task is not None else []), return_exceptions=True)
        finally:
            try:
                # StreamReader has no public method to close its pipe.
                for fd in (1, 2):
                    pipe = process._transport.get_pipe_transport(fd)  # type: ignore[attr-defined]
                    if pipe is not None:
                        pipe.close()
            finally:
                if job is not None:
                    job.close()


async def _spawn(entry: CommandEvaluatorConfig, cwd: Path, env: Mapping[str, str]) -> asyncio.subprocess.Process:
    argv = list(entry.run)
    if os.name == "nt":
        program = _resolve_windows_program(argv[0], dict(env), cwd)
        if program is None:
            raise FileNotFoundError
        argv[0] = program
    return await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=dict(env),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=os.name != "nt",
    )


async def _one_command(entry: CommandEvaluatorConfig, cwd: Path, env: Mapping[str, str], cell: str) -> dict[str, Any]:
    start = time.monotonic()
    stdout, stderr = _CountingTail(), _CountingTail()
    record = internal_error_record(entry)
    process: asyncio.subprocess.Process | None = None
    job: WindowsJob | None = None
    readers: list[asyncio.Task[None]] = []
    exit_task: asyncio.Task[int] | None = None
    duration: float | None = None
    error: str | None = None
    timed_out = False
    try:
        spawn_task = asyncio.create_task(_spawn(entry, cwd, env))
        try:
            process = await asyncio.shield(spawn_task)
        except asyncio.CancelledError:

            async def stop_spawn() -> None:
                with contextlib.suppress(Exception):
                    child = await spawn_task
                    await _clean_process(child, None, [], None)

            await _finish_cleanup(stop_spawn())
            raise
        except FileNotFoundError:
            error = "not_found"
        except PermissionError:
            error = "permission_denied"
        except (OSError, ValueError):
            error = "start_failed"
        if process is not None:
            try:
                if os.name == "nt":
                    job = WindowsJob.attach(process.pid, role=COMMAND_JOB_ROLE)
                assert process.stdout is not None and process.stderr is not None
                readers = [
                    asyncio.create_task(_read(process.stdout, stdout)),
                    asyncio.create_task(_read(process.stderr, stderr)),
                ]
                exit_task = asyncio.create_task(_wait_for_exit(process))
                done, _ = await asyncio.wait({exit_task}, timeout=entry.timeout_seconds)
                timed_out = not done and process.returncode is None
                if not timed_out:
                    duration = (time.monotonic() - start) * 1000
                    await asyncio.wait(readers, timeout=COMMAND_PIPE_GRACE_SECONDS)
            finally:
                await _finish_cleanup(_clean_process(process, job, readers, exit_task))
            if duration is None:
                duration = (time.monotonic() - start) * 1000
            for reader in readers:
                if not reader.cancelled() and reader.exception() is not None:
                    raise reader.exception()  # type: ignore[misc]
            if process.returncode is None:
                error = "internal_error"
                logger.warning("Command check %s failed inside Airedale (the process did not stop)", entry.name)
    except Exception as exc:  # noqa: BLE001
        error = "internal_error"
        logger.warning("Command check %s failed inside Airedale (%s)", entry.name, exception_summary(exc))
    if duration is None:
        duration = (time.monotonic() - start) * 1000
    record.update(
        exit_code=None if error else process.returncode if process is not None else None,
        timed_out=timed_out,
        duration_ms=duration,
        stdout_bytes=stdout.total,
        stderr_bytes=stderr.total,
    )
    if error:
        record["error"] = error
    else:
        record.pop("error")
    if entry.output_tail_bytes:
        record["stdout_tail"] = stdout.tail(entry.output_tail_bytes).decode("utf-8", errors="replace")
        record["stderr_tail"] = stderr.tail(entry.output_tail_bytes).decode("utf-8", errors="replace")
    if error == "internal_error" or timed_out or (process is not None and process.returncode != 0):
        record["report"] = _write_report(entry, cell, record, stdout, stderr)
    return record


async def run_command_checks(
    entries: Sequence[CommandEvaluatorConfig],
    *,
    cwd: Path,
    env: Mapping[str, str],
    cell: str,
    progress: ProgressCallback | None,
) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for entry in entries:
        record = await _one_command(entry, cwd, env, cell)
        records[entry.name] = record
        error = record.get("error")
        if error == "internal_error":
            text = "failed inside Airedale"
        elif error:
            text = f"could not start ({error})"
        elif record["timed_out"]:
            text = f"timed out after {entry.timeout_seconds}s"
        else:
            text = f"exited with {record['exit_code']}"
        await _notify(progress, f"command check {entry.name} {text}: {cell}")
    return records
