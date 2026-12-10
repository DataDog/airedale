# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Capture workspace changes without exposing harness files."""

from __future__ import annotations

import asyncio
import base64
import bisect
import contextlib
import hashlib
import json
import logging
import ntpath
import os
import re
import secrets
import shutil
import signal
import stat
import struct
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping

from airedale import nt_files as nt
from airedale import nt_storage
from airedale import workspace_reader as reader_module
from airedale.agent_env import WINDOWS_REQUIRED_NAMES
from airedale.config.experiment import (
    CAPTURE_TEXT_OMISSIONS,
    WorkdirCaptureConfig,
    capture_envelope,
    capture_envelope_bound,
)
from airedale.private_report import open_private_report
from airedale.skills import _derive_skill_name
from airedale.windows_job import WindowsJob
from airedale.workspace_reader import Directory, Entry, ReaderError, WorkspaceReader, reader_supported

logger = logging.getLogger(__name__)

FINGERPRINT_LIMIT = 1024 * 1024
TEXT_INPUT_LIMIT = 1024 * 1024
TEXT_LINE_LIMIT = 20000
PATCH_TIME_LIMIT_SECONDS = 2.0
CHILD_STOP_LIMIT_SECONDS = 2.0
CAPTURE_TIME_LIMIT_SECONDS = 60.0
Fingerprint = tuple[int, str]


def write_failed_run_report(capture: dict) -> str:
    if not capture.get("files"):
        return "none"
    try:
        serialized = json.dumps(capture, ensure_ascii=True)
        name = f"workspace-run-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(8)}.json"
        fd, path = open_private_report(name)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(serialized)
        logger.info("Workspace capture report written to %s", path)
        return "written"
    except Exception:
        logger.warning("Workspace capture report could not be written")
        return "not_written"


def metadata_summary(capture: dict, *, run_failed: bool, report: str | None = None) -> dict:
    summary = {key: capture[key] for key in ("mode", "status", "reason", "truncated", "total_files", "omitted_files")}
    summary["run_failed"] = run_failed
    if run_failed:
        summary["report"] = report if report is not None else "none"
    return summary


class CaptureError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def capture_supported(os_name: str = os.name) -> bool:
    return reader_supported(os_name)


def error_capture(config: WorkdirCaptureConfig, mode: str, reason: str) -> dict:
    result = capture_envelope(
        config, mode=mode, status="error", reason=reason, truncated=False, total_files=0, omitted_files=0
    )
    result["files"] = []
    return result


def match_form(name: str, *, platform: str, precompose: bool) -> str:
    if platform == "darwin" and precompose:
        return unicodedata.normalize("NFC", name)
    return name


def _ascii_fold(name: str) -> str:
    return name.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))


def exclusion_entries(engine: str, skills: tuple[str, ...], extra: tuple[str, ...]) -> tuple[str, ...]:
    root = {"claude": ".claude/skills", "codex": ".codex/skills"}.get(engine)
    staged = tuple(f"{root}/{_derive_skill_name(Path(skill).name)}" for skill in skills) if root else ()
    return (".dd-ai-devx-codex-home", *staged, *extra)


def excluded(name: str, exclusions: tuple[str, ...], *, files_mode: bool = False) -> bool:
    folded = _ascii_fold(name)
    if files_mode and any(_ascii_fold(part) == ".git" for part in name.split("/")):
        return True
    return any(folded == _ascii_fold(path) or folded.startswith(_ascii_fold(path) + "/") for path in exclusions)


def pathspec_entries(exclusions: tuple[str, ...], *, platform: str, precompose: bool) -> tuple[str, ...]:
    return tuple(
        f":(exclude,icase,literal){match_form(path, platform=platform, precompose=precompose)}" for path in exclusions
    )


def refused_storage_roots(workspace: str | Path, cache_root: str | Path) -> tuple[str, ...]:
    roots = [str(workspace), str(cache_root), tempfile.gettempdir()]
    if os.name == "nt":
        roots.extend(os.environ[key] for key in ("TEMP", "TMP", "TMPDIR") if os.environ.get(key))
        if os.environ.get("SYSTEMROOT"):
            roots.append(os.path.join(os.environ["SYSTEMROOT"], "Temp"))
    else:
        roots.extend(("/tmp", "/var/tmp"))
        if os.environ.get("TMPDIR"):
            roots.append(os.environ["TMPDIR"])
    return tuple(os.path.realpath(path) for path in roots)


def _inside(path: str, roots: tuple[str, ...]) -> bool:
    normalized = os.path.normcase(path)
    identities: set[tuple[int, int]] = set()
    for root in roots:
        try:
            if os.path.commonpath((normalized, os.path.normcase(root))) == os.path.normcase(root):
                return True
        except ValueError:
            pass
        try:
            info = os.stat(root)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise CaptureError("unsafe_storage") from exc
        identities.add((info.st_dev, info.st_ino))
    ancestor = path
    while True:
        try:
            info = os.stat(ancestor)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise CaptureError("unsafe_storage") from exc
        else:
            if (info.st_dev, info.st_ino) in identities:
                return True
        parent = os.path.dirname(ancestor)
        if parent == ancestor:
            return False
        ancestor = parent


def text_input(data: bytes | None, *, path: str) -> tuple[str | None, str | None]:
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        return None, "control_name"
    if data is None:
        return None, "too_large"
    if len(data) > TEXT_INPUT_LIMIT:
        return None, "too_large"
    if b"\0" in data[:8000]:
        return None, "binary"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "not_utf8"
    line_count = text.count("\n") + int(bool(text) and not text.endswith("\n"))
    if line_count > TEXT_LINE_LIMIT:
        return None, "too_large"
    return text, None


def _normalized_fingerprints(data: bytes) -> set[Fingerprint]:
    lf = data.replace(b"\r\n", b"\n")
    crlf = lf.replace(b"\n", b"\r\n")
    return {(len(value), hashlib.sha256(value).hexdigest()) for value in (lf, crlf)}


def operator_fingerprint(path: Path, *, normalized: set[Fingerprint] | None = None) -> Fingerprint | None:
    if os.name == "nt":
        return _operator_fingerprint_windows(path, normalized=normalized)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
        with os.fdopen(fd, "rb") as file:
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > FINGERPRINT_LIMIT:
                raise CaptureError("guard_incomplete")
            data = file.read(FINGERPRINT_LIMIT)
            after = os.fstat(file.fileno())
            if len(data) != before.st_size or (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ):
                raise CaptureError("guard_incomplete")
    except FileNotFoundError as exc:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as stat_exc:
            raise CaptureError("guard_incomplete") from stat_exc
        raise CaptureError("guard_incomplete") from exc
    except OSError as exc:
        raise CaptureError("guard_incomplete") from exc
    if normalized is not None:
        normalized.update(_normalized_fingerprints(data))
    return len(data), hashlib.sha256(data).hexdigest()


