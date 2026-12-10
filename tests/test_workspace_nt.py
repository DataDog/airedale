# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import contextlib
import csv
import ctypes
import hashlib
import os
import struct
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from support.processes import assert_reaped
from support.windows_links import make_junction, make_symlink, mount_volume_at

from airedale import nt_files as nt
from airedale import nt_storage
from airedale import workspace_capture as capture
from airedale import workspace_reader as module
from airedale.workspace_reader import ReaderError, WorkspaceReader

if sys.platform == "win32":
    import msvcrt

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows NT API required")


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "root"
    path.mkdir()
    (path / "sub").mkdir()
    (path / "sub" / "file").write_bytes(b"original")
    return path


@pytest.fixture
def private_location(tmp_path, monkeypatch):
    base = tmp_path / "cache"
    workspace = tmp_path / "workspace"
    clone = tmp_path / "clone"
    workspace.mkdir()
    clone.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(base))
    monkeypatch.setattr(capture, "refused_storage_roots", lambda workspace, clone: (str(workspace), str(clone)))
    return base, workspace, clone


def test_private_storage_acl(private_location):
    _, workspace, clone = private_location
    storage = capture.prepare_private_storage(workspace, clone)
    path = storage.path
    try:
        user = nt.current_user_sid()
        for handle in (storage.parent_fd, storage.fd):
            descriptor = nt.query_security(handle)
            assert struct.unpack_from("<H", descriptor, 2)[0] & 0x1000
            assert nt.private_security_descriptor_allowed(descriptor, user)
    finally:
        storage.close()
    assert not os.path.exists(path)


@pytest.mark.parametrize("case", ["everyone", "junction", "temporary"])
async def test_private_storage_refusals(private_location, tmp_path, monkeypatch, case):
    base, workspace, clone = private_location
    parent = base / "airedale"
    if case == "everyone":
        storage = capture.prepare_private_storage(workspace, clone)
        storage.close()
        subprocess.run(["icacls", str(parent), "/grant", "*S-1-1-0:(OI)(CI)F"], check=True, capture_output=True)
    elif case == "junction":
        base.mkdir()
        target = tmp_path / "target"
        target.mkdir()
        make_junction(parent, target)
    else:
        monkeypatch.setattr(capture, "refused_storage_roots", lambda workspace, clone: (str(tmp_path),))
    try:
        commands = []
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            await capture.PrivateGitDirectory.create(workspace, clone, hook=commands.append)
        assert not commands
    finally:
        if case == "everyone":
            subprocess.run(["icacls", str(parent), "/remove:g", "*S-1-1-0"], check=True, capture_output=True)


async def test_private_git_longpaths(private_location, tmp_path, monkeypatch):
    _, workspace, clone = private_location
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "-q", str(workspace)], check=True, env=env)
    (workspace / "file").write_bytes(b"content")
    subprocess.run(["git", "add", "file"], cwd=workspace, check=True, env=env)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial"],
        cwd=workspace,
        check=True,
        env=env,
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    private = await capture.PrivateGitDirectory.create(workspace, clone)
    try:
        assert private.snapshot["core.longpaths"] == "true"
        assert (await private.command(("config", "--get", "core.longpaths"))).strip() == b"true"
    finally:
        private.close()


def test_private_storage_removal(private_location, tmp_path):
    _, workspace, clone = private_location
    storage = capture.prepare_private_storage(workspace, clone)
    path = Path(storage.path)
    target = tmp_path / "outside"
    try:
        target.mkdir()
        (target / "keep").write_bytes(b"outside")
        (path / "readonly").write_bytes(b"content")
        (path / "readonly").chmod(0o444)
        make_junction(path / "link", target)
    finally:
        storage.close()
    assert not path.exists()
    assert (target / "keep").read_bytes() == b"outside"


def test_private_storage_removal_failure_closes_handles(private_location, monkeypatch):
    _, workspace, clone = private_location
    storage = capture.prepare_private_storage(workspace, clone)
    handles = (storage.fd, storage.parent_fd)
    path = storage.path

    def fail(handle):
        raise nt.NtError(0xC0000022)

    with monkeypatch.context() as patch:
        patch.setattr(nt_storage, "_delete_children", fail)
        with pytest.raises(nt.NtError):
            storage.close()
    try:
        for handle in handles:
            with pytest.raises(nt.NtError):
                nt.query_information(handle, 35, 8)
    finally:
        os.rmdir(path)


