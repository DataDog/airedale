# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import csv
import ctypes
import hashlib
import mmap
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
from support.windows_links import make_junction

from airedale import nt_files as nt
from airedale import nt_storage
from airedale import workspace_capture as capture
from airedale import workspace_reader as module
from airedale.workspace_reader import ReaderError, WorkspaceReader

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


@pytest.mark.parametrize("paused", [False, True])
async def test_git_runner_stop_windows(root, paused, caplog):
    pidfile = root / "processes.txt"
    script = (
        "import os,subprocess,sys,time,pathlib; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        f"pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())+' '+str(child.pid)); "
        + ("os.write(1,b'x'*1048576); " if paused else "os.close(1); ")
        + "time.sleep(60)"
    )

    async def no_read(child):
        await asyncio.sleep(60)
        return b""

    with pytest.raises(capture.CaptureError, match="timeout"):
        await capture.run_git_process(
            sys.executable,
            ("-c", script),
            cwd=str(root),
            env=dict(os.environ),
            deadline=asyncio.get_running_loop().time() + 3,
            consume=no_read if paused else None,
        )
    parent_pid, child_pid = (int(value) for value in pidfile.read_text().split())
    assert_reaped(parent_pid)
    assert_reaped(child_pid)
    assert "did not stop" not in caplog.text


async def test_stop_child_order_windows():
    events = []

    class Transport:
        running = True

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
    pidfile = root / "child.txt"
    script = (
        "import subprocess,sys,time,pathlib; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        f"pathlib.Path({str(pidfile)!r}).write_text(str(child.pid)); "
        "time.sleep(60)"
    )
    calls = []
    original = asyncio.create_subprocess_exec

    async def spy(*args, **kwargs):
        calls.append(args)
        return await original(*args, **kwargs)

    monkeypatch.setattr(capture.WindowsJob, "attach", lambda *args, **kwargs: None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    with pytest.raises(capture.CaptureError, match="timeout"):
        await capture.run_git_process(
            sys.executable,
            ("-c", script),
            cwd=str(root),
            env=dict(os.environ),
            deadline=asyncio.get_running_loop().time() + 3,
        )
    assert_reaped(int(pidfile.read_text()))
    assert calls and calls[0][0] == os.path.join(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
    assert "did not stop" not in caplog.text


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
    assert caplog.text.count("Workspace capture child did not stop within the limit") == 1


def test_root_probe_plain_directory(root):
    reader = WorkspaceReader(root)
    try:
        facts = module._nt_facts(reader.root.fd)
        assert facts.kind == "directory"
        module._nt_case_clear(reader.root.fd)
        assert reader.read(("sub", "file")).content == b"original"
    finally:
        reader.close()


def test_change_during_read_writer_opens(root, monkeypatch):
    original_read = os.read
    failures = []

    def read(fd, size):
        try:
            (root / "sub" / "file").write_bytes(b"different")
        except PermissionError as exc:
            failures.append(getattr(exc, "winerror", None))
        return original_read(fd, size)

    reader = WorkspaceReader(root)
    try:
        monkeypatch.setattr(module.os, "read", read)
        entry = reader.read(("sub", "file"))
        assert failures and set(failures) == {32}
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
    reader = WorkspaceReader(root)
    try:
        with (root / "sub" / "file").open("r+b") as file:
            view = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_WRITE)
        try:
            with pytest.raises(ReaderError, match="changed_during_capture"):
                reader.read(("sub", "file"))
        finally:
            view.close()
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


@pytest.mark.parametrize("location", ["root", "subdirectory"])
def test_case_flag_set_with_fsutil(root, location):
    path = root if location == "root" else root / "sub"
    result = subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", str(path), "enable"], capture_output=True)
    if result.returncode:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail(f"cannot set case flag: {result.stderr.decode(errors='replace')}")
        pytest.skip("case-sensitive directory flag not available")
    try:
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
    subprocess.run(["icacls", str(path), "/deny", target + ":(R)"], check=True, capture_output=True)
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