def _operator_fingerprint_windows(path: Path, *, normalized: set[Fingerprint] | None = None) -> Fingerprint | None:
    if sys.platform != "win32":
        raise CaptureError("guard_incomplete")
    import msvcrt

    given = os.fspath(path)
    if not nt.valid_root_form(given):
        raise CaptureError("guard_incomplete")
    resolved = os.path.abspath(given)
    drive, tail = ntpath.splitdrive(resolved)
    parts = tuple(part for part in tail.replace("/", "\\").split("\\") if part)
    if not nt.valid_root_form(resolved) or not parts or not all(nt.valid_name(part) for part in parts):
        raise CaptureError("guard_incomplete")
    try:
        handle = nt.open_handle(
            "\\??\\" + drive + "\\" + "\\".join(parts),
            parent=None,
            access=0x100081,
            share=5,
            disposition=1,
            options=0x400064,
        )
    except nt.NtError as exc:
        if exc.category == "missing":
            try:
                os.lstat(path)
            except FileNotFoundError:
                return None
            except OSError as stat_exc:
                raise CaptureError("guard_incomplete") from stat_exc
        raise CaptureError("guard_incomplete") from exc
    try:
        before = reader_module._nt_facts(handle)
        device_type, characteristics = struct.unpack_from("<II", nt.query_information(handle, 4, 8, volume=True))
        if before.kind != "file" or before.size > FINGERPRINT_LIMIT or device_type != 7 or characteristics & 0x10:
            raise CaptureError("guard_incomplete")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except (nt.NtError, ReaderError, OSError, struct.error) as exc:
        nt.close_handle(handle)
        raise CaptureError("guard_incomplete") from exc
    except BaseException:
        nt.close_handle(handle)
        raise
    try:
        data = bytearray()
        while len(data) < before.size:
            chunk = os.read(fd, min(65536, before.size - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        after = reader_module._nt_facts(msvcrt.get_osfhandle(fd))
        if len(data) != before.size or after.marker != before.marker:
            raise CaptureError("guard_incomplete")
    except (ReaderError, OSError) as exc:
        raise CaptureError("guard_incomplete") from exc
    finally:
        os.close(fd)
    content = bytes(data)
    if normalized is not None:
        normalized.update(_normalized_fingerprints(content))
    return len(content), hashlib.sha256(content).hexdigest()


def codex_fingerprint(reader: WorkspaceReader, *, normalized: set[Fingerprint] | None = None) -> Fingerprint | None:
    home = ".dd-ai-devx-codex-home"
    try:
        if reader.lookup(reader.root, home) is None:
            return None
        parent = reader.open_directory((home,))
        try:
            if reader.lookup(parent, "auth.json") is None:
                return None
        finally:
            parent.close()
        entry = reader.read((home, "auth.json"), hash_limit=FINGERPRINT_LIMIT)
    except (OSError, ReaderError) as exc:
        raise CaptureError("guard_incomplete") from exc
    if entry.kind != "file" or entry.reason is not None or entry.size is None or entry.sha256 is None:
        raise CaptureError("guard_incomplete")
    if normalized is not None:
        if entry.content is None:
            raise CaptureError("guard_incomplete")
        normalized.update(_normalized_fingerprints(entry.content))
    return entry.size, entry.sha256


@dataclass
class CopyGuard:
    fingerprints: set[Fingerprint]
    write_targets: set[str]

    @classmethod
    def baseline(cls, codex_home: Path, agent_dir: Path) -> CopyGuard:
        fingerprints: set[Fingerprint] = set()
        for path in (codex_home / "auth.json", agent_dir / "auth.json"):
            fingerprint = operator_fingerprint(path, normalized=fingerprints)
            if fingerprint is not None:
                fingerprints.add(fingerprint)
        return cls(fingerprints, set())

    def refresh_codex(self, reader: WorkspaceReader) -> None:
        fingerprint = codex_fingerprint(reader, normalized=self.fingerprints)
        if fingerprint is not None:
            self.fingerprints.add(fingerprint)

    def matches(self, path: str, size: int | None, digest: str | None) -> bool:
        return path in self.write_targets or (
            size is not None and digest is not None and (size, digest) in self.fingerprints
        )

    def protect(
        self, record: dict, entry: Entry, *, old_fingerprint: Fingerprint | None = None, old_verified: bool = True
    ) -> str | None:
        if not old_verified:
            record["text_omitted"] = "changed_during_capture"
            return "changed_during_capture"
        if self.matches(record["path"], entry.size, entry.sha256) or old_fingerprint in self.fingerprints:
            record["text_omitted"] = "credential_copy"
            return "credential_copy"
        if record["change"] != "deleted" and entry.kind == "file":
            record.update(size=entry.size, sha256=entry.sha256, binary=entry.binary)
        return None

    def remember_write_target(self, reader: WorkspaceReader, workspace: Path, path: str) -> None:
        try:
            original = workspace
            parts = Path(path).parts
            leaf_is_link = False
            for index, part in enumerate(parts):
                original = original / part
                try:
                    info = os.lstat(original)
                except FileNotFoundError:
                    break
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    leaf_is_link = index == len(parts) - 1
                    try:
                        target_info = os.stat(original)
                    except FileNotFoundError as exc:
                        raise CaptureError("guard_incomplete") from exc
                    if index < len(parts) - 1 and not stat.S_ISDIR(target_info.st_mode):
                        raise CaptureError("guard_incomplete")
                elif stat.S_ISREG(info.st_mode) and index < len(parts) - 1:
                    break
            target = (workspace / path).resolve().relative_to(workspace.resolve())
            parent = reader.open_directory(())
            try:
                for part in target.parts[:-1]:
                    info = reader.lookup(parent, part)
                    if info is None:
                        return
                    if info.kind == "file":
                        child_file = reader.open_file_at(parent, part, info)
                        child_file.close()
                        return
                    child = reader.open_directory_at(parent, part, info)
                    parent.close()
                    parent = child
                info = reader.lookup(parent, target.parts[-1])
                if info is None:
                    return
                if info.kind == "directory":
                    if leaf_is_link:
                        raise CaptureError("guard_incomplete")
                    child = reader.open_directory_at(parent, target.parts[-1], info)
                    child.close()
                    return
            finally:
                parent.close()
            entry = reader.read(target.parts, hash_limit=FINGERPRINT_LIMIT)
        except (OSError, ValueError, ReaderError) as exc:
            raise CaptureError("guard_incomplete") from exc
        if entry.kind != "file" or entry.reason not in (None, "too_large"):
            raise CaptureError("guard_incomplete")
        if self.matches(target.as_posix(), entry.size, entry.sha256):
            self.write_targets.add(target.as_posix())


def _reserved_entry_length(entry: dict) -> int:
    longest = max(CAPTURE_TEXT_OMISSIONS, key=len)
    fallback = {key: value for key, value in entry.items() if key not in ("patch", "content", "text_omitted")}
    fallback["text_omitted"] = longest
    return max(len(json.dumps(entry, ensure_ascii=True)), len(json.dumps(fallback, ensure_ascii=True)))


class CaptureFill:
    def __init__(self, config: WorkdirCaptureConfig, mode: str, total_files: int):
        self.config = config
        self.output = capture_envelope(
            config,
            mode=mode,
            status="ok",
            reason=None,
            truncated=False,
            total_files=total_files,
            omitted_files=total_files,
        )
        self.entries: list[dict] = []
        self.output["files"] = self.entries
        self.reserved = capture_envelope_bound(config)

    def add(self, entry: dict) -> bool:
        size = _reserved_entry_length(entry) + (2 if self.entries else 0)
        if len(self.entries) >= self.config.max_files or self.reserved + size > self.config.max_bytes:
            self.output["truncated"] = True
            return False
        self.entries.append(entry)
        self.reserved += size
        self.output["omitted_files"] -= 1
        return True

    def text(self, index: int, key: str, text: str) -> None:
        entry = self.entries[index]
        candidate = {k: v for k, v in entry.items() if k != "text_omitted"}
        if len(json.dumps(text, ensure_ascii=True)) > self.config.max_file_bytes:
            entry["text_omitted"] = "too_large"
            self.output["truncated"] = True
            return
        candidate[key] = text
        extra = _reserved_entry_length(candidate) - _reserved_entry_length(entry)
        if self.reserved + extra > self.config.max_bytes:
            entry["text_omitted"] = "budget"
            self.output["truncated"] = True
        else:
            self.entries[index] = candidate
            self.reserved += extra

    def partial(self, reason: str) -> None:
        priority = ("changed_during_capture", "unreadable_paths", "timeout")
        old = self.output["reason"]
        if old is None or priority.index(reason) < priority.index(old):
            self.output["reason"] = reason
        self.output["status"] = "partial"


class ChildProtocol(asyncio.SubprocessProtocol):
    def __init__(self) -> None:
        self.transport: asyncio.SubprocessTransport | None = None
        self.buffer = bytearray()
        self.data_ready = asyncio.Event()
        self.writable = asyncio.Event()
        self.writable.set()
        self.exited = asyncio.get_running_loop().create_future()
        self.eof = False
        self.paused = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def pipe_data_received(self, fd: int, data: bytes) -> None:
        if fd != 1:
            return
        self.buffer.extend(data)
        self.data_ready.set()
        if len(self.buffer) > 256 * 1024 and not self.paused:
            assert self.transport is not None
            pipe = self.transport.get_pipe_transport(1)
            assert pipe is not None
            cast("asyncio.ReadTransport", pipe).pause_reading()
            self.paused = True

    def pipe_connection_lost(self, fd: int, exc: Exception | None) -> None:
        if fd == 1:
            self.eof = True
            self.data_ready.set()
        if fd == 0:
            self.writable.set()

    def process_exited(self) -> None:
        if not self.exited.done():
            self.exited.set_result(None)
        self.writable.set()

    def pause_writing(self) -> None:
        self.writable.clear()

    def resume_writing(self) -> None:
        self.writable.set()

    async def write(self, data: bytes) -> None:
        assert self.transport is not None
        pipe = self.transport.get_pipe_transport(0)
        if pipe is None:
            raise EOFError
        for offset in range(0, len(data), 65536):
            await self.writable.wait()
            if pipe.is_closing() or self.transport.get_returncode() is not None:
                raise EOFError
            cast("asyncio.WriteTransport", pipe).write(data[offset : offset + 65536])

    async def read_chunk(self) -> bytes:
        while not self.buffer:
            if self.eof:
                return b""
            self.data_ready.clear()
            await self.data_ready.wait()
        data = bytes(self.buffer[:65536])
        del self.buffer[: len(data)]
        if self.paused and len(self.buffer) < 128 * 1024:
            assert self.transport is not None
            pipe = self.transport.get_pipe_transport(1)
            if pipe is not None:
                cast("asyncio.ReadTransport", pipe).resume_reading()
            self.paused = False
        return data

    async def read_exactly(self, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            while not self.buffer:
                if self.eof:
                    raise EOFError
                self.data_ready.clear()
                await self.data_ready.wait()
            count = min(size - len(data), len(self.buffer), 65536)
            data.extend(self.buffer[:count])
            del self.buffer[:count]
            if self.paused and len(self.buffer) < 128 * 1024:
                assert self.transport is not None
                pipe = self.transport.get_pipe_transport(1)
                if pipe is not None:
                    cast("asyncio.ReadTransport", pipe).resume_reading()
                self.paused = False
        return bytes(data)


async def _stop_windows_child(transport: asyncio.SubprocessTransport, job: WindowsJob | None) -> None:
    terminated = False
    if job is not None:
        with contextlib.suppress(OSError):
            terminated = job.terminate()
    system_root = os.environ.get("SYSTEMROOT")
    try:
        if not terminated and system_root and transport.get_returncode() is None:
            executable = os.path.join(system_root, "System32", "taskkill.exe")
            process = None
            try:
                process = await asyncio.create_subprocess_exec(
                    executable,
                    "/PID",
                    str(transport.get_pid()),
                    "/T",
                    "/F",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                async with asyncio.timeout(CHILD_STOP_LIMIT_SECONDS):
                    await process.wait()
            except (TimeoutError, OSError):
                pass
            finally:
                if process is not None and process.returncode is None:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        process.kill()
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(CHILD_STOP_LIMIT_SECONDS):
                            await process.wait()
    finally:
        if transport.get_returncode() is None:
            with contextlib.suppress(ProcessLookupError):
                transport.kill()


async def stop_child(
    transport: asyncio.SubprocessTransport, protocol: ChildProtocol, job: WindowsJob | None = None
) -> None:
    try:
        stdin = transport.get_pipe_transport(0)
        if stdin is not None:
            with contextlib.suppress(OSError):
                stdin.close()
        if os.name == "nt":
            if job is not None or transport.get_returncode() is None:
                await _stop_windows_child(transport, job)
        elif transport.get_returncode() is None:
            try:
                os.killpg(transport.get_pid(), signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                logger.warning("Workspace capture child could not be signalled")
        try:
            async with asyncio.timeout(CHILD_STOP_LIMIT_SECONDS):
                while await protocol.read_chunk():
                    pass
                await protocol.exited
        except TimeoutError:
            logger.warning("Workspace capture child did not stop within the limit")
    finally:
        transport.close()
        if job is not None:
            job.close()


def patch_worker_environment(environ: Mapping[str, str], *, windows: bool) -> dict[str, str]:
    if not windows:
        return {}
    return {key: value for key, value in environ.items() if key.upper() in WINDOWS_REQUIRED_NAMES}


class PatchWorker:
    def __init__(
        self,
        cwd: str,
        *,
        script: str | None = None,
        hook: Callable[[], None] | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.cwd = cwd
        self.hook = hook
        self.clock = clock
        self.script = script or str(Path(__file__).with_name("patch_worker.py"))
        self.transport: asyncio.SubprocessTransport | None = None
        self.protocol: ChildProtocol | None = None
        self.last_pid: int | None = None
        self.job: WindowsJob | None = None

    async def _start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, protocol = await loop.subprocess_exec(
            ChildProtocol,
            sys.executable,
            "-I",
            self.script,
            cwd=self.cwd,
            env=patch_worker_environment(os.environ, windows=os.name == "nt"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        self.transport, self.protocol = transport, protocol
        self.last_pid = transport.get_pid()
        if os.name == "nt":
            self.job = WindowsJob.attach(self.last_pid, role="workspace capture child")

    async def request(
        self, old: bytes | None, new: bytes | None, path: str, limit: int, deadline: float
    ) -> tuple[str, str | None]:
        loop = asyncio.get_running_loop()
        if self.hook:
            self.hook()
        now = loop.time()
        remaining = deadline - (self.clock() if self.clock is not None else now)
        capture_deadline = now + remaining
        per_text = now + PATCH_TIME_LIMIT_SECONDS
        timeout_reason = "timeout" if capture_deadline <= per_text else "too_slow"
        try:
            async with asyncio.timeout_at(min(capture_deadline, per_text)):
                if self.transport is None:
                    await self._start()
                assert self.protocol is not None
                request = json.dumps(
                    {
                        "old": base64.b64encode(old).decode() if old is not None else None,
                        "new": base64.b64encode(new).decode() if new is not None else None,
                        "path": path,
                        "limit": limit,
                    }
                ).encode()
                await self.protocol.write(struct.pack("!I", len(request)) + request)
                header = await self.protocol.read_exactly(5)
                length = struct.unpack("!I", header[1:])[0]
                if length > 4 * limit:
                    raise ValueError("frame")
                data = await self.protocol.read_exactly(length)
                if header[:1] == b"P":
                    return "patch", data.decode("utf-8")
                if length == 0 and header[:1] in (b"E", b"L"):
                    return ("equal" if header[:1] == b"E" else "too_large"), None
                raise ValueError("reply")
        except TimeoutError:
            await self.stop()
            return timeout_reason, None
        except asyncio.CancelledError:
            await self.stop()
            raise
        except (EOFError, OSError, UnicodeError, ValueError):
            await self.stop()
            raise CaptureError("internal_error") from None

    async def stop(self) -> None:
        if self.transport is not None and self.protocol is not None:
            transport, protocol, job = self.transport, self.protocol, self.job
            self.transport = self.protocol = None
            self.job = None
            await stop_child(transport, protocol, job)

    async def close(self) -> None:
        if self.transport is None or self.protocol is None:
            return
        stdin = self.transport.get_pipe_transport(0)
        if stdin is not None:
            stdin.close()
        try:
            async with asyncio.timeout(1.0):
                await asyncio.shield(self.protocol.exited)
        except TimeoutError:
            await self.stop()
        except asyncio.CancelledError:
            await self.stop()
            raise
        else:
            self.transport.close()
            self.transport = self.protocol = None
            if self.job is not None:
                self.job.close()
                self.job = None


class FilesCapture:
    def __init__(
        self,
        root: Path,
        config: WorkdirCaptureConfig,
        guard: CopyGuard,
        exclusions: tuple[str, ...],
        *,
        platform: str = sys.platform,
        hook: Callable[[str, str], None] | None = None,
        clock: Callable[[], float] | None = None,
        prepare_guard: Callable[[WorkspaceReader], CopyGuard] | None = None,
    ):
        self.root = root
        self.config = config
        self.guard = guard
        self.platform = platform
        self.exclusions = tuple(match_form(p, platform=platform, precompose=True) for p in exclusions)
        self.hook = hook
        self.clock = clock or time.monotonic
        self.prepare_guard = prepare_guard
        self.reader: WorkspaceReader | None = None
        self.baseline_entries: dict[str, Entry] = {}
        self.budget_dropped: set[str] = set()
        self.error: str | None = None

    async def __aenter__(self) -> FilesCapture:
        await self.baseline()
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.close()

    def _name(self, name: str) -> str:
        return match_form(name, platform=self.platform, precompose=True)

    @staticmethod
    def _same_entry(old: Entry, new: Entry) -> bool:
        if old.kind != new.kind:
            return False
        if old.kind != "file":
            return (old.inode, old.mtime_ns) == (new.inode, new.mtime_ns)
        if old.sha256 is None or new.sha256 is None:
            return (old.size, old.mtime_ns) == (new.size, new.mtime_ns)
        return (old.size, old.sha256) == (new.size, new.sha256)

    async def _walk(
        self, *, retain_content: bool = True, deadline: float | None = None
    ) -> tuple[dict[str, Entry], dict[str, str]]:
        assert self.reader is not None
        reader = self.reader
        found: dict[str, Entry] = {}
        refused: dict[str, str] = {}
        retained: list[tuple[bytes, str]] = []
        retained_bytes = 0
        retention_limit = self.config.max_bytes + 2 * TEXT_INPUT_LIMIT
        self.budget_dropped.clear()

        async def visit(directory: Directory, prefix: str) -> None:
            nonlocal retained_bytes
            try:
                listed_entries = sorted(reader.listing(directory), key=lambda item: os.fsencode(item.name))
            except ReaderError as exc:
                refused[self._name(prefix)] = exc.reason
                return
            for listed in listed_entries:
                native = listed.name
                if deadline is not None and self.clock() >= deadline:
                    raise CaptureError("timeout")
                path = f"{prefix}/{native}" if prefix else native
                display = self._name(path)
                if excluded(display, self.exclusions, files_mode=True):
                    await asyncio.sleep(0)
                    continue
                try:
                    info = reader.stat_listed(directory, listed)
                    if info.kind == "directory":
                        child = reader.open_directory_at(directory, native, info)
                        try:
                            await visit(child, path)
                        finally:
                            child.close()
                    else:
                        entry = reader.read_stat(directory, native, info)
                        if entry.reason in ("changed_during_capture", "unreadable"):
                            refused[display] = entry.reason
                        else:
                            old = self.baseline_entries.get(display)
                            if (
                                not retain_content
                                or (old is not None and self._same_entry(old, entry))
                                or (entry.content is not None and len(entry.content) > self.config.max_file_bytes)
                            ):
                                entry = replace(entry, content=None)
                            found[display] = entry
                            if entry.content is not None:
                                try:
                                    key = display.encode("utf-8")
                                except UnicodeEncodeError:
                                    found[display] = replace(entry, content=None)
                                else:
                                    bisect.insort(retained, (key, display))
                                    retained_bytes += len(entry.content)
                                    while len(retained) > self.config.max_files or retained_bytes > retention_limit:
                                        _, dropped = retained.pop()
                                        dropped_content = found[dropped].content
                                        assert dropped_content is not None
                                        retained_bytes -= len(dropped_content)
                                        found[dropped] = replace(found[dropped], content=None)
                                        self.budget_dropped.add(dropped)
                except ReaderError as exc:
                    refused[display] = exc.reason
                await asyncio.sleep(0)
            if deadline is not None and self.clock() >= deadline:
                raise CaptureError("timeout")

        await visit(reader.root, "")
        return found, refused

    async def baseline(self) -> None:
        if not capture_supported():
            self.error = "unsafe_platform"
            return
        try:
            self.reader = WorkspaceReader(self.root, hook=self.hook)
            self.reader.check_root()
            if self.prepare_guard is not None:
                self.guard = self.prepare_guard(self.reader)
            self.guard.write_targets = {self._name(path) for path in self.guard.write_targets}
            entries, refused = await self._walk(retain_content=False)
            if refused:
                raise CaptureError("baseline_failed")
            self.baseline_entries = entries
        except ReaderError as exc:
            self.error = exc.reason
        except CaptureError as exc:
            self.error = exc.reason

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def _error(self, reason: str) -> dict:
        result = capture_envelope(
            self.config, mode="files", status="error", reason=reason, truncated=False, total_files=0, omitted_files=0
        )
        result["files"] = []
        return result

    async def capture(self) -> dict:
        if self.error:
            return self._error(self.error)
        if self.reader is None:
            return self._error("baseline_failed")
        deadline = self.clock() + CAPTURE_TIME_LIMIT_SECONDS
        try:
            self.reader.check_root()
            self.guard.refresh_codex(self.reader)
            if self.clock() >= deadline:
                raise CaptureError("timeout")
            current, refused = await self._walk(deadline=deadline)
        except ReaderError as exc:
            return self._error(exc.reason)
        except CaptureError as exc:
            return self._error(exc.reason)

        def hidden(name: str) -> bool:
            return any(not path or name == path or name.startswith(path + "/") for path in refused)

        changes: list[tuple[str, str, Entry | None]] = []
        for name in self.baseline_entries.keys() | current.keys():
            if hidden(name):
                continue
            old = self.baseline_entries.get(name)
            new = current.get(name)
            if old is None:
                change = "added"
            elif new is None:
                change = "deleted"
            elif old.kind != new.kind:
                change = "type_changed"
            elif self._same_entry(old, new):
                continue
            else:
                change = "modified"
            changes.append((name, change, new if new is not None else old))
        changes.sort(key=lambda item: os.fsencode(item[0]))
        fill = CaptureFill(self.config, "files", len(changes) + len(refused))
        pending: list[tuple[int, str]] = []
        for reason in refused.values():
            fill.partial("unreadable_paths" if reason == "unreadable" else "changed_during_capture")
        for path, change, entry in changes:
            assert entry is not None
            try:
                path.encode("utf-8")
            except UnicodeEncodeError:
                continue
            record = {"path": path, "change": change, "kind": entry.kind, "size": None, "sha256": None, "binary": None}
            text: str | None = None
            if self.hook:
                self.hook("before_guard", path)
            if self.clock() >= deadline:
                record["text_omitted"] = "timeout"
                fill.partial("timeout")
                fill.output["truncated"] = True
            elif self.guard.protect(record, entry) is None:
                if change == "deleted":
                    record["text_omitted"] = "deleted"
                elif entry.kind != "file" or change == "type_changed":
                    record["text_omitted"] = "not_a_file"
                else:
                    text, reason = text_input(entry.content, path=path)
                    if path in self.budget_dropped:
                        reason = "budget"
                        fill.output["truncated"] = True
                    if entry.binary:
                        reason = "binary"
                    if reason is not None:
                        record["text_omitted"] = reason
                        if reason == "too_large":
                            fill.output["truncated"] = True
            if not fill.add(record):
                break
            if text is not None and "text_omitted" not in record:
                pending.append((len(fill.entries) - 1, text))
            await asyncio.sleep(0)
        for index, text in pending:
            if self.hook:
                self.hook("before_text", fill.entries[index]["path"])
            if self.clock() >= deadline:
                fill.entries[index]["text_omitted"] = "timeout"
                fill.partial("timeout")
                fill.output["truncated"] = True
            else:
                fill.text(index, "content", text)
            await asyncio.sleep(0)
        return fill.output


@dataclass
class PrivateStorage:
    path: str
    parent_fd: int
    fd: int
    name: str

    def close(self) -> None:
        try:
            os.close(self.fd)
            shutil.rmtree(self.name, dir_fd=self.parent_fd)
        finally:
            os.close(self.parent_fd)


def prepare_private_storage(
    workspace: str | Path, cache_root: str | Path, *, hook: Callable[[], None] | None = None
) -> PrivateStorage | nt_storage.NtPrivateStorage:
    if sys.platform == "win32":
        xdg = os.environ.get("XDG_CACHE_HOME", "")
        local = os.environ.get("LOCALAPPDATA", "")
        base = xdg if os.path.isabs(xdg) else local if os.path.isabs(local) else str(Path.home() / "AppData" / "Local")
        try:
            return nt_storage.prepare(base, refused_storage_roots(workspace, cache_root), _inside, hook)
        except (nt_storage.StorageError, nt.NtError, OSError) as exc:
            raise CaptureError("unsafe_storage") from exc
    xdg = os.environ.get("XDG_CACHE_HOME", "")
    if os.path.isabs(xdg):
        base = xdg
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Caches")
    else:
        base = str(Path.home() / ".cache")
    base = os.path.realpath(base)
    parent = os.path.join(base, "airedale")
    refused = refused_storage_roots(workspace, cache_root)
    if _inside(base, refused) or _inside(os.path.realpath(parent), refused):
        raise CaptureError("unsafe_storage")
    if hook:
        hook()
    parent_fd = -1
    name = ""
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            os.mkdir(parent, 0o700)
        parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.fstat(parent_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise CaptureError("unsafe_storage")
        actual = os.stat(parent, follow_symlinks=False)
        if os.path.realpath(parent) != parent or (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
            raise CaptureError("unsafe_storage")
        for _ in range(10):
            name = "capture-" + secrets.token_hex(16)
            try:
                os.mkdir(name, 0o700, dir_fd=parent_fd)
                break
            except FileExistsError:
                name = ""
        if not name:
            raise CaptureError("unsafe_storage")
        path = os.path.join(parent, name)
        if _inside(os.path.realpath(path), refused) or os.path.realpath(path) != path:
            raise CaptureError("unsafe_storage")
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd)
        return PrivateStorage(path, parent_fd, fd, name)
    except (OSError, CaptureError) as exc:
        if parent_fd >= 0:
            if name:
                with contextlib.suppress(OSError):
                    shutil.rmtree(name, dir_fd=parent_fd)
            os.close(parent_fd)
        raise CaptureError("unsafe_storage") from exc


async def run_git_process(
    executable: str,
    arguments: tuple[str, ...],
    *,
    cwd: str,
    env: dict[str, str],
    deadline: float | None = None,
    input_data: bytes = b"",
    consume: Callable[[ChildProtocol], Awaitable[bytes]] | None = None,
) -> tuple[int, bytes]:
    loop = asyncio.get_running_loop()
    transport: asyncio.SubprocessTransport | None = None
    protocol: ChildProtocol | None = None
    writer: asyncio.Task[None] | None = None
    job: WindowsJob | None = None

    async def feed(child: ChildProtocol, process: asyncio.SubprocessTransport) -> None:
        try:
            if input_data:
                await child.write(input_data)
        finally:
            pipe = process.get_pipe_transport(0)
            if pipe is not None:
                pipe.close()

    async def collect(child: ChildProtocol) -> bytes:
        output = bytearray()
        while chunk := await child.read_chunk():
            output.extend(chunk)
            if len(output) > 1024 * 1024:
                raise CaptureError("git_failed")
        return bytes(output)

    try:
        async with asyncio.timeout_at(deadline):
            transport, protocol = await loop.subprocess_exec(
                ChildProtocol,
                executable,
                *arguments,
                cwd=cwd,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            if os.name == "nt":
                job = WindowsJob.attach(transport.get_pid(), role="workspace capture child")
            writer = asyncio.create_task(feed(protocol, transport))
            output = await (consume or collect)(protocol)
            await writer
            await asyncio.shield(protocol.exited)
            code = transport.get_returncode()
            if code is None:
                raise CaptureError("git_failed")
            return code, output
    except BaseException as exc:
        if writer is not None:
            if not writer.done():
                writer.cancel()
            with contextlib.suppress(asyncio.CancelledError, OSError, EOFError):
                await writer
        if transport is not None and protocol is not None:
            await stop_child(transport, protocol, job)
            transport = None
            job = None
        if isinstance(exc, TimeoutError):
            raise CaptureError("timeout") from None
        if isinstance(exc, (OSError, EOFError)):
            raise CaptureError("git_failed") from None
        raise
    finally:
        if transport is not None:
            transport.close()
        if job is not None:
            job.close()


_CONVERSION_ATTRIBUTES = ("text", "eol", "crlf", "working-tree-encoding", "ident", "filter")
_ATTRIBUTE_PROBE = "airedale-attribute-probe"

_SNAPSHOT_KEYS = (
    "core.autocrlf",
    "core.eol",
    "core.filemode",
    "core.symlinks",
    "core.ignorecase",
    "core.precomposeunicode",
    "core.repositoryformatversion",
    "extensions.objectformat",
)


def _private_write(fd: int, name: str, data: bytes) -> None:
    if sys.platform == "win32":
        try:
            nt_storage.write_file(fd, name, data)
        except (nt_storage.StorageError, nt.NtError, OSError) as exc:
            raise CaptureError("unsafe_storage") from exc
        return
    file_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
    with os.fdopen(file_fd, "wb") as file:
        file.write(data)


def _config_line(key: str, value: str) -> bytes:
    section, variable = key.split(".", 1)
    if any(ord(char) < 32 and char not in "\n\t\b" for char in value) or "\x7f" in value:
        raise CaptureError("git_unsafe")
    escaped = (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t").replace("\b", "\\b")
    )
    return f'[{section}]\n\t{variable} = "{escaped}"\n'.encode()


class PrivateGitDirectory:
    def __init__(
        self,
        workspace: Path,
        storage: PrivateStorage | nt_storage.NtPrivateStorage,
        executable: str,
        hook: Callable[[tuple[str, ...]], None] | None = None,
    ):
        self.workspace = workspace
        self.storage = storage
        self.executable = executable
        self.hook = hook
        self.objects = ""
        self.tree = ""
        self.snapshot: dict[str, str] = {}
        self.failure: str | None = None
        self.deadline_check: Callable[[], bool] | None = None
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    @classmethod
    async def create(
        cls,
        workspace: Path,
        cache_root: Path,
        *,
        executable: str | None = None,
        hook: Callable[[tuple[str, ...]], None] | None = None,
    ) -> PrivateGitDirectory:
        storage = prepare_private_storage(workspace, cache_root)
        try:
            git = executable or shutil.which("git")
            if not git:
                raise CaptureError("git_failed")
            private = cls(workspace, storage, os.path.abspath(git), hook)
            await private._preflight()
            private._make_layout()
            await private._check_attributes()
            return private
        except BaseException:
            storage.close()
            raise

    async def _command(
        self,
        args: tuple[str, ...],
        *,
        env: dict[str, str],
        deadline: float | None = None,
        input_data: bytes = b"",
        consume: Callable[[ChildProtocol], Awaitable[bytes]] | None = None,
    ) -> tuple[int, bytes]:
        if self.hook:
            self.hook(args)
        if deadline is not None and self.deadline_check is not None and self.deadline_check():
            raise CaptureError("timeout")
        return await run_git_process(
            self.executable,
            args,
            cwd=str(self.workspace),
            env=env,
            deadline=deadline,
            input_data=input_data,
            consume=consume,
        )

    async def _preflight(self) -> None:
        code, output = await self._command(("--version",), env=self.env)
        match = re.match(rb"git version (\d+)\.(\d+)(?:\.|\s|$)", output)
        if code != 0 or match is None or (int(match[1]), int(match[2])) < (2, 32):
            raise CaptureError("git_unsafe")
        for args, field in (
            (("rev-parse", "--path-format=absolute", "--git-path", "objects"), "objects"),
            (("rev-parse", "HEAD^{tree}"), "tree"),
        ):
            code, output = await self._command(args, env=self.env)
            if code != 0:
                raise CaptureError("git_failed")
            try:
                value = output.removesuffix(b"\n").decode("utf-8")
            except UnicodeDecodeError:
                raise CaptureError("git_failed") from None
            if not value:
                raise CaptureError("git_failed")
            setattr(self, field, value)
        for key in _SNAPSHOT_KEYS:
            code, output = await self._command(("config", "--get", key), env=self.env)
            if code == 1:
                continue
            if code != 0:
                raise CaptureError("git_failed")
            try:
                self.snapshot[key] = output.removesuffix(b"\n").decode("utf-8")
            except UnicodeDecodeError:
                raise CaptureError("git_unsafe") from None

    def _make_layout(self) -> None:
        if sys.platform == "win32":
            self._make_layout_windows()
            return
        fd = self.storage.fd
        os.mkdir("git", 0o700, dir_fd=fd)
        os.mkdir("hooks", 0o700, dir_fd=fd)
        git_fd = os.open("git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        try:
            os.mkdir("objects", 0o700, dir_fd=git_fd)
            os.mkdir("refs", 0o700, dir_fd=git_fd)
            os.mkdir("info", 0o700, dir_fd=git_fd)
            info_fd = os.open("info", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=git_fd)
            try:
                _private_write(info_fd, "attributes", b"* -text -eol -crlf -working-tree-encoding -ident -filter\n")
            finally:
                os.close(info_fd)
            _private_write(git_fd, "HEAD", b"ref: refs/heads/capture\n")
            base = self.storage.path
            self.snapshot.update(
                {
                    "core.fsmonitor": "false",
                    "core.hookspath": f"{base}/hooks",
                    "core.excludesfile": f"{base}/excludes",
                    "core.attributesfile": f"{base}/attributes",
                    "core.splitindex": "false",
                    "core.untrackedcache": "false",
                    "gc.auto": "0",
                    "advice.addembeddedrepo": "false",
                }
            )
            _private_write(git_fd, "config", b"".join(_config_line(k, v) for k, v in self.snapshot.items()))
        finally:
            os.close(git_fd)
        for name in ("global.gitconfig", "excludes", "attributes"):
            _private_write(fd, name, b"")

    def _make_layout_windows(self) -> None:
        fd = self.storage.fd
        try:
            git_fd = nt_storage.create_directory(fd, "git")
            try:
                hooks = nt_storage.create_directory(fd, "hooks")
                nt.close_handle(hooks)
                for name in ("objects", "refs"):
                    child = nt_storage.create_directory(git_fd, name)
                    nt.close_handle(child)
                info = nt_storage.create_directory(git_fd, "info")
                try:
                    _private_write(info, "attributes", b"* -text -eol -crlf -working-tree-encoding -ident -filter\n")
                finally:
                    nt.close_handle(info)
                _private_write(git_fd, "HEAD", b"ref: refs/heads/capture\n")
                base = self.storage.path
                self.snapshot.update(
                    {
                        "core.fsmonitor": "false",
                        "core.hookspath": f"{base}/hooks",
                        "core.excludesfile": f"{base}/excludes",
                        "core.attributesfile": f"{base}/attributes",
                        "core.splitindex": "false",
                        "core.untrackedcache": "false",
                        "core.longpaths": "true",
                        "gc.auto": "0",
                        "advice.addembeddedrepo": "false",
                    }
                )
                _private_write(git_fd, "config", b"".join(_config_line(k, v) for k, v in self.snapshot.items()))
            finally:
                nt.close_handle(git_fd)
            for name in ("global.gitconfig", "excludes", "attributes"):
                _private_write(fd, name, b"")
        except (nt_storage.StorageError, nt.NtError, OSError) as exc:
            raise CaptureError("unsafe_storage") from exc

    async def _check_attributes(self) -> None:
        try:
            result = await self.command(("check-attr", "-z", *_CONVERSION_ATTRIBUTES, "--", _ATTRIBUTE_PROBE))
            expected = b"".join(
                _ATTRIBUTE_PROBE.encode() + b"\0" + name.encode() + b"\0unset\0" for name in _CONVERSION_ATTRIBUTES
            )
            if result != expected:
                raise CaptureError("git_unsafe")
        except CaptureError as exc:
            self.failure = "git_unsafe"
            raise CaptureError("git_unsafe") from exc

    def private_environment(self, index: str) -> dict[str, str]:
        base = self.storage.path
        alternate = (
            '"'
            + "".join(
                f"\\{byte:03o}" if byte < 32 or byte >= 127 else f"\\{chr(byte)}" if byte in (34, 92) else chr(byte)
                for byte in os.fsencode(self.objects)
            )
            + '"'
        )
        return {
            **self.env,
            "GIT_DIR": f"{base}/git",
            "GIT_WORK_TREE": str(self.workspace),
            "GIT_INDEX_FILE": f"{base}/{index}",
            "GIT_OBJECT_DIRECTORY": f"{base}/git/objects",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": alternate,
            "GIT_CONFIG_GLOBAL": f"{base}/global.gitconfig",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "GIT_TERMINAL_PROMPT": "0",
        }

    async def command(
        self,
        args: tuple[str, ...],
        *,
        index: str = "baseline.index",
        deadline: float | None = None,
        input_data: bytes = b"",
        consume: Callable[[ChildProtocol], Awaitable[bytes]] | None = None,
    ) -> bytes:
        if self.failure is not None:
            raise CaptureError(self.failure)
        try:
            return await self._checked_command(
                args, index=index, deadline=deadline, input_data=input_data, consume=consume
            )
        except CaptureError as exc:
            self.failure = exc.reason
            raise

    async def _checked_command(
        self,
        args: tuple[str, ...],
        *,
        index: str,
        deadline: float | None,
        input_data: bytes,
        consume: Callable[[ChildProtocol], Awaitable[bytes]] | None,
    ) -> bytes:
        env = self.private_environment(index)
        try:
            objects_info = os.lstat(self.objects)
        except OSError as exc:
            raise CaptureError("git_failed") from exc
        if not stat.S_ISDIR(objects_info.st_mode) or getattr(objects_info, "st_file_attributes", 0) & 0x400:
            raise CaptureError("git_failed")
        code, result = await self._command(
            ("--no-pager", "config", "--list", "--show-scope", "-z"), env=env, deadline=deadline
        )
        expected = sorted(("local", key, value) for key, value in self.snapshot.items())
        try:
            fields = result.split(b"\0")
            if fields[-1] != b"":
                raise ValueError
            entries = []
            for i in range(0, len(fields) - 1, 2):
                key, value = fields[i + 1].split(b"\n", 1)
                entries.append((fields[i].decode("utf-8"), key.decode("utf-8"), value.decode("utf-8")))
        except (IndexError, ValueError, UnicodeDecodeError):
            raise CaptureError("git_unsafe") from None
        if code != 0 or sorted(entries) != expected:
            raise CaptureError("git_unsafe")
        code, result = await self._command(
            ("--no-pager", *args), env=env, deadline=deadline, input_data=input_data, consume=consume
        )
        if code != 0:
            raise CaptureError("git_failed")
        return result

    def close(self) -> None:
        self.storage.close()


async def consume_nul(child: ChildProtocol, accept: Callable[[bytes], None]) -> bytes:
    buffer = bytearray()
    while chunk := await child.read_chunk():
        buffer.extend(chunk)
        while (end := buffer.find(b"\0")) >= 0:
            record = bytes(buffer[:end])
            del buffer[: end + 1]
            accept(record)
        if len(buffer) > 1024 * 1024:
            raise CaptureError("git_failed")
    if buffer:
        raise CaptureError("git_failed")
    return b""


def _copy_private_index(storage: PrivateStorage | nt_storage.NtPrivateStorage) -> None:
    if sys.platform == "win32":
        if not isinstance(storage, nt_storage.NtPrivateStorage):
            raise CaptureError("unsafe_storage")
        try:
            nt_storage.copy_index(storage)
        except (nt_storage.StorageError, nt.NtError, ReaderError, OSError) as exc:
            raise CaptureError("git_failed") from exc
        return
    fd = storage.fd
    with contextlib.suppress(FileNotFoundError):
        os.unlink("capture.index", dir_fd=fd)
    source = os.open("baseline.index", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
    try:
        target = os.open(
            "capture.index", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd
        )
        try:
            while chunk := os.read(source, 65536):
                offset = 0
                while offset < len(chunk):
                    offset += os.write(target, chunk[offset:])
            # Git uses the index timestamp to detect same-second changes with unchanged stats.
            source_info = os.fstat(source)
            os.utime(target, ns=(source_info.st_atime_ns, source_info.st_mtime_ns))
        finally:
            os.close(target)
    finally:
        os.close(source)


@dataclass(frozen=True)
class GitRecord:
    path: str
    native: str
    status: str
    mode: str | None = None
    oid: str | None = None
    nested: bool = False


def _parse_diff_header(header: bytes, statuses: tuple[bytes, ...]) -> tuple[str, str, str, str, str]:
    try:
        old_mode, new_mode, old_oid, new_oid, status = header.removeprefix(b":").split(b" ")
        if not header.startswith(b":") or status not in statuses:
            raise ValueError
        if not re.fullmatch(rb"[0-7]{6}", old_mode) or not re.fullmatch(rb"[0-7]{6}", new_mode):
            raise ValueError
        if not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", old_oid):
            raise ValueError
        if not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", new_oid):
            raise ValueError
        return (
            old_mode.decode("ascii"),
            new_mode.decode("ascii"),
            old_oid.decode("ascii"),
            new_oid.decode("ascii"),
            status.decode("ascii"),
        )
    except ValueError:
        raise CaptureError("git_failed") from None


def check_baseline_provenance(reader: WorkspaceReader, records: Iterable[GitRecord]) -> None:
    for record in records:
        if record.status not in ("A", "M", "T") or record.mode not in ("100644", "100755"):
            continue
        if record.oid is None or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", record.oid):
            raise CaptureError("git_unsafe")
        parts = tuple(record.native.split("/"))
        if any(part in ("", ".", "..") for part in parts):
            raise CaptureError("git_unsafe")
        try:
            actual = reader.git_blob_id(parts, "sha1" if len(record.oid) == 40 else "sha256")
        except (ReaderError, OSError) as exc:
            raise CaptureError("git_unsafe") from exc
        if actual != record.oid:
            raise CaptureError("git_unsafe")


@dataclass(frozen=True)
class OldBlob:
    size: int | None
    data: bytes | None
    verified: bool
    fingerprint: Fingerprint | None = None
    budget_dropped: bool = False


class GitCapture:
    def __init__(
        self,
        root: Path,
        cache_root: Path,
        config: WorkdirCaptureConfig,
        guard: CopyGuard,
        exclusions: tuple[str, ...],
        *,
        platform: str = sys.platform,
        hook: Callable[[str, str], None] | None = None,
        command_hook: Callable[[tuple[str, ...]], None] | None = None,
        clock: Callable[[], float] | None = None,
        prepare_guard: Callable[[WorkspaceReader], CopyGuard] | None = None,
    ):
        self.root = root
        self.cache_root = cache_root
        self.config = config
        self.guard = guard
        self.exclusions = exclusions
        self.platform = platform
        self.hook = hook
        self.command_hook = command_hook
        self.clock = clock or time.monotonic
        self.prepare_guard = prepare_guard
        self.reader: WorkspaceReader | None = None
        self.private: PrivateGitDirectory | None = None
        self.precompose = False
        self.kept_count = 0
        self.error: str | None = None

    async def __aenter__(self) -> GitCapture:
        await self.baseline()
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.close()

    def _name(self, name: str) -> str:
        return match_form(name, platform=self.platform, precompose=self.precompose)

    def _exclusions(self) -> tuple[str, ...]:
        return tuple(self._name(path) for path in self.exclusions)

    def _loop_deadline(self, deadline: float) -> float:
        return asyncio.get_running_loop().time() + max(0.0, deadline - self.clock())

    def _inventory_item(self, raw: bytes) -> tuple[bytes, bytes]:
        try:
            header, path = raw.split(b"\t", 1)
            mode, oid, stage = header.split(b" ")
            if stage != b"0" or not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                raise ValueError
            if not path:
                raise ValueError
            return mode, path
        except ValueError:
            raise CaptureError("git_failed") from None

    async def baseline(self) -> None:
        if not capture_supported():
            self.error = "unsafe_platform"
            return
        try:
            self.reader = WorkspaceReader(self.root, hook=self.hook)
            self.reader.check_root()
            if self.prepare_guard is not None:
                self.guard = self.prepare_guard(self.reader)
            self.private = await PrivateGitDirectory.create(self.root, self.cache_root, hook=self.command_hook)
            private = self.private
            self.precompose = private.snapshot.get("core.precomposeunicode", "false").lower() in (
                "1",
                "yes",
                "on",
                "true",
            )
            self.guard.write_targets = {self._name(path) for path in self.guard.write_targets}
            await private.command(("read-tree", private.tree))
            special: list[bytes] = []

            def inventory(raw: bytes) -> None:
                mode, path = self._inventory_item(raw)
                name = path.decode("utf-8", "surrogateescape")
                if mode == b"160000" or (self._name(name) != name and excluded(self._name(name), self._exclusions())):
                    special.append(path)

            await private.command(("ls-files", "-s", "-z"), consume=lambda child: consume_nul(child, inventory))
            specs = [
                b".",
                *(
                    os.fsencode(p)
                    for p in pathspec_entries(self.exclusions, platform=self.platform, precompose=self.precompose)
                ),
                *(b":(exclude,literal)" + path for path in special),
            ]
            _private_write(private.storage.fd, "pathspecs", b"\0".join(specs) + b"\0")
            await private.command(
                ("add", "-A", f"--pathspec-from-file={private.storage.path}/pathspecs", "--pathspec-file-nul")
            )

            def count(raw: bytes) -> None:
                mode, path = self._inventory_item(raw)
                name = path.decode("utf-8", "surrogateescape")
                if mode != b"160000" and not excluded(self._name(name), self._exclusions()):
                    self.kept_count += 1

            await private.command(("ls-files", "-s", "-z"), consume=lambda child: consume_nul(child, count))
            if os.name == "nt":
                await self._check_baseline_provenance()
        except ReaderError as exc:
            self.error = exc.reason
        except CaptureError as exc:
            self.error = exc.reason
            if os.name == "nt" and exc.reason == "git_unsafe" and self.private is not None:
                try:
                    self.private.close()
                except (nt.NtError, nt_storage.StorageError, OSError):
                    logger.warning("Workspace capture private storage could not be removed")
                self.private = None
        except OSError:
            self.error = "baseline_failed"

    async def _check_baseline_provenance(self) -> None:
        assert self.private is not None and self.reader is not None
        reader = self.reader
        header: bytes | None = None

        def check(raw: bytes) -> None:
            nonlocal header
            if header is None:
                header = raw
                return
            _, new_mode, _, new_oid, status = _parse_diff_header(header, (b"A", b"M", b"D", b"T"))
            native = raw.decode("utf-8", "surrogateescape")
            check_baseline_provenance(reader, [GitRecord(native, native, status, new_mode, new_oid)])
            header = None

        await self.private.command(
            ("diff-index", "--cached", "-z", "--no-renames", "--ignore-submodules=all", self.private.tree, "--"),
            consume=lambda child: consume_nul(child, check),
        )
        if header is not None:
            raise CaptureError("git_failed")

    async def _list_changes(self, deadline: float) -> tuple[list[GitRecord], int]:
        assert self.private is not None
        private = self.private
        _copy_private_index(private.storage)
        if self.kept_count:
            await private.command(
                ("add", "--refresh", f"--pathspec-from-file={private.storage.path}/pathspecs", "--pathspec-file-nul"),
                index="capture.index",
                deadline=self._loop_deadline(deadline),
            )
        selected: list[tuple[bytes, int, GitRecord]] = []
        total = 0
        sequence = 0

        def add(raw_path: bytes, status: str, mode: str | None = None, oid: str | None = None) -> None:
            nonlocal total, sequence
            if self.clock() >= deadline:
                raise CaptureError("timeout")
            nested = status == "A" and raw_path.endswith(b"/")
            native_bytes = raw_path[:-1] if nested else raw_path
            native = native_bytes.decode("utf-8", "surrogateescape")
            path = self._name(native)
            if excluded(path, self._exclusions()):
                return
            total += 1
            try:
                key = path.encode("utf-8")
            except UnicodeEncodeError:
                return
            if not native or any(part in ("", ".", "..") for part in native.split("/")):
                raise CaptureError("git_failed")
            record = GitRecord(path, native, status, mode, oid, nested)
            bisect.insort(selected, (key, sequence, record))
            sequence += 1
            if len(selected) > self.config.max_files:
                selected.pop()

        header: bytes | None = None

        def tracked(raw: bytes) -> None:
            nonlocal header
            if header is None:
                header = raw
                return
            try:
                old_mode, _, old_oid, _, status = _parse_diff_header(header, (b"M", b"D", b"T"))
                add(raw, status, old_mode, old_oid)
            finally:
                header = None

        specs = pathspec_entries(self.exclusions, platform=self.platform, precompose=self.precompose)
        await private.command(
            ("diff-files", "-z", "--no-renames", "--ignore-submodules=all", "--", ".", *specs),
            index="capture.index",
            deadline=self._loop_deadline(deadline),
            consume=lambda child: consume_nul(child, tracked),
        )
        if header is not None:
            raise CaptureError("git_failed")
        await private.command(
            ("ls-files", "-z", "--others", "--exclude-standard", "--", ".", *specs),
            index="capture.index",
            deadline=self._loop_deadline(deadline),
            consume=lambda child: consume_nul(child, lambda path: add(path, "A")),
        )
        if self.clock() >= deadline:
            raise CaptureError("timeout")
        return [entry for _, _, entry in selected], total

    async def _old_blobs(self, records: list[GitRecord], deadline: float) -> dict[str, OldBlob]:
        assert self.private is not None
        private = self.private
        ids = list(dict.fromkeys(record.oid for record in records if record.oid and self._old_kind(record) == "file"))
        if not ids:
            return {}
        request = b"".join(oid.encode("ascii") + b"\n" for oid in ids)
        output = await private.command(
            ("cat-file", "--batch-check"),
            index="capture.index",
            deadline=self._loop_deadline(deadline),
            input_data=request,
        )
        lines = output.splitlines()
        if len(lines) != len(ids):
            raise CaptureError("git_failed")
        blobs: dict[str, OldBlob] = {}
        reads: list[tuple[str, int]] = []
        fingerprint_sizes = {size for size, _ in self.guard.fingerprints}
        for oid, line in zip(ids, lines, strict=True):
            oid_bytes = oid.encode("ascii")
            if line == oid_bytes + b" missing":
                blobs[oid] = OldBlob(None, None, False)
                continue
            fields = line.split(b" ")
            if len(fields) != 3 or fields[0] != oid_bytes or fields[1] != b"blob" or not fields[2].isdigit():
                raise CaptureError("git_failed")
            if len(fields[2]) > 20:
                raise CaptureError("git_failed")
            size = int(fields[2])
            blobs[oid] = OldBlob(size, None, True)
            if size <= TEXT_INPUT_LIMIT or size in fingerprint_sizes:
                reads.append((oid, size))
        if not reads:
            return blobs

        async def line_from(child: ChildProtocol) -> bytes:
            result = bytearray()
            for _ in range(256):
                byte = await child.read_exactly(1)
                if byte == b"\n":
                    return bytes(result)
                result.extend(byte)
            raise CaptureError("git_failed")

        async def consume(child: ChildProtocol) -> bytes:
            retained_bytes = 0
            retention_limit = self.config.max_bytes + 2 * TEXT_INPUT_LIMIT
            try:
                for oid, size in reads:
                    header = await line_from(child)
                    if header == oid.encode("ascii") + b" missing":
                        blobs[oid] = OldBlob(None, None, False)
                        continue
                    if header != f"{oid} blob {size}".encode("ascii"):
                        raise CaptureError("git_failed")
                    data = await child.read_exactly(size)
                    if await child.read_exactly(1) != b"\n":
                        raise CaptureError("git_failed")
                    algorithm = "sha256" if len(oid) == 64 else "sha1"
                    digest = hashlib.new(algorithm, f"blob {size}\0".encode("ascii") + data).hexdigest()
                    verified = digest == oid
                    fingerprint = (size, hashlib.sha256(data).hexdigest()) if verified else None
                    budget_dropped = verified and retained_bytes + size > retention_limit
                    if verified and not budget_dropped:
                        retained_bytes += size
                    blobs[oid] = OldBlob(
                        size, data if verified and not budget_dropped else None, verified, fingerprint, budget_dropped
                    )
                if await child.read_chunk():
                    raise CaptureError("git_failed")
                return b""
            except EOFError:
                raise CaptureError("git_failed") from None

        await private.command(
            ("cat-file", "--batch"),
            index="capture.index",
            deadline=self._loop_deadline(deadline),
            input_data=b"".join(oid.encode("ascii") + b"\n" for oid, _ in reads),
            consume=consume,
        )
        return blobs

    @staticmethod
    def _old_kind(record: GitRecord) -> str:
        if record.mode in ("100644", "100755"):
            return "file"
        if record.mode == "120000":
            return "symlink"
        return "other"

    def _read_record(self, record: GitRecord) -> tuple[Entry | None, str | None]:
        assert self.reader is not None
        reader = self.reader
        old_kind = self._old_kind(record)
        if record.status == "D":
            return Entry(kind=old_kind), None
        parts = tuple(record.native.split("/"))
        try:
            parent = reader.open_directory(parts[:-1])
        except ReaderError as exc:
            return None, exc.reason
        try:
            try:
                info = reader.stat_at(parent, parts[-1])
            except ReaderError as exc:
                if record.status == "A":
                    return None, exc.reason
                return Entry(kind=old_kind, reason=exc.reason), exc.reason
            if record.nested:
                if info.kind != "directory":
                    return None, "changed_during_capture"
                try:
                    child = reader.open_directory_at(parent, parts[-1], info)
                    child.close()
                except ReaderError as exc:
                    return None, exc.reason
                return Entry(kind="other"), None
            try:
                entry = reader.read_stat(parent, parts[-1], info)
            except ReaderError as exc:
                return Entry(kind=old_kind, reason=exc.reason), exc.reason
            if entry.kind == "directory":
                entry = replace(entry, kind="other")
            return entry, entry.reason if entry.reason in ("unreadable", "changed_during_capture") else None
        finally:
            parent.close()

    async def capture(self) -> dict:
        if self.error:
            return self._error(self.error)
        if self.reader is None or self.private is None:
            return self._error("baseline_failed")
        reader = self.reader
        private = self.private
        deadline = self.clock() + CAPTURE_TIME_LIMIT_SECONDS
        worker = PatchWorker(private.storage.path, clock=self.clock)
        private.deadline_check = lambda: self.clock() >= deadline
        try:
            reader.check_root()
            self.guard.refresh_codex(reader)
            if self.clock() >= deadline:
                raise CaptureError("timeout")
            records, total = await self._list_changes(deadline)
            fill = CaptureFill(self.config, "git", total)
            if total > self.config.max_files:
                fill.output["truncated"] = True
            ready: list[tuple[GitRecord, Entry]] = []
            retained_bytes = 0
            retention_limit = self.config.max_bytes + 2 * TEXT_INPUT_LIMIT
            budget_dropped: set[str] = set()
            for record in records:
                if self.hook:
                    self.hook("before_confirmation" if record.status == "A" else "before_read", record.path)
                if self.clock() >= deadline:
                    fill.partial("timeout")
                    fill.output["truncated"] = True
                    if record.status != "A":
                        ready.append((record, Entry(kind=self._old_kind(record), reason="timeout")))
                    continue
                entry, reason = self._read_record(record)
                if reason is not None:
                    fill.partial("unreadable_paths" if reason == "unreadable" else "changed_during_capture")
                if entry is not None:
                    if entry.content is not None:
                        if retained_bytes + len(entry.content) > retention_limit:
                            entry = replace(entry, content=None)
                            budget_dropped.add(record.path)
                        else:
                            retained_bytes += len(entry.content)
                    ready.append((record, entry))
                await asyncio.sleep(0)
            timed_out = self.clock() >= deadline
            blobs: dict[str, OldBlob] = {}
            if not timed_out:
                try:
                    blobs = await self._old_blobs([record for record, _ in ready], deadline)
                except CaptureError as exc:
                    if exc.reason != "timeout":
                        raise
                    timed_out = True
            pending: list[tuple[int, bytes | None, bytes | None]] = []
            for record, entry in ready:
                change = (
                    "added"
                    if record.status == "A"
                    else "deleted"
                    if record.status == "D"
                    else ("modified" if self._old_kind(record) == entry.kind else "type_changed")
                )
                item = {
                    "path": record.path,
                    "change": change,
                    "kind": entry.kind,
                    "size": None,
                    "sha256": None,
                    "binary": None,
                }
                old = blobs.get(record.oid) if record.oid else None
                old_data = old.data if old is not None else None
                old_fp = old.fingerprint if old is not None else None
                if self.hook:
                    self.hook("before_guard", record.path)
                if timed_out or self.clock() >= deadline or entry.reason == "timeout":
                    item["text_omitted"] = "timeout"
                    fill.partial("timeout")
                    fill.output["truncated"] = True
                elif entry.reason in ("unreadable", "changed_during_capture"):
                    item["text_omitted"] = entry.reason
                elif (
                    self.guard.protect(
                        item,
                        entry,
                        old_fingerprint=old_fp,
                        old_verified=(
                            old.verified
                            if old is not None
                            else self._old_kind(record) != "file" or record.status == "A"
                        ),
                    )
                    == "changed_during_capture"
                ):
                    fill.partial("changed_during_capture")
                if "text_omitted" not in item:
                    if record.path in budget_dropped or (old is not None and old.budget_dropped):
                        item["text_omitted"] = "budget"
                        fill.output["truncated"] = True
                    elif entry.kind != "file" or change == "type_changed":
                        item["text_omitted"] = "not_a_file"
                    else:
                        if change == "deleted" and old_data is not None:
                            item["binary"] = b"\0" in old_data[:8000]
                        old_text, old_reason = (
                            text_input(old_data, path=record.path) if record.status != "A" else (None, None)
                        )
                        new_text, new_reason = (
                            text_input(entry.content, path=record.path) if record.status != "D" else (None, None)
                        )
                        reason = old_reason or new_reason
                        if reason is not None:
                            item["text_omitted"] = reason
                            if reason == "too_large":
                                fill.output["truncated"] = True
                        else:
                            assert old_text is not None or record.status == "A"
                            assert new_text is not None or record.status == "D"
                if not fill.add(item):
                    break
                if "text_omitted" not in item:
                    pending.append((len(fill.entries) - 1, old_data, entry.content if record.status != "D" else None))
                await asyncio.sleep(0)
            for index, old_data, new_data in pending:
                item = fill.entries[index]
                if self.hook:
                    self.hook("before_text", item["path"])
                if self.clock() >= deadline:
                    item["text_omitted"] = "timeout"
                    fill.partial("timeout")
                    fill.output["truncated"] = True
                else:
                    result, patch = await worker.request(
                        old_data, new_data, item["path"], self.config.max_file_bytes, deadline
                    )
                    if result == "patch":
                        assert patch is not None
                        fill.text(index, "patch", patch)
                    else:
                        item["text_omitted"] = "no_text_change" if result == "equal" else result
                        if result == "timeout":
                            fill.partial("timeout")
                        if result in ("timeout", "too_large", "too_slow"):
                            fill.output["truncated"] = True
                await asyncio.sleep(0)
            return fill.output
        except ReaderError as exc:
            return self._error(exc.reason)
        except CaptureError as exc:
            return self._error(exc.reason)
        except OSError:
            return self._error("git_failed")
        finally:
            private.deadline_check = None
            await worker.close()

    def close(self) -> None:
        private, self.private = self.private, None
        reader, self.reader = self.reader, None
        try:
            if private is not None:
                private.close()
        finally:
            if reader is not None:
                reader.close()

    def _error(self, reason: str) -> dict:
        result = capture_envelope(
            self.config, mode="git", status="error", reason=reason, truncated=False, total_files=0, omitted_files=0
        )
        result["files"] = []
        return result