def test_private_index_copy_times(private_location):
    _, workspace, clone = private_location
    storage = capture.prepare_private_storage(workspace, clone)
    try:
        path = Path(storage.path)
        source = path / "baseline.index"
        source.write_bytes(b"index data")
        capture._copy_private_index(storage)
        result = path / "capture.index"
        assert result.read_bytes() == b"index data"
        assert result.stat().st_mtime_ns == source.stat().st_mtime_ns
    finally:
        storage.close()


def test_write_target_posix_path(root):
    data = b"original"
    guard = capture.CopyGuard({(len(data), hashlib.sha256(data).hexdigest())}, set())
    reader = WorkspaceReader(root)
    try:
        guard.remember_write_target(reader, root, "sub/file")
        assert guard.write_targets == {"sub/file"}
    finally:
        reader.close()


def test_operator_fingerprint_crlf(root):
    path = root / "auth.json"
    data = b"line one\r\nline two\r\n"
    path.write_bytes(data)
    assert capture.operator_fingerprint(path) == (len(data), hashlib.sha256(data).hexdigest())


def test_operator_link_to_directory(root):
    from support.windows_links import make_symlink

    link = root / "link"
    make_symlink(link, root / "sub", directory=True)
    with pytest.raises(capture.CaptureError, match="guard_incomplete"):
        capture.operator_fingerprint(link)


def test_operator_link_to_remote(root, monkeypatch):
    original = nt.query_information

    def query(handle, information_class, size, *, volume=False):
        if volume and information_class == 4:
            return struct.pack("<II", 7, 0x10)
        return original(handle, information_class, size, volume=volume)

    monkeypatch.setattr(nt, "query_information", query)
    with pytest.raises(capture.CaptureError, match="guard_incomplete"):
        capture.operator_fingerprint(root / "sub" / "file")


async def test_worker_isolation_windows(root, monkeypatch):
    worker = capture.PatchWorker(str(root))
    loop = asyncio.get_running_loop()
    original = loop.subprocess_exec
    seen = []

    async def spawn(factory, *args, **kwargs):
        seen.append(kwargs)
        return await original(factory, *args, **kwargs)

    monkeypatch.setattr(loop, "subprocess_exec", spawn)
    try:
        result = await worker.request(b"old\n", b"new\n", "file", 1000, loop.time() + 10)
        assert result[0] == "patch"
        assert seen[0]["env"] == capture.patch_worker_environment(os.environ, windows=True)
        assert "SYSTEMROOT" in seen[0]["env"]
        pid = worker.last_pid
    finally:
        await worker.close()
    assert pid is not None
    assert_reaped(pid)


async def check_git_runner_stop(root, monkeypatch, caplog, *, paused=False, without_job=False):
    pidfile = root / "processes.txt"
    startfile = root / "start.txt"
    child_ready = root / "child-ready.txt"
    child_script = f"import pathlib,time; pathlib.Path({str(child_ready)!r}).touch(); time.sleep(60)"
    script = f"""
import os, pathlib, subprocess, sys, time
start = pathlib.Path({str(startfile)!r})
while not start.exists():
    time.sleep(0.01)
child = subprocess.Popen([sys.executable, '-c', {child_script!r}])
ready = pathlib.Path({str(child_ready)!r})
while not ready.exists():
    time.sleep(0.01)
pidfile = pathlib.Path({str(pidfile)!r})
tmp = pidfile.with_suffix('.tmp')
tmp.write_text(str(os.getpid()) + ' ' + str(child.pid))
tmp.replace(pidfile)
{("os.write(1, b'x' * 1048576)" if paused else "os.close(1)")}
time.sleep(60)
"""
    loop = asyncio.get_running_loop()
    attached = asyncio.Event()
    pipe_paused = asyncio.Event()
    jobs = []
    calls = []
    timeouts = []
    original_attach = capture.WindowsJob.attach
    original_spawn = asyncio.create_subprocess_exec
    original_timeout_at = asyncio.timeout_at

    def attach(*args, **kwargs):
        job = None if without_job else original_attach(*args, **kwargs)
        jobs.append(job)
        attached.set()
        return job

    async def spawn(*args, **kwargs):
        calls.append(args)
        return await original_spawn(*args, **kwargs)

    def timeout_at(deadline):
        timeout = original_timeout_at(deadline)
        timeouts.append(timeout)
        return timeout

    async def no_read(child):
        while not child.paused:
            await asyncio.sleep(0.01)
        pipe_paused.set()
        await asyncio.sleep(60)
        return b""

    monkeypatch.setattr(capture.WindowsJob, "attach", attach)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(asyncio, "timeout_at", timeout_at)
    task = asyncio.create_task(
        capture.run_git_process(
            sys.executable,
            ("-c", script),
            cwd=str(root),
            env=capture.patch_worker_environment(os.environ, windows=True),
            deadline=loop.time() + 30,
            consume=no_read if paused else None,
        )
    )
    try:
        async with asyncio.timeout(15):
            await attached.wait()
            startfile.touch()
            while not pidfile.exists():
                await asyncio.sleep(0.01)
            if paused:
                await pipe_paused.wait()
        parent_pid, child_pid = (int(value) for value in pidfile.read_text().split())
        started = loop.time()
        timeouts[0].reschedule(started)
        with pytest.raises(capture.CaptureError, match="timeout"):
            await task
        assert_reaped(parent_pid)
        assert_reaped(child_pid)
        assert loop.time() - started <= capture.CHILD_STOP_LIMIT_SECONDS
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    if without_job:
        assert jobs == [None]
        assert calls and calls[0][0] == os.path.join(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
    else:
        assert len(jobs) == 1 and jobs[0] is not None
        assert not calls
    assert "did not stop" not in caplog.text


@pytest.mark.parametrize("paused", [False, True])
async def test_git_runner_stop_windows(root, monkeypatch, paused, caplog):
    await check_git_runner_stop(root, monkeypatch, caplog, paused=paused)


@pytest.mark.parametrize("running", [True, False])
async def test_stop_child_order_windows(running):
    events = []

    class Transport:
        def __init__(self):
            self.running = running

        def get_pipe_transport(self, fd):
            return SimpleNamespace(close=lambda: events.append("stdin"))

        def get_returncode(self):
            return None if self.running else 0

        def close(self):
            events.append("close")

    class Protocol:
        async def read_chunk(self):
            events.append("drain")
            return b""

        @property
        def exited(self):
            async def wait():
                events.append("exit")

            return wait()

    transport = Transport()

    class Job:
        def terminate(self):
            events.append("terminate")
            transport.running = False
            return True

        def close(self):
            events.append("job close")

    await capture.stop_child(
        cast("asyncio.SubprocessTransport", transport),
        cast("capture.ChildProtocol", Protocol()),
        cast("capture.WindowsJob", Job()),
    )
    assert events == ["stdin", "terminate", "drain", "exit", "close", "job close"]


async def test_git_runner_stop_without_job(root, monkeypatch, caplog):
    await check_git_runner_stop(root, monkeypatch, caplog, without_job=True)


async def test_git_runner_exited_parent_with_open_stdout(root, caplog):
    pidfile = root / "child.txt"
    script = (
        "import subprocess,sys,pathlib; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        f"pathlib.Path({str(pidfile)!r}).write_text(str(child.pid))"
    )
    with pytest.raises(capture.CaptureError, match="timeout"):
        await capture.run_git_process(
            sys.executable,
            ("-c", script),
            cwd=str(root),
            env=dict(os.environ),
            deadline=asyncio.get_running_loop().time() + 3,
        )
    assert_reaped(int(pidfile.read_text()))
    assert "Workspace capture child did not stop within the limit" not in caplog.text


def test_root_probe_plain_directory(root):
    reader = WorkspaceReader(root)
    try:
        facts = module._nt_facts(reader.root.fd)
        assert facts.kind == "directory"
        module._nt_case_clear(reader.root.fd)
        assert reader.read(("sub", "file")).content == b"original"
    finally:
        reader.close()


def _writer_open_status(path):
    try:
        handle = nt.open_handle(
            "\\??\\" + str(path), parent=None, access=0x100002, share=7, disposition=1, options=0x60
        )
    except nt.NtError as exc:
        return exc.status
    nt.close_handle(handle)
    pytest.fail("writer opened a file during a protected read")


def test_change_during_read_writer_opens(root, monkeypatch):
    original_read = os.read
    failures = []

    def read(fd, size):
        failures.append(_writer_open_status(root / "sub" / "file"))
        return original_read(fd, size)

    reader = WorkspaceReader(root)
    try:
        monkeypatch.setattr(module.os, "read", read)
        entry = reader.read(("sub", "file"))
        assert failures and set(failures) == {0xC0000043}
        assert entry.content == b"original"
    finally:
        reader.close()


def test_change_during_read_writer_holds_handle(root):
    reader = WorkspaceReader(root)
    try:
        with (root / "sub" / "file").open("r+b"), pytest.raises(ReaderError, match="changed_during_capture"):
            reader.read(("sub", "file"))
    finally:
        reader.close()


def test_change_during_read_mapped_view(root):
    if sys.platform != "win32":
        pytest.skip("Windows NT API required")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileMappingW
    create.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
    ]
    create.restype = ctypes.c_void_p
    map_view = kernel.MapViewOfFile
    map_view.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
    map_view.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close.restype = ctypes.c_int
    unmap = kernel.UnmapViewOfFile
    unmap.argtypes = [ctypes.c_void_p]
    unmap.restype = ctypes.c_int
    reader = WorkspaceReader(root)
    try:
        with (root / "sub" / "file").open("r+b") as file:
            mapping = create(msvcrt.get_osfhandle(file.fileno()), None, 4, 0, 0, None)
            assert mapping
            try:
                view = map_view(mapping, 2, 0, 0, 0)
                assert view
            finally:
                assert close(mapping)
        try:
            with pytest.raises(ReaderError, match="changed_during_capture"):
                reader.read(("sub", "file"))
        finally:
            assert unmap(view)
    finally:
        reader.close()


def test_other_volume_not_entered(root, monkeypatch):
    reader = WorkspaceReader(root)
    original = module._nt_facts

    def other_volume(handle):
        facts = original(handle)
        return replace(facts, identity=(facts.identity[0] + 1, facts.identity[1]))

    try:
        monkeypatch.setattr(module, "_nt_facts", other_volume)
        with pytest.raises(ReaderError, match="changed_during_capture"):
            reader.read(("sub", "file"))
    finally:
        reader.close()


def test_offline_file_is_other(root):
    if sys.platform != "win32":
        pytest.skip("Windows NT API required")
    set_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    set_attributes.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    set_attributes.restype = ctypes.c_int
    path = root / "sub" / "file"
    assert set_attributes(str(path), 0x1000)
    try:
        reader = WorkspaceReader(root)
        try:
            entry = reader.read(("sub", "file"))
            assert entry.kind == "other" and entry.content is None
        finally:
            reader.close()
    finally:
        assert set_attributes(str(path), 0x80)


@pytest.mark.parametrize("location", ["root", "subdirectory"])
@pytest.mark.parametrize("result", ["case_sensitive", "not_supported"])
def test_case_flag_forced(root, monkeypatch, location, result):
    original = nt.query_information
    active = location == "root"

    def query(handle, information_class, size, *, volume=False):
        if active and information_class == 71 and not volume:
            if result == "not_supported":
                raise nt.NtError(0xC00000BB)
            return struct.pack("<I", 1)
        return original(handle, information_class, size, volume=volume)

    monkeypatch.setattr(nt, "query_information", query)
    if location == "root":
        with pytest.raises(ReaderError, match="unsafe_platform"):
            WorkspaceReader(root)
        return
    reader = WorkspaceReader(root)
    active = True
    opened = []
    original_open = nt.open_handle

    def open_handle(name, **kwargs):
        opened.append(name)
        return original_open(name, **kwargs)

    monkeypatch.setattr(nt, "open_handle", open_handle)
    try:
        with pytest.raises(ReaderError, match="changed_during_capture"):
            reader.read(("sub", "file"))
        assert "file" not in opened
    finally:
        reader.close()


@pytest.mark.parametrize("result", ["case_sensitive", "not_supported", "short_response"])
def test_root_case_flag_changes_after_open(root, monkeypatch, result):
    reader = WorkspaceReader(root)
    original = nt.query_information

    def query(handle, information_class, size, *, volume=False):
        if information_class == 71 and not volume and handle == reader.root.fd:
            if result == "not_supported":
                raise nt.NtError(0xC00000BB)
            return struct.pack("<I", 1) if result == "case_sensitive" else b""
        return original(handle, information_class, size, volume=volume)

    monkeypatch.setattr(nt, "query_information", query)
    try:
        with pytest.raises(ReaderError, match="changed_during_capture"):
            reader.check_root()
    finally:
        reader.close()


@pytest.mark.parametrize("location", ["root", "subdirectory"])
def test_case_flag_set_with_fsutil(tmp_path, location):
    root = tmp_path / "root"
    root.mkdir()
    path = root if location == "root" else root / "sub"
    if location == "subdirectory":
        path.mkdir()
    result = subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", str(path), "enable"], capture_output=True)
    if result.returncode:
        pytest.skip("fsutil cannot set the case flag on this runner")
    try:
        query = subprocess.run(["fsutil", "file", "queryCaseSensitiveInfo", str(path)], capture_output=True)
        print(f"fsutil set: {result.stdout!r} {result.stderr!r}")
        print(f"fsutil query ({query.returncode}): {query.stdout!r} {query.stderr!r}")
        assert query.returncode == 0 and b"enabled" in query.stdout.lower()
        if location == "root":
            (root / "sub").mkdir()
        (root / "sub" / "file").write_bytes(b"original")
        if location == "root":
            with pytest.raises(ReaderError, match="unsafe_platform"):
                WorkspaceReader(root)
        else:
            reader = WorkspaceReader(root)
            try:
                with pytest.raises(ReaderError, match="changed_during_capture"):
                    reader.read(("sub", "file"))
            finally:
                reader.close()
    finally:
        (root / "sub" / "file").unlink(missing_ok=True)
        if location == "root" and (root / "sub").exists():
            (root / "sub").rmdir()
        subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(path), "disable"], check=True, capture_output=True
        )


@pytest.mark.parametrize("path", ["C:workspace", "\\workspace", "C:", "\\\\server\\share\\workspace"])
def test_root_scope_refused_path(path, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("unsafe root reached an NT open")

    monkeypatch.setattr(nt, "open_handle", fail)
    with pytest.raises(ReaderError, match="unsafe_platform"):
        WorkspaceReader(path)


@pytest.mark.parametrize("failure", ["access", "unsupported", "filesystem", "remote", "old_build"])
def test_root_scope_refused(root, monkeypatch, failure):
    original = nt.query_information

    def query(handle, information_class, size, *, volume=False):
        if not volume and information_class == 35:
            if failure == "access":
                raise nt.NtError(0xC0000022)
            if failure == "unsupported":
                raise nt.NtError(0xC0000003)
        if volume and information_class == 5 and failure == "filesystem":
            return struct.pack("<III", 0, 255, 8) + "FATX".encode("utf-16-le")
        if volume and information_class == 4 and failure == "remote":
            return struct.pack("<II", 7, 0x10)
        return original(handle, information_class, size, volume=volume)

    monkeypatch.setattr(nt, "query_information", query)
    monkeypatch.setattr(nt, "list_directory", lambda handle: pytest.fail("unsafe root was listed"))
    if failure == "old_build":
        monkeypatch.setattr(sys, "getwindowsversion", lambda: SimpleNamespace(platform_version=(10, 0, 17762)))
    with pytest.raises(ReaderError, match="unsafe_platform"):
        WorkspaceReader(root)


def test_unreadable_file_with_deny_entry(root):
    result = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    sid = next(csv.reader(result.stdout.splitlines()))[1]
    path = root / "sub" / "file"
    target = f"*{sid}"
    subprocess.run(["icacls", str(path), "/deny", target + ":(RD)"], check=True, capture_output=True)
    try:
        reader = WorkspaceReader(root)
        try:
            with pytest.raises(ReaderError, match="unreadable"):
                reader.read(("sub", "file"))
        finally:
            reader.close()
    finally:
        subprocess.run(["icacls", str(path), "/remove:d", target], check=True, capture_output=True)


def test_short_and_long_names_unique(root, record_property):
    if sys.platform != "win32":
        pytest.skip("Windows NT API required")
    path = root / "sensitive_data"
    path.write_bytes(b"x")
    short_name = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
    short_name.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    short_name.restype = ctypes.c_uint32
    buffer = ctypes.create_unicode_buffer(32768)
    assert short_name(str(path), buffer, len(buffer))
    alias = os.path.basename(buffer.value)
    if alias.casefold() == path.name.casefold():
        record_property("short_names", "not enabled for this volume")
        return
    reader = WorkspaceReader(root)
    try:
        with pytest.raises(nt.NtError) as exc:
            nt.open_handle(alias, parent=reader.root.fd, access=0x100080, share=7, disposition=2, options=0x200060)
        assert exc.value.category == "name_taken"
    finally:
        reader.close()


async def test_offline_file_is_other_in_capture(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows NT API required")
    recorder = capture.FilesCapture(tmp_path, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    path = tmp_path / "offline"
    set_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    set_attributes.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    set_attributes.restype = ctypes.c_int
    try:
        await recorder.baseline()
        path.write_bytes(b"secret")
        assert set_attributes(str(path), 0x1000)
        (entry,) = (await recorder.capture())["files"]
        assert entry["kind"] == "other" and entry["text_omitted"] == "not_a_file"
        assert "content" not in entry
    finally:
        if path.exists():
            assert set_attributes(str(path), 0x80)
        recorder.close()


@pytest.mark.parametrize("case", ["present", "removed", "different", "same"])
async def test_git_baseline_provenance_junction(private_location, tmp_path, case):
    base, workspace, clone = private_location
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "-q", str(workspace)], check=True, env=env)
    (workspace / "tracked").write_bytes(b"initial")
    subprocess.run(["git", "add", "tracked"], cwd=workspace, check=True, env=env)
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial"],
        cwd=workspace,
        check=True,
        env=env,
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = b"outside marker"
    (outside / "marker").write_bytes(marker)
    junction = workspace / "link"
    make_junction(junction, outside)
    fired = False

    def hook(args):
        nonlocal fired
        if case != "present" and not fired and "diff-index" in args:
            fired = True
            os.rmdir(junction)
            if case != "removed":
                junction.mkdir()
                (junction / "marker").write_bytes(marker if case == "same" else b"inside marker")

    recorder = capture.GitCapture(
        workspace, clone, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), command_hook=hook
    )
    try:
        await recorder.baseline()
        assert fired == (case != "present")
        if case == "same":
            assert recorder.error is None
        else:
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "git_unsafe" and not result["files"]
            assert marker.decode() not in str(result)
            assert recorder.private is None
            assert not list((base / "airedale").iterdir())
    finally:
        recorder.close()


def _init_capture_git(workspace):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args):
        return subprocess.run(["git", *args], cwd=workspace, check=True, env=env, capture_output=True)

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "core.symlinks", "true")
    (workspace / "tracked").write_bytes(b"initial\n")
    git("add", "tracked")
    git("commit", "-qm", "initial")
    return git


def _system_volume(path) -> tuple[Path, str]:
    if sys.platform != "win32":
        pytest.skip("Windows NT API required")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    volume_path = ctypes.create_unicode_buffer(32768)
    volume_name = ctypes.create_unicode_buffer(32768)
    get_path = kernel.GetVolumePathNameW
    get_path.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    get_path.restype = ctypes.c_int
    get_name = kernel.GetVolumeNameForVolumeMountPointW
    get_name.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    get_name.restype = ctypes.c_int
    assert get_path(str(path), volume_path, len(volume_path))
    assert get_name(volume_path.value, volume_name, len(volume_name))
    return Path(volume_path.value), volume_name.value


def _set_file_attributes(path, attributes):
    if sys.platform != "win32":
        pytest.skip("Windows NT API required")
    set_attributes = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
    set_attributes.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    set_attributes.restype = ctypes.c_int
    assert set_attributes(str(path), attributes)


def _allow_mount_marker(workspace, relative_marker):
    parts = ("link", *relative_marker.parts)
    lines = []
    for i in range(1, len(parts)):
        parent = "/" + "/".join(parts[:i])
        child = parent + "/" + parts[i]
        lines.extend((parent + "/*", "!" + child + ("/" if i < len(parts) - 1 else "")))
    (workspace / ".gitignore").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


@pytest.mark.parametrize("mode", ["files", "git"])
@pytest.mark.parametrize("kind", ["junction", "directory_symlink", "file_symlink", "mount"])
async def test_links_not_followed(private_location, tmp_path, mode, kind):
    _, workspace, clone = private_location
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "marker"
    marker.write_bytes(b"outside marker")
    link = workspace / "link"
    if mode == "git":
        _init_capture_git(workspace)
        if kind == "mount":
            volume_root, _ = _system_volume(marker)
            _allow_mount_marker(workspace, marker.relative_to(volume_root))
    recorder = (
        capture.FilesCapture(workspace, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        if mode == "files"
        else capture.GitCapture(workspace, clone, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    )
    try:
        await recorder.baseline()
        assert recorder.error is None
        if kind == "junction":
            make_junction(link, outside)
        elif kind == "directory_symlink":
            make_symlink(link, outside, directory=True)
        elif kind == "file_symlink":
            make_symlink(link, marker)
        else:
            _, volume = _system_volume(marker)
            link.mkdir()
            mount_volume_at(link, volume)
        result = await recorder.capture()
        assert "outside marker" not in str(result)
        assert not any(entry["path"].startswith("link/") for entry in result["files"])
        if mode == "files" or kind in ("directory_symlink", "file_symlink"):
            entry = next(entry for entry in result["files"] if entry["path"] == "link")
            assert entry["kind"] == "symlink" and entry["text_omitted"] == "not_a_file"
            assert "content" not in entry and "patch" not in entry
        else:
            assert result["status"] == "partial" and result["reason"] == "changed_during_capture"
    finally:
        recorder.close()
        if link.exists() or link.is_symlink():
            if kind == "file_symlink":
                link.unlink()
            else:
                os.rmdir(link)


@pytest.mark.parametrize("kind", ["mount", "case_sensitive", "offline"])
async def test_git_baseline_provenance_refused(private_location, tmp_path, monkeypatch, kind):
    base, workspace, clone = private_location
    _init_capture_git(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "marker"
    marker.write_bytes(b"outside marker")
    link = workspace / "link"
    active = False
    original_query = nt.query_information

    def query(handle, information_class, size, *, volume=False):
        if active and kind == "case_sensitive" and information_class == 71 and not volume:
            return struct.pack("<I", 1)
        return original_query(handle, information_class, size, volume=volume)

    def hook(args):
        nonlocal active
        if "diff-index" in args:
            active = True

    monkeypatch.setattr(nt, "query_information", query)
    if kind == "mount":
        volume_root, volume = _system_volume(marker)
        _allow_mount_marker(workspace, marker.relative_to(volume_root))
        link.mkdir()
        mount_volume_at(link, volume)
    else:
        link.mkdir()
        (link / "marker").write_bytes(b"outside marker")
        if kind == "offline":
            _set_file_attributes(link / "marker", 0x1000)
    recorder = capture.GitCapture(
        workspace, clone, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), command_hook=hook
    )
    try:
        await recorder.baseline()
        result = await recorder.capture()
        assert active
        assert result["status"] == "error" and result["reason"] == "git_unsafe" and not result["files"]
        assert "outside marker" not in str(result) and recorder.private is None
        assert not list((base / "airedale").iterdir())
    finally:
        recorder.close()
        if kind == "mount":
            os.rmdir(link)
        elif kind == "offline":
            _set_file_attributes(link / "marker", 0x80)


async def test_git_baseline_tracked_link_with_symlinks_disabled(private_location):
    _, workspace, clone = private_location
    git = _init_capture_git(workspace)
    make_symlink(workspace / "link", workspace / "tracked")
    git("add", "link")
    git("commit", "-qm", "link")
    (workspace / "link").unlink()
    git("config", "core.symlinks", "false")
    git("checkout", "--", "link")
    assert not (workspace / "link").is_symlink() and (workspace / "link").is_file()
    recorder = capture.GitCapture(workspace, clone, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    try:
        await recorder.baseline()
        assert recorder.error is None
    finally:
        recorder.close()


async def test_git_baseline_deleted_directory_symlink(private_location, tmp_path):
    _, workspace, clone = private_location
    _init_capture_git(workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "marker").write_bytes(b"outside marker")
    link = workspace / "link"
    make_symlink(link, outside, directory=True)
    recorder = capture.GitCapture(workspace, clone, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    try:
        await recorder.baseline()
        assert recorder.error is None
        os.rmdir(link)
        result = await recorder.capture()
        (entry,) = result["files"]
        assert entry["path"] == "link" and entry["change"] == "deleted" and entry["kind"] == "symlink"
        assert "outside marker" not in str(result)
    finally:
        recorder.close()


@pytest.mark.parametrize("kind", ["file", "directory"])
async def test_listing_replacement_refused(tmp_path, kind):
    root = tmp_path / "workspace"
    root.mkdir()
    path = root / "item"
    recorder = capture.FilesCapture(root, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    try:
        await recorder.baseline()
        if kind == "file":
            path.write_bytes(b"old")
        else:
            path.mkdir()
            (path / "old").write_bytes(b"old")
        done = False

        def hook(phase, name):
            nonlocal done
            if not done and phase == "before_stat" and name == "item":
                done = True
                path.rename(root / "old-item")
                if kind == "file":
                    path.write_bytes(b"new marker")
                else:
                    path.mkdir()
                    (path / "marker").write_bytes(b"new marker")

        assert recorder.reader is not None
        recorder.reader.hook = hook
        result = await recorder.capture()
        assert done and result["status"] == "partial" and result["reason"] == "changed_during_capture"
        assert "new marker" not in str(result)
    finally:
        recorder.close()


@pytest.mark.parametrize("name", ["CON", "nul.txt", "COM¹", "trail.", "trail "])
async def test_unsafe_names_refused(tmp_path, monkeypatch, name):
    root = tmp_path / "workspace"
    root.mkdir()
    recorder = capture.FilesCapture(root, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    path = "\\\\?\\" + str(root / name)
    try:
        await recorder.baseline()
        with open(path, "wb") as file:
            file.write(b"not safe")
        original_open = nt.open_handle
        opened = []

        def open_handle(part, **kwargs):
            opened.append(part)
            return original_open(part, **kwargs)

        monkeypatch.setattr(nt, "open_handle", open_handle)
        result = await recorder.capture()
        assert result["status"] == "partial" and result["reason"] == "changed_during_capture"
        assert name not in opened and "not safe" not in str(result)
    finally:
        recorder.close()
        if os.path.exists(path):
            os.unlink(path)


async def test_git_capture_writer_opens_during_read(private_location, monkeypatch):
    _, workspace, clone = private_location
    _init_capture_git(workspace)
    path = workspace / "tracked"
    recorder = capture.GitCapture(workspace, clone, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    original_read = os.read
    errors = []
    armed = False

    def read(fd, size):
        nonlocal armed
        if armed:
            armed = False
            errors.append(_writer_open_status(path))
        return original_read(fd, size)

    def hook(phase, name):
        nonlocal armed
        if phase == "before_read" and name == "tracked":
            armed = True

    try:
        await recorder.baseline()
        assert recorder.error is None
        path.write_bytes(b"changed\n")
        recorder.hook = hook
        monkeypatch.setattr(module.os, "read", read)
        result = await recorder.capture()
        assert errors == [0xC0000043]
        assert result["status"] == "ok" and "+changed" in result["files"][0]["patch"]
        assert "outside writer" not in str(result)
    finally:
        recorder.close()


async def test_operator_link_in_capture(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    operator = tmp_path / "operator"
    operator.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    make_symlink(operator / "auth.json", target, directory=True)
    recorder = capture.FilesCapture(
        root,
        capture.WorkdirCaptureConfig(),
        capture.CopyGuard(set(), set()),
        (),
        prepare_guard=lambda reader: capture.CopyGuard.baseline(operator, tmp_path / "no-pi"),
    )
    try:
        await recorder.baseline()
        result = await recorder.capture()
        assert result["status"] == "error" and result["reason"] == "guard_incomplete" and not result["files"]
    finally:
        recorder.close()


async def test_write_target_credential_copy(root):
    data = b"original"
    guard = capture.CopyGuard({(len(data), hashlib.sha256(data).hexdigest())}, set())
    reader = WorkspaceReader(root)
    try:
        guard.remember_write_target(reader, root, "sub/file")
    finally:
        reader.close()
    recorder = capture.FilesCapture(root, capture.WorkdirCaptureConfig(), guard, ())
    try:
        await recorder.baseline()
        (root / "sub" / "file").write_bytes(b"changed")
        result = await recorder.capture()
        (entry,) = result["files"]
        assert entry["path"] == "sub/file" and entry["text_omitted"] == "credential_copy"
        assert entry["size"] is entry["sha256"] is entry["binary"] is None
        assert "changed" not in str(entry)
    finally:
        recorder.close()


async def test_long_path_git_mode(private_location):
    _, workspace, clone = private_location
    _init_capture_git(workspace)
    directory = workspace
    for index in range(8):
        directory = directory / (f"part{index}-" + "x" * 34)
        os.mkdir("\\\\?\\" + str(directory))
    path = directory / "file"
    assert len(str(path)) > 260
    with open("\\\\?\\" + str(path), "wb") as file:
        file.write(b"old\n")
    recorder = capture.GitCapture(workspace, clone, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    try:
        await recorder.baseline()
        assert recorder.error is None
        with open("\\\\?\\" + str(path), "wb") as file:
            file.write(b"new\n")
        result = await recorder.capture()
        assert result["status"] == "ok", result
        assert any(entry["path"] == path.relative_to(workspace).as_posix() for entry in result["files"])
    finally:
        recorder.close()


async def test_handle_count_stable(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows NT API required")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_process = kernel.GetCurrentProcess
    get_process.argtypes = []
    get_process.restype = ctypes.c_void_p
    get_count = kernel.GetProcessHandleCount
    get_count.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    get_count.restype = ctypes.c_int

    def count():
        result = ctypes.c_uint32()
        assert get_count(get_process(), ctypes.byref(result))
        return result.value

    root = tmp_path / "workspace"
    root.mkdir()
    recorder = capture.FilesCapture(root, capture.WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
    unsafe = "\\\\?\\" + str(root / "CON")
    try:
        await recorder.baseline()
        (root / "dir").mkdir()
        (root / "dir" / "file").write_bytes(b"file")
        (root / "locked").write_bytes(b"locked")
        make_symlink(root / "link", root / "dir", directory=True)
        with open(unsafe, "wb") as file:
            file.write(b"unsafe")
        with (root / "locked").open("r+b"):
            await recorder.capture()
            before = count()
            for _ in range(20):
                result = await recorder.capture()
                assert result["status"] == "partial" and result["reason"] == "changed_during_capture"
            assert count() == before
    finally:
        recorder.close()
        if os.path.exists(unsafe):
            os.unlink(unsafe)
