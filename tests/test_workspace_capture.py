# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for workspace capture."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zlib
from typing import cast

import pytest
from support.fake_exe import fake_exe
from support.processes import assert_reaped
from support.windows_links import make_symlink, retry_windows_access

from airedale import workspace_capture as capture
from airedale.config.experiment import WorkdirCaptureConfig
from airedale.workspace_reader import ReaderError, WorkspaceReader

_REAL_REFUSED_STORAGE_ROOTS = capture.refused_storage_roots
_REAL_TEMPDIR = tempfile.tempdir


def _make_test_link(path, target, *, directory=False):
    if os.name == "nt":
        target = capture.Path(target)
        if not target.is_absolute():
            target = path.parent / target
        make_symlink(path, target, directory=directory)
    else:
        path.symlink_to(target, target_is_directory=directory)


def _remove_test_link(path, *, directory=False):
    if os.name == "nt" and directory:
        os.rmdir(path)
    else:
        path.unlink()


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    base = tmp_path / "environment"
    home, temp = base / "home", base / "tmp"
    home.mkdir(parents=True)
    temp.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(base / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(base / "cache"))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(
        capture,
        "refused_storage_roots",
        lambda workspace, cache: tuple(map(os.path.realpath, (temp, workspace, cache))),
    )


@pytest.fixture(autouse=True)
def launch_fake_git_without_batch_parsing(monkeypatch):
    if os.name != "nt":
        return
    original = capture.run_git_process

    async def launch(executable, args, **kwargs):
        script = capture.Path(executable).with_suffix(".py")
        if executable.lower().endswith(".cmd") and script.is_file():
            return await original(sys.executable, (str(script), *args), **kwargs)
        return await original(executable, args, **kwargs)

    monkeypatch.setattr(capture, "run_git_process", launch)


@pytest.fixture
def unsafe_storage(monkeypatch):
    monkeypatch.setattr(capture, "refused_storage_roots", _REAL_REFUSED_STORAGE_ROOTS)
    monkeypatch.setattr(tempfile, "tempdir", _REAL_TEMPDIR)


@pytest.fixture
def locations(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    clone = tmp_path / "clone"
    clone.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(capture.tempfile, "tempdir", str(tmp))
    monkeypatch.setattr(capture, "refused_storage_roots", lambda *_: tuple(map(str, (tmp, workspace, clone))))
    return tmp_path, workspace, clone, cache, tmp


def test_fake_executable(tmp_path):
    executable = fake_exe(tmp_path / "fake", "print('fake')\n")
    result = subprocess.run([str(executable)], check=True, capture_output=True, text=True)
    assert result.stdout.strip() == "fake"


async def test_fake_git_preserves_arguments(tmp_path):
    executable = fake_exe(tmp_path / "fake-git", "import json,sys\nprint(json.dumps(sys.argv[1:]))\n")
    args = ("HEAD^{tree}", "path with spaces", "literal&value", ":(exclude,literal)dir")
    code, output = await capture.run_git_process(str(executable), args, cwd=str(tmp_path), env=dict(os.environ))
    assert code == 0 and json.loads(output) == list(args)


class TestWindowsChildStop:
    @pytest.mark.parametrize("cancel", [False, True])
    async def test_taskkill_timeout_or_cancellation(self, monkeypatch, cancel):
        class Process:
            def __init__(self):
                self.stopped = asyncio.Event()
                self.started = asyncio.Event()
                self.killed = False
                self.returncode = None

            async def wait(self):
                self.started.set()
                await self.stopped.wait()
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -1
                self.stopped.set()

        class Transport:
            def __init__(self):
                self.killed = False

            def get_pid(self):
                return 123

            def get_returncode(self):
                return None

            def kill(self):
                self.killed = True

        process = Process()
        transport = Transport()
        calls = []

        async def spawn(*args, **kwargs):
            calls.append(args)
            return process

        monkeypatch.setenv("SYSTEMROOT", "windows")
        monkeypatch.setattr(capture, "CHILD_STOP_LIMIT_SECONDS", 0.01)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        task = asyncio.create_task(capture._stop_windows_child(cast("asyncio.SubprocessTransport", transport), None))
        if cancel:
            await process.started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        assert calls == [(os.path.join("windows", "System32", "taskkill.exe"), "/PID", "123", "/T", "/F")]
        assert process.killed and process.returncode == -1 and transport.killed


class TestPatchWorkerEnvironment:
    def test_windows_environment_keeps_required_names(self):
        environ = {"SYSTEMROOT": "C:\\Windows", "windir": "C:\\Windows", "SECRET": "secret"}
        assert capture.patch_worker_environment(environ, windows=True) == {
            "SYSTEMROOT": "C:\\Windows",
            "windir": "C:\\Windows",
        }
        assert capture.patch_worker_environment(environ, windows=False) == {}


def test_inside_handles_different_drives(tmp_path, monkeypatch):
    def different_drives(paths):
        raise ValueError("different drives")

    monkeypatch.setattr(capture.os.path, "commonpath", different_drives)
    assert not capture._inside(str(tmp_path / "one"), (str(tmp_path / "two"),))


class TestBaselineProvenance:
    def test_provenance_check_rules(self):
        class FakeReader:
            def __init__(self):
                self.calls = []
                self.result: str | Exception = "a" * 40

            def git_blob_id(self, parts, algorithm):
                self.calls.append((parts, algorithm))
                if isinstance(self.result, Exception):
                    raise self.result
                return self.result

        reader = FakeReader()

        def check(records):
            capture.check_baseline_provenance(cast("WorkspaceReader", reader), records)

        def make(status, mode, oid="a" * 40):
            return capture.GitRecord("dir/file", "dir/file", status, mode, oid)

        check([make("A", "100644"), make("M", "100644"), make("T", "100755")])
        assert reader.calls == [(("dir", "file"), "sha1")] * 3
        reader.calls.clear()
        check([make("A", "120000"), make("M", "160000"), make("D", "000000")])
        assert not reader.calls
        reader.result = "b" * 64
        check([make("A", "100644", "b" * 64)])
        assert reader.calls == [(("dir", "file"), "sha256")]
        reader.result = "different"
        with pytest.raises(capture.CaptureError, match="git_unsafe"):
            check([make("M", "100644")])
        for failure in (
            ReaderError("changed_during_capture"),
            ReaderError("unreadable"),
            ReaderError("unsafe_platform"),
            FileNotFoundError(),
        ):
            reader.result = failure
            with pytest.raises(capture.CaptureError, match="git_unsafe"):
                check([make("A", "100644")])
        with pytest.raises(capture.CaptureError, match="git_unsafe"):
            check([capture.GitRecord("../file", "../file", "A", "100644", "a" * 40)])


class TestFilesMode:
    async def test_files_mode_added_modified_deleted(self, tmp_path):
        (tmp_path / "modified").write_text("old")
        (tmp_path / "deleted").write_text("old")
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (tmp_path / "modified").write_text("new")
            (tmp_path / "deleted").unlink()
            (tmp_path / "added").write_text("hello")
            result = await recorder.capture()
            entries = {e["path"]: e for e in result["files"]}
            assert {p: e["change"] for p, e in entries.items()} == {
                "added": "added",
                "deleted": "deleted",
                "modified": "modified",
            }
            assert entries["added"]["content"] == "hello"
            assert entries["modified"]["content"] == "new"
            assert entries["added"]["size"] == 5
            assert entries["added"]["sha256"] == __import__("hashlib").sha256(b"hello").hexdigest()
            assert entries["deleted"]["text_omitted"] == "deleted"
        finally:
            recorder.close()

    async def test_files_mode_binary(self, tmp_path):
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (tmp_path / "binary").write_bytes(b"abc\0def")
            (entry,) = (await recorder.capture())["files"]
            assert entry["binary"] is True and entry["text_omitted"] == "binary" and "content" not in entry
        finally:
            recorder.close()

    async def test_files_mode_hash_limit_uses_size_and_mtime(self, tmp_path, monkeypatch):
        from airedale import workspace_reader

        monkeypatch.setattr(workspace_reader, "HASH_LIMIT", 4)
        path = tmp_path / "large"
        path.write_bytes(b"12345")
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            path.write_bytes(b"123456")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["change"] == "modified" and entry["sha256"] is None and entry["size"] == 6
            assert result["truncated"] and entry["text_omitted"] == "too_large"
            path.write_bytes(b"abcde")
            baseline_mtime = recorder.baseline_entries["large"].mtime_ns
            assert baseline_mtime is not None
            os.utime(path, ns=(baseline_mtime + 1_000_000_000, baseline_mtime + 1_000_000_000))
            (entry,) = (await recorder.capture())["files"]
            assert entry["change"] == "modified" and entry["size"] == 5 and entry["sha256"] is None
        finally:
            recorder.close()

    async def test_files_mode_dot_git_entries_skipped(self, tmp_path):
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            for parent in ("a", "b", "c"):
                (tmp_path / parent).mkdir()
            (tmp_path / "a" / ".git").mkdir()
            (tmp_path / "a" / ".git" / "secret").write_text("hidden")
            (tmp_path / "b" / ".git").write_text("hidden")
            _make_test_link(tmp_path / "c" / ".git", tmp_path / "a", directory=True)
            assert (await recorder.capture())["files"] == []
        finally:
            recorder.close()

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: FIFO; Windows: test_offline_file_is_other_in_capture")
    async def test_files_mode_fifo_is_other(self, tmp_path):
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            os.mkfifo(tmp_path / "fifo")
            (entry,) = (await recorder.capture())["files"]
            assert entry["kind"] == "other" and entry["text_omitted"] == "not_a_file"
        finally:
            recorder.close()

    async def test_files_mode_link_entry(self, tmp_path):
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            _make_test_link(tmp_path / "link", "target")
            (entry,) = (await recorder.capture())["files"]
            assert entry["kind"] == "symlink" and entry["text_omitted"] == "not_a_file"
        finally:
            recorder.close()

    async def test_files_mode_link_to_link_modified(self, tmp_path):
        path = tmp_path / "link"
        _make_test_link(path, "old")
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            path.unlink()
            _make_test_link(path, "new")
            (entry,) = (await recorder.capture())["files"]
            assert entry["change"] == "modified" and entry["kind"] == "symlink"
            assert entry["text_omitted"] == "not_a_file"
        finally:
            recorder.close()

    async def test_files_mode_type_changed_has_no_text(self, tmp_path):
        path = tmp_path / "entry"
        _make_test_link(path, "missing")
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            path.unlink()
            path.write_text("new text")
            (entry,) = (await recorder.capture())["files"]
            assert entry["change"] == "type_changed" and entry["kind"] == "file"
            assert entry["text_omitted"] == "not_a_file" and "content" not in entry
            assert entry["size"] == len("new text")
        finally:
            recorder.close()

    async def test_files_mode_retains_only_first_max_files_contents(self, tmp_path):
        config = WorkdirCaptureConfig(max_files=3)
        recorder = capture.FilesCapture(tmp_path, config, capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            for i in range(12):
                (tmp_path / f"f{i:02}").write_text(f"content {i}")
            entries, refused = await recorder._walk()
            assert not refused
            assert [name for name, entry in sorted(entries.items()) if entry.content is not None] == [
                "f00",
                "f01",
                "f02",
            ]
            result = await recorder.capture()
            assert [e["path"] for e in result["files"]] == ["f00", "f01", "f02"]
            assert [e["content"] for e in result["files"]] == ["content 0", "content 1", "content 2"]
            assert result["omitted_files"] == 9 and result["truncated"]
        finally:
            recorder.close()

    async def test_files_mode_retained_content_is_bounded(self, tmp_path):
        config = WorkdirCaptureConfig(max_bytes=1_000_000, max_file_bytes=1_000_000)
        recorder = capture.FilesCapture(tmp_path, config, capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            for i in range(6):
                (tmp_path / f"f{i}").write_bytes(bytes([65 + i]) * 700_000)
            entries, refused = await recorder._walk()
            assert not refused
            assert sum(len(entry.content or b"") for entry in entries.values()) <= (
                config.max_bytes + 2 * capture.TEXT_INPUT_LIMIT
            )
            assert recorder.budget_dropped
            result = await recorder.capture()
            assert any(e.get("text_omitted") == "budget" for e in result["files"])
            assert all(e["sha256"] is not None and e["size"] == 700_000 for e in result["files"])
        finally:
            recorder.close()

    async def test_files_mode_names_before_text(self, tmp_path):
        config = WorkdirCaptureConfig(max_bytes=4096, max_file_bytes=2000)
        recorder = capture.FilesCapture(tmp_path, config, capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            for i in range(8):
                (tmp_path / f"f{i}").write_text("x" * 1000)
            result = await recorder.capture()
            assert len(result["files"]) == 8
            assert any(e.get("text_omitted") == "budget" for e in result["files"])
            assert len(json.dumps(result, ensure_ascii=True)) <= config.max_bytes
        finally:
            recorder.close()

    async def test_files_mode_refused_platform_no_read(self, tmp_path, monkeypatch):
        monkeypatch.setattr(capture, "capture_supported", lambda: False)
        monkeypatch.setattr(capture, "WorkspaceReader", lambda *args, **kwargs: pytest.fail("reader called"))
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        await recorder.baseline()
        result = await recorder.capture()
        assert result["status"] == "error" and result["reason"] == "unsafe_platform" and result["files"] == []


class TestExclusions:
    async def test_files_mode_exclusions(self, tmp_path):
        exclusions = capture.exclusion_entries("claude", ("/skills/staged",), ("private", "café"))
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), exclusions)
        try:
            await recorder.baseline()
            for name in (
                ".dd-ai-devx-codex-home/auth.json",
                ".claude/skills/staged/SKILL.md",
                "PRIVATE/a",
                "café/a",
                ".claude/skills/repo/SKILL.md",
            ):
                path = tmp_path / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("content")
            expected = {".claude/skills/repo/SKILL.md"}
            if sys.platform == "linux":
                (tmp_path / "CAFÉ").mkdir()
                (tmp_path / "CAFÉ" / "a").write_text("kept")
                expected.add("CAFÉ/a")
            result = await recorder.capture()
            assert {entry["path"] for entry in result["files"]} == expected
            assert not capture.excluded("CAFÉ/a", exclusions)
        finally:
            recorder.close()

    @pytest.mark.skipif(sys.platform != "linux", reason="Linux filename semantics required")
    async def test_files_mode_unicode_linux(self, tmp_path):
        composed, decomposed = "café", "cafe\N{COMBINING ACUTE ACCENT}"
        recorder = capture.FilesCapture(
            tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (composed,), platform="linux"
        )
        try:
            await recorder.baseline()
            for name in (composed, decomposed):
                (tmp_path / name).mkdir()
                (tmp_path / name / "file").write_text("text")
            assert [e["path"] for e in (await recorder.capture())["files"]] == [decomposed + "/file"]
        finally:
            recorder.close()

    async def test_files_mode_unicode_macos(self, tmp_path):
        composed, decomposed = "café", "cafe\N{COMBINING ACUTE ACCENT}"
        recorder = capture.FilesCapture(
            tmp_path,
            WorkdirCaptureConfig(),
            capture.CopyGuard(set(), set()),
            (composed, "nai\N{COMBINING DIAERESIS}ve"),
            platform="darwin",
        )
        try:
            await recorder.baseline()
            (tmp_path / decomposed).mkdir()
            (tmp_path / decomposed / "file").write_text("hidden")
            (tmp_path / "naïve").mkdir()
            (tmp_path / "naïve" / "file").write_text("hidden")
            (tmp_path / "re\N{COMBINING ACUTE ACCENT}sumé").write_text("visible")
            result = await recorder.capture()
            assert [(e["path"], e["content"]) for e in result["files"]] == [("résumé", "visible")]
        finally:
            recorder.close()


class TestCopyGuard:
    async def test_files_mode_copy_guard(self, tmp_path, monkeypatch):
        import hashlib

        root = tmp_path / "workspace"
        root.mkdir()
        operator = tmp_path / "auth.json"
        operator.write_bytes(b"operator credential")
        fingerprint = capture.operator_fingerprint(operator)
        assert fingerprint is not None
        guard = capture.CopyGuard({fingerprint}, set())
        recorder = capture.FilesCapture(root, WorkdirCaptureConfig(), guard, (".dd-ai-devx-codex-home",))
        try:
            await recorder.baseline()
            (root / "copy").write_bytes(operator.read_bytes())
            os.link(operator, root / "hardlink")
            home = root / ".dd-ai-devx-codex-home"
            home.mkdir()
            (home / "auth.json").write_bytes(b"refreshed credential")
            (root / "refreshed").write_bytes(b"refreshed credential")
            (root / "normal").write_bytes(b"ordinary text")
            assert recorder.reader is not None
            reads = []
            decisions = []
            read_stat = recorder.reader.read_stat
            matches = guard.matches

            def read_once(parent, name, info, **kwargs):
                entry = read_stat(parent, name, info, **kwargs)
                reads.append((name, entry))
                return entry

            def check(path, size, digest):
                decisions.append((path, size, digest))
                return matches(path, size, digest)

            monkeypatch.setattr(recorder.reader, "read_stat", read_once)
            monkeypatch.setattr(guard, "matches", check)
            result = await recorder.capture()
            assert len(result["files"]) == 4
            for entry in result["files"]:
                if entry["path"] == "normal":
                    (reader_entry,) = [item for name, item in reads if name == "normal"]
                    assert entry["content"].encode() == reader_entry.content
                    assert ("normal", entry["size"], entry["sha256"]) in decisions
                    assert (entry["size"], entry["sha256"], entry["binary"]) == (
                        reader_entry.size,
                        reader_entry.sha256,
                        reader_entry.binary,
                    )
                    continue
                assert entry["text_omitted"] == "credential_copy"
                assert entry["size"] is entry["sha256"] is entry["binary"] is None
            for secret in (b"operator credential", b"refreshed credential"):
                assert secret.decode() not in str(result)
                assert hashlib.sha256(secret).hexdigest() not in str(result)
        finally:
            recorder.close()

    async def test_files_mode_codex_copy_unreadable(self, tmp_path):
        recorder = capture.FilesCapture(tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            home = tmp_path / ".dd-ai-devx-codex-home"
            home.mkdir()
            _make_test_link(home / "auth.json", "missing")
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "guard_incomplete" and not result["files"]
        finally:
            recorder.close()


class TestCaptureSwap:
    @pytest.mark.parametrize(
        "stage,replacement",
        [
            ("before_stat", "link"),
            ("before_open", "link"),
            ("before_open", "directory"),
            ("after_open", "link"),
            ("after_open", "directory"),
        ],
    )
    async def test_files_mode_swap(self, tmp_path, stage, replacement):
        root = tmp_path / "workspace"
        outside = tmp_path / "outside"
        root.mkdir()
        outside.mkdir()
        (root / "d").mkdir()
        (root / "d" / "f").write_text("baseline")
        (outside / "outside-name").write_text("outside marker")
        recorder = capture.FilesCapture(root, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (root / "d" / "f").write_text("inside")
            done = False

            def hook(phase, name):
                nonlocal done
                if not done and phase == stage and name == "d":
                    done = True
                    (root / "d").rename(root / "moved")
                    if replacement == "link":
                        _make_test_link(root / "d", outside, directory=True)
                    else:
                        outside.rename(root / "d")

            assert recorder.reader is not None
            recorder.reader.hook = hook
            result = await recorder.capture()
            assert done
            assert "outside marker" not in str(result) and "outside-name" not in str(result)
            if stage == "before_open" or (os.name == "nt" and stage == "before_stat"):
                assert result["status"] == "partial" and result["reason"] == "changed_during_capture"
                assert result["omitted_files"] >= 1
            elif stage == "after_open":
                assert [(e["path"], e["content"]) for e in result["files"]] == [("d/f", "inside")]
            else:
                assert any(e["path"] == "d" and e["kind"] == "symlink" for e in result["files"])
        finally:
            recorder.close()


class TestSwapUnderLoad:
    async def test_files_mode_under_load(self, tmp_path):
        root, outside = tmp_path / "workspace", tmp_path / "outside"
        root.mkdir()
        outside.mkdir()
        (root / "d").mkdir()
        (root / "d" / "inside").write_text("inside")
        (outside / "outside-name").write_text("outside marker")
        recorder = capture.FilesCapture(root, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        await recorder.baseline()
        stop = threading.Event()
        failures = []

        def swap():
            while not stop.is_set():
                try:
                    retry_windows_access(lambda: (root / "d").rename(root / "moved"))
                    _make_test_link(root / "d", outside, directory=True)
                    retry_windows_access(lambda: _remove_test_link(root / "d", directory=True))
                    retry_windows_access(lambda: (root / "moved").rename(root / "d"))
                except OSError as exc:
                    failures.append(exc)
                    break

        thread = threading.Thread(target=swap)
        thread.start()
        try:
            until = time.monotonic() + 2
            while time.monotonic() < until:
                result = await recorder.capture()
                assert "outside marker" not in str(result) and "outside-name" not in str(result)
        finally:
            stop.set()
            thread.join()
            recorder.close()
        assert not failures


class TestRootIdentity:
    @pytest.mark.parametrize("removed", [False, True], ids=["replaced", "removed"])
    async def test_files_mode_root_replaced_or_removed(self, tmp_path, monkeypatch, removed):
        root = tmp_path / "workspace"
        root.mkdir()
        (root / "f").write_text("inside")
        recorder = capture.FilesCapture(root, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            root.rename(tmp_path / "old")
            if not removed:
                root.mkdir()
            assert recorder.reader is not None
            monkeypatch.setattr(
                recorder.reader, "read_stat", lambda *args, **kwargs: pytest.fail("read after root check")
            )
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "changed_during_capture"
            assert not result["files"]
        finally:
            recorder.close()


@pytest.fixture(scope="session")
def real_git(tmp_path_factory):
    message = (
        "git does not apply GIT_CONFIG_GLOBAL and GIT_CONFIG_NOSYSTEM (a git wrapper, or git older than 2.32): "
        'put a real git binary first on PATH, for example $(dirname "$(xcrun --find git)") on macOS'
    )
    executable = shutil.which("git")
    if executable is None:
        pytest.fail(message)
    root = tmp_path_factory.mktemp("real-git-probe")
    global_config, system_config = root / "global", root / "system"
    global_config.write_text("[airedale]\n probe = global\n")
    system_config.write_text("[airedale]\n systemprobe = system\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        HOME=str(root),
        XDG_CONFIG_HOME=str(root),
        GIT_CONFIG_GLOBAL=str(global_config),
        GIT_CONFIG_SYSTEM=str(system_config),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CEILING_DIRECTORIES=str(root.parent),
    )
    try:
        result = subprocess.run(
            [executable, "config", "--list", "--show-scope"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        version = subprocess.run(
            [executable, "--version"], cwd=root, env=env, capture_output=True, text=True, check=True
        )
        match = capture.re.match(r"git version (\d+)\.(\d+)", version.stdout)
        if result.stdout != "global\tairedale.probe=global\n" or not match or tuple(map(int, match.groups())) < (2, 32):
            pytest.fail(message)
    except (OSError, subprocess.CalledProcessError):
        pytest.fail(message)
    return executable


@pytest.fixture
def git_repository(locations, real_git):
    _, workspace, _, _, _ = locations
    executable = real_git
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        return subprocess.run([executable, *args], cwd=workspace, env=env, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    if os.name == "nt":
        git("config", "core.symlinks", "true")
    (workspace / "file").write_text("baseline\n", newline="\n")
    git("add", "file")
    git("commit", "-qm", "baseline")
    return workspace, git


class TestPrivateGitDirectory:
    async def test_snapshot_keys_only(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        private = await capture.PrivateGitDirectory.create(workspace, clone)
        try:
            assert private.tree and private.objects
            assert set(private.snapshot) <= set(capture._SNAPSHOT_KEYS) | {
                "core.fsmonitor",
                "core.hookspath",
                "core.excludesfile",
                "core.attributesfile",
                "core.splitindex",
                "core.untrackedcache",
                "core.longpaths",
                "gc.auto",
                "advice.addembeddedrepo",
            }
            assert await private.command(("ls-files", "-z")) == b""
        finally:
            private.close()

    async def test_environment_of_each_command(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        monkeypatch.setenv("GIT_DIR", "/hostile")
        monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'hostile.value=1'")
        seen = []
        original = capture.run_git_process

        async def spy(executable, arguments, **kwargs):
            seen.append((arguments, kwargs["env"].copy()))
            return await original(executable, arguments, **kwargs)

        monkeypatch.setattr(capture, "run_git_process", spy)
        private = await capture.PrivateGitDirectory.create(workspace, clone)
        try:
            await private.command(("ls-files", "-z"))
            for _, env in seen[:-4]:
                assert not any(key.startswith("GIT_") for key in env)
            for _, env in seen[-4:]:
                assert env["GIT_ATTR_NOSYSTEM"] == "1" and env["GIT_CONFIG_NOSYSTEM"] == "1"
                assert env["GIT_DIR"].startswith(private.storage.path)
                assert "GIT_CONFIG_PARAMETERS" not in env
        finally:
            private.close()

    async def test_private_attributes_neutralize_conversions(self, locations, git_repository, monkeypatch):
        if os.name == "nt":
            monkeypatch.setattr(capture, "capture_supported", lambda: True)
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("config", "core.autocrlf", "true")
        (workspace / "sub").mkdir()
        (workspace / ".gitattributes").write_text(
            "[attr]enc text working-tree-encoding=UTF-16LE\n"
            "encoded enc\nident ident\nlines text eol=crlf\nfiltered filter=example\n"
        )
        (workspace / "sub" / ".gitattributes").write_text("nested enc ident filter=example\n")
        files = {
            "encoded": b"ABCDabcd",
            "ident": b"$Id: expanded $\r\n",
            "lines": b"line\r\n",
            "filtered": b"filtered\r\n",
            "sub/nested": b"EFGHefgh",
        }
        for name, data in files.items():
            (workspace / name).write_bytes(data)
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None and recorder.private is not None
            private = recorder.private
            info = capture.Path(private.storage.path) / "git" / "info"
            if os.name != "nt":
                assert stat.S_IMODE(info.stat().st_mode) == 0o700
            assert (info / "attributes").read_bytes() == b"* -text -eol -crlf -working-tree-encoding -ident -filter\n"
            for name, data in files.items():
                attrs = await private.command(("check-attr", "-z", *capture._CONVERSION_ATTRIBUTES, "--", name))
                assert attrs == b"".join(
                    name.encode() + b"\0" + attr.encode() + b"\0unset\0" for attr in capture._CONVERSION_ATTRIBUTES
                )
                raw_oid = git("hash-object", "--no-filters", name).stdout.strip()
                index_record = await private.command(("ls-files", "-s", "--", name))
                assert index_record.split()[1] == raw_oid
                assert await private.command(("cat-file", "blob", raw_oid.decode())) == data
        finally:
            recorder.close()

    async def test_objects_are_written_only_to_private_storage(self, locations, git_repository, real_git, monkeypatch):
        if os.name == "nt":
            monkeypatch.setattr(capture, "capture_supported", lambda: True)
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        data = b"private baseline object\n"
        (workspace / "file").write_bytes(data)
        oid = (
            subprocess.run([real_git, "hash-object", "--stdin"], input=data, capture_output=True, check=True)
            .stdout.decode()
            .strip()
        )
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None and recorder.private is not None
            private = recorder.private
            assert not (capture.Path(private.objects) / oid[:2] / oid[2:]).exists()
            assert (capture.Path(private.storage.path) / "git" / "objects" / oid[:2] / oid[2:]).is_file()
            assert git("status", "--porcelain").stdout
        finally:
            recorder.close()

    async def test_alternate_object_path_with_separator(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        private = await capture.PrivateGitDirectory.create(workspace, clone)
        objects = capture.Path(private.objects)
        alternate = objects.with_name("objects;separator" if os.name == "nt" else 'objects: "quoted"')
        try:
            objects.rename(alternate)
            private.objects = str(alternate)
            await private.command(("read-tree", private.tree))
            assert b"file" in await private.command(("ls-files", "-z"))
        finally:
            alternate.rename(objects)
            private.close()

    async def test_symlink_object_store_refused_before_git(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        commands = []
        private = await capture.PrivateGitDirectory.create(workspace, clone, hook=commands.append)
        objects = capture.Path(private.objects)
        saved = objects.with_name("saved-objects")
        try:
            objects.rename(saved)
            if os.name == "nt":
                make_symlink(objects, saved, directory=True)
            else:
                objects.symlink_to(saved, target_is_directory=True)
            commands.clear()
            with pytest.raises(capture.CaptureError, match="git_failed"):
                await private.command(("ls-files", "-z"))
            assert not commands
        finally:
            if os.name == "nt":
                if objects.exists() or objects.is_symlink():
                    os.rmdir(objects)
            else:
                objects.unlink(missing_ok=True)
            saved.rename(objects)
            private.close()

    async def test_missing_object_store_git_failed(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        commands = []
        private = await capture.PrivateGitDirectory.create(workspace, clone, hook=commands.append)
        objects = capture.Path(private.objects)
        saved = objects.with_name("saved-objects")
        try:
            commands.clear()
            objects.rename(saved)
            with pytest.raises(capture.CaptureError, match="git_failed"):
                await private.command(("ls-files", "-z"))
            assert not commands
        finally:
            saved.rename(objects)
            private.close()

    async def test_no_template_hooks(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        template = workspace.parent / "template"
        (template / "hooks").mkdir(parents=True)
        (template / "hooks" / "post-index-change").write_text("planted")
        config = capture.Path(os.environ["HOME"]) / ".gitconfig"
        config.write_text(f"[init]\n templateDir = {template.as_posix()}\n")
        private = await capture.PrivateGitDirectory.create(workspace, clone)
        try:
            assert not list((capture.Path(private.storage.path) / "hooks").iterdir())
            await private.command(("ls-files", "-z"))
        finally:
            private.close()


class TestGitBaseline:
    async def test_baseline_provenance_with_real_git(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        (workspace / "file").write_bytes(b"modified")
        (workspace / "added").write_bytes(b"added")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None
            await recorder._check_baseline_provenance()
            (workspace / "added").write_bytes(b"replaced")
            with pytest.raises(capture.CaptureError, match="git_unsafe"):
                await recorder._check_baseline_provenance()
        finally:
            recorder.close()

    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX only: descriptors; Windows: test_private_storage_removal_failure_closes_handles"
    )
    async def test_close_releases_descriptors_when_private_removal_fails(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        await recorder.baseline()
        assert recorder.error is None and recorder.private is not None and recorder.reader is not None
        storage = recorder.private.storage
        private_path = storage.path
        descriptors = (storage.fd, storage.parent_fd, recorder.reader.fd)
        for fd in descriptors:
            os.fstat(fd)

        def fail_remove(*args, **kwargs):
            raise PermissionError("private removal failed")

        try:
            with monkeypatch.context() as patch:
                patch.setattr(capture.shutil, "rmtree", fail_remove)
                with pytest.raises(PermissionError, match="private removal failed"):
                    recorder.close()
            assert recorder.private is None and recorder.reader is None
            for fd in descriptors:
                with pytest.raises(OSError) as error:
                    os.fstat(fd)
                assert error.value.errno == errno.EBADF
            recorder.close()
        finally:
            shutil.rmtree(private_path)

    async def test_index_copy_preserves_racy_timestamp(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.private is not None
            storage = recorder.private.storage
            baseline = capture.Path(storage.path) / "baseline.index"
            before = baseline.stat()
            capture._copy_private_index(storage)
            copied = (capture.Path(storage.path) / "capture.index").stat()
            assert copied.st_mtime_ns == before.st_mtime_ns
            original = (workspace / "file").stat()
            (workspace / "file").write_text("changed!\n", newline="\n")
            os.utime(workspace / "file", ns=(original.st_atime_ns, original.st_mtime_ns))
            os.utime(baseline, ns=(original.st_mtime_ns, original.st_mtime_ns))
            result = await recorder.capture()
            assert result["status"] == "ok"
            assert result["files"][0]["path"] == "file"
            assert "changed!" in result["files"][0]["patch"]
        finally:
            recorder.close()

    async def test_git_mode_retained_buffers_are_bounded(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        for i in range(6):
            (workspace / f"large{i}").write_bytes(bytes([65 + i]) * 700_000)
        git("add", ".")
        git("commit", "-qm", "large files")
        fingerprint = capture.operator_fingerprint(workspace / "large5")
        assert fingerprint is not None
        guard = capture.CopyGuard({fingerprint}, set())
        config = WorkdirCaptureConfig(max_bytes=1_000_000, max_file_bytes=1_000_000)
        recorder = capture.GitCapture(workspace, clone, config, guard, ())
        retained_new = []
        original = guard.protect

        def spy(record, entry, **kwargs):
            retained_new.append(len(entry.content or b""))
            return original(record, entry, **kwargs)

        monkeypatch.setattr(guard, "protect", spy)
        try:
            await recorder.baseline()
            for i in range(6):
                (workspace / f"large{i}").write_bytes(bytes([97 + i]) * 700_000)
            records, _ = await recorder._list_changes(recorder.clock() + 60)
            blobs = await recorder._old_blobs(records, recorder.clock() + 60)
            limit = config.max_bytes + 2 * capture.TEXT_INPUT_LIMIT
            assert sum(len(blob.data or b"") for blob in blobs.values()) <= limit
            assert any(blob.budget_dropped for blob in blobs.values())
            result = await recorder.capture()
            assert sum(retained_new) <= limit
            entries = {entry["path"]: entry for entry in result["files"]}
            assert "large5" in entries, (
                result["status"],
                result["reason"],
                result["total_files"],
                result["omitted_files"],
            )
            assert entries["large5"]["text_omitted"] == "credential_copy"
            assert entries["large5"]["sha256"] is None
            assert any(entry.get("text_omitted") == "budget" for entry in entries.values())
        finally:
            recorder.close()

    async def test_git_mode_setup_steps_not_reported(self, locations, git_repository):
        from airedale.config.experiment import RemoveStep, RestoreStep, WriteStep
        from airedale.workdir import WorkspaceManager

        _, workspace, clone, _, _ = locations
        _, git = git_repository
        (workspace / "restored").write_text("old\n", newline="\n")
        (workspace / "removed").write_text("remove\n", newline="\n")
        git("add", "restored", "removed")
        git("commit", "-qm", "old files")
        old = git("rev-parse", "HEAD").stdout.decode().strip()
        (workspace / "restored").write_text("new\n", newline="\n")
        git("add", "restored")
        git("commit", "-qm", "new file")
        manager = WorkspaceManager(config_dir=workspace.parent)
        manager._apply_restore(workspace, RestoreStep(from_ref=old, paths=("restored",)))
        manager._apply_remove(workspace, RemoveStep(paths=("removed",)))
        manager._apply_write(workspace, WriteStep(path="written", content="setup\n"))
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert not (await recorder.capture())["files"]
            (workspace / "restored").write_text("agent\n", newline="\n")
            (workspace / "removed").write_text("back\n", newline="\n")
            (workspace / "written").write_text("agent\n", newline="\n")
            result = await recorder.capture()
            entries = {entry["path"]: entry for entry in result["files"]}
            assert set(entries) == {"restored", "removed", "written"}
            assert "-old\n+agent" in entries["restored"]["patch"]
            assert "-setup\n+agent" in entries["written"]["patch"]
            assert entries["removed"]["change"] == "added"
        finally:
            recorder.close()

    async def test_git_mode_baseline_keeps_setup_and_real_index(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        (workspace / "file").write_text("setup\n", newline="\n")
        status = git("status", "--porcelain").stdout
        index_before = (workspace / ".git" / "index").read_bytes()
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None and recorder.kept_count == 1 and recorder.private is not None
            assert (workspace / ".git" / "index").read_bytes() == index_before
            assert git("status", "--porcelain").stdout == status
            result = await recorder.private.command(("ls-files", "-s", "-z"))
            assert b"\tfile\0" in result
            (workspace / "file").write_text("agent\n", newline="\n")
            (workspace / "added").write_text("added\n", newline="\n")
            records, total = await recorder._list_changes(recorder.clock() + 60)
            assert total == 2 and [(r.path, r.status) for r in records] == [("added", "A"), ("file", "M")]
            old = await recorder._old_blobs(records, recorder.clock() + 60)
            file_record = records[1]
            assert file_record.oid is not None
            assert old[file_record.oid].data == b"setup\n" and old[file_record.oid].verified
        finally:
            recorder.close()


class TestAgentView:
    async def test_git_mode_real_index_head_exclude_unchanged(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        (workspace / "file").write_text("setup\n", newline="\n")
        git_dir = workspace / ".git"
        paths = [git_dir / "index", git_dir / "HEAD", git_dir / "info" / "exclude"]
        status = git("status", "--porcelain").stdout
        before = [path.read_bytes() for path in paths]
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert [path.read_bytes() for path in paths] == before
            assert git("status", "--porcelain").stdout == status
            (workspace / "file").write_text("agent\n", newline="\n")
            assert (await recorder.capture())["status"] == "ok"
            assert [path.read_bytes() for path in paths] == before
        finally:
            recorder.close()


class TestGitCapture:
    async def test_git_mode_added_modified_deleted(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        (workspace / "deleted").write_text("delete me\n", newline="\n")
        git("add", "deleted")
        git("commit", "-qm", "second")
        (workspace / "file").write_text("setup\n", newline="\n")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None
            (workspace / "file").write_text("agent\n", newline="\n")
            (workspace / "added").write_text("added\n", newline="\n")
            (workspace / "deleted").unlink()
            result = await recorder.capture()
            assert result["status"] == "ok", result
            entries = {e["path"]: e for e in result["files"]}
            assert {p: e["change"] for p, e in entries.items()} == {
                "added": "added",
                "deleted": "deleted",
                "file": "modified",
            }
            assert entries["file"]["patch"] == "--- a/file\n+++ b/file\n@@ -1 +1 @@\n-setup\n+agent"
            assert entries["added"]["patch"].startswith("--- /dev/null\n+++ b/added")
            assert entries["deleted"]["patch"].startswith("--- a/deleted\n+++ /dev/null")
        finally:
            recorder.close()

    async def test_git_mode_planted_commands_do_not_run(self, locations, git_repository, real_git):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        markers = {name: workspace.parent / f"marker-{name}" for name in ("clean", "process", "fsmonitor", "hook")}

        def command(name, *, content="cat"):
            script = workspace.parent / f"command-{name}"
            script.write_text(
                f"#!/bin/sh\nprintf x > {shlex.quote(markers[name].as_posix())}\n{content}\n", newline="\n"
            )
            script.chmod(0o700)
            return f"sh {shlex.quote(script.as_posix())}"

        clean = command("clean")
        process = command("process", content="exit 1")
        monitor = command("fsmonitor", content="exit 0")
        hooks = workspace.parent / "planted-hooks"
        hooks.mkdir()
        hook = hooks / "post-index-change"
        hook.write_text(f"#!/bin/sh\nprintf x > {shlex.quote(markers['hook'].as_posix())}\n", newline="\n")
        hook.chmod(0o700)
        git("config", "filter.evil.clean", clean)
        git("config", "filter.Ev.il.process", process)
        git("config", "core.fsmonitor", monitor)
        git("config", "core.hooksPath", str(hooks))
        (workspace / ".gitattributes").write_text("one filter=evil\ntwo filter=Ev.il\n", newline="\n")
        (workspace / "one").write_text("one")
        (workspace / "two").write_text("two")
        git("add", "one")
        git("status", "--porcelain")
        subprocess.run([real_git, "add", "two"], cwd=workspace, capture_output=True, check=False)
        assert all(path.exists() for path in markers.values())
        for path in markers.values():
            path.unlink()
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None
            (workspace / "file").write_text("agent\n", newline="\n")
            result = await recorder.capture()
            assert result["status"] == "ok", result
            assert not any(path.exists() for path in markers.values())
        finally:
            recorder.close()

    async def test_git_mode_race_injection(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        marker = workspace.parent / "injected-marker"
        script = workspace.parent / "injected-filter"
        script.write_text(f"#!/bin/sh\nprintf x > {shlex.quote(marker.as_posix())}\ncat\n", newline="\n")
        script.chmod(0o700)
        filter_command = f"sh {shlex.quote(script.as_posix())}"
        git("config", "filter.injected.clean", filter_command)
        (workspace / ".gitattributes").write_text("* filter=injected\n", newline="\n")
        (workspace / "positive").write_text("control")
        git("add", "positive")
        assert marker.exists()
        marker.unlink()

        def inject(args):
            git("config", "filter.injected.clean", filter_command)
            (workspace / ".gitattributes").write_text("* filter=injected\n", newline="\n")

        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), command_hook=inject
        )
        try:
            await recorder.baseline()
            assert recorder.error is None
            (workspace / "file").write_text("agent\n", newline="\n")
            assert (await recorder.capture())["status"] == "ok"
            assert not marker.exists()
        finally:
            recorder.close()

    async def test_git_mode_tracked_submodule_not_checked(self, locations, git_repository, real_git):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        source = workspace.parent / "subsource"
        source.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def subgit(directory, *args):
            return subprocess.run([real_git, *args], cwd=directory, env=env, check=True, capture_output=True)

        subgit(source, "init", "-q")
        subgit(source, "config", "user.name", "Test")
        subgit(source, "config", "user.email", "test@example.invalid")
        (source / "inner").write_text("original")
        subgit(source, "add", "inner")
        subgit(source, "commit", "-qm", "initial")
        git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "sub")
        git("commit", "-qm", "submodule")
        marker = workspace.parent / "submodule-marker"
        script = workspace.parent / "submodule-monitor"
        script.write_text(f"#!/bin/sh\nprintf x > {shlex.quote(marker.as_posix())}\n", newline="\n")
        script.chmod(0o700)
        subgit(workspace / "sub", "config", "core.fsmonitor", f"sh {shlex.quote(script.as_posix())}")
        (workspace / "sub" / "inner").write_text("modified")
        git("add", "-A")
        assert marker.exists()
        marker.unlink()
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None
            (workspace / "sub" / "inner").write_text("agent change")
            result = await recorder.capture()
            assert result["status"] == "ok", result
            assert all(not e["path"].startswith("sub") for e in result["files"])
            assert not marker.exists()
            subgit(workspace / "sub", "add", "inner")
            subgit(
                workspace / "sub",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "new commit",
            )
            marker.unlink(missing_ok=True)
            result = await recorder.capture()
            assert result["status"] == "ok", result
            assert all(not e["path"].startswith("sub") for e in result["files"])
            assert not marker.exists()
        finally:
            recorder.close()

    @pytest.mark.parametrize("budget", [False, True])
    async def test_git_mode_unconfirmed_names_are_dropped(
        self, locations, git_repository, real_git, monkeypatch, budget
    ):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        (workspace / ".gitignore").write_text("d/link\n", newline="\n")
        git("add", ".gitignore")
        git("commit", "-qm", "ignore link")
        (workspace / "d").mkdir()
        outside = workspace.parent / "outside"
        outside.mkdir()
        (outside / "marker").write_text("outside marker")
        _make_test_link(workspace / "d" / "link", outside, directory=True)
        wrapper = fake_exe(
            workspace.parent / "git-wrapper",
            "import subprocess,sys\n"
            f"result = subprocess.run([{real_git!r}, *sys.argv[1:]], stdout=subprocess.PIPE)\n"
            "sys.stdout.buffer.write(result.stdout)\n"
            "if 'ls-files' in sys.argv and '--others' in sys.argv:\n"
            " sys.stdout.buffer.write(b'd/outside-name\\0d/outside-repo/\\0d/link/\\0')\n"
            "sys.exit(result.returncode)\n",
        )
        monkeypatch.setattr(capture.shutil, "which", lambda name: str(wrapper) if name == "git" else None)
        config = WorkdirCaptureConfig(max_bytes=4096, max_file_bytes=4096) if budget else WorkdirCaptureConfig()
        recorder = capture.GitCapture(workspace, clone, config, capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None
            if budget:
                (workspace / "a1.txt").write_text("x" * 3000)
                (workspace / "a2.txt").write_text("y" * 3000)
            else:
                (workspace / "valid").write_text("safe")
            result = await recorder.capture()
            assert result["status"] == "partial" and result["reason"] == "changed_during_capture", result
            assert result["omitted_files"] == 3
            serialized = json.dumps(result)
            assert "outside-name" not in serialized and "outside-repo" not in serialized and "d/link" not in serialized
            report_status = capture.write_failed_run_report(result)
            if os.name == "nt":
                assert report_status == "not_written"
            else:
                assert report_status == "written"
                report_dir = capture.Path(os.environ["AIREDALE_OUTPUT_DIR"])
                (report,) = list(report_dir.iterdir())
                assert "outside-name" not in report.read_text() and "outside-repo" not in report.read_text()
                assert "d/link" not in report.read_text()
            if budget:
                entries = {entry["path"]: entry for entry in result["files"]}
                assert "patch" in entries["a1.txt"] and entries["a2.txt"]["text_omitted"] == "budget"
        finally:
            recorder.close()

    async def test_git_mode_copy_guard(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        secret = workspace.parent / "auth.json"
        secret.write_text("synthetic credential")
        fp = capture.operator_fingerprint(secret)
        assert fp is not None
        guard = capture.CopyGuard({fp}, set())
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), guard, capture.exclusion_entries("codex", (), ())
        )
        try:
            await recorder.baseline()
            (workspace / "copy").write_text("synthetic credential")
            os.link(secret, workspace / "hardlink")
            home = workspace / ".dd-ai-devx-codex-home"
            home.mkdir()
            (home / "auth.json").write_text("refreshed credential")
            (workspace / "refreshed").write_text("refreshed credential")
            result = await recorder.capture()
            assert result["status"] == "ok", result
            assert {e["path"] for e in result["files"]} == {"copy", "hardlink", "refreshed"}
            for entry in result["files"]:
                assert entry["text_omitted"] == "credential_copy"
                assert entry["size"] is entry["sha256"] is entry["binary"] is None
            assert "synthetic credential" not in json.dumps(result) and fp[1] not in json.dumps(result)
            assert "refreshed credential" not in json.dumps(result)
        finally:
            recorder.close()

    @pytest.mark.parametrize("change", ["deleted", "modified"])
    async def test_git_mode_normalized_baseline_credential(self, locations, git_repository, change):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("config", "core.autocrlf", "true")
        operator = workspace.parent / "operator"
        operator.mkdir()
        secret = b"synthetic credential\r\nsecond line\r\n"
        (operator / "auth.json").write_bytes(secret)
        (workspace / "copy").write_bytes(secret)
        git("add", "copy")
        git("commit", "-qm", "credential copy")
        guard = capture.CopyGuard.baseline(operator, workspace.parent / "no-pi")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), guard, ())
        try:
            await recorder.baseline()
            assert recorder.error is None
            if change == "deleted":
                (workspace / "copy").unlink()
            else:
                (workspace / "copy").write_bytes(b"ordinary text\n")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert result["status"] == "ok" and entry["change"] == change
            assert entry["text_omitted"] == "credential_copy"
            assert entry["size"] is entry["sha256"] is entry["binary"] is None
            assert "patch" not in entry and "synthetic credential" not in json.dumps(result)
        finally:
            recorder.close()

    @pytest.mark.parametrize("scenario", ["deleted", "modified", "nested_macro", "attributes_after_baseline"])
    async def test_git_mode_working_tree_encoding_copy(self, locations, git_repository, monkeypatch, scenario):
        root, workspace, clone, _, _ = locations
        _, git = git_repository
        operator = root / "operator"
        operator.mkdir()
        secret = b"ABCDabcd"
        converted = secret.decode("utf-16le").encode("utf-8")
        (operator / "auth.json").write_bytes(secret)
        relative = "sub/copy" if scenario == "nested_macro" else "copy"
        copy = workspace / relative
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(secret)
        git("add", relative)
        git("commit", "-qm", "credential copy")
        if scenario == "nested_macro":
            (workspace / ".gitattributes").write_text("[attr]enc text working-tree-encoding=UTF-16LE\n", newline="\n")
            (copy.parent / ".gitattributes").write_text("copy enc\n", newline="\n")
        elif scenario != "attributes_after_baseline":
            (workspace / ".gitattributes").write_text("copy text working-tree-encoding=UTF-16LE\n", newline="\n")
        reports = root / "reports"
        monkeypatch.setenv("AIREDALE_OUTPUT_DIR", str(reports))
        commands = []
        guard = capture.CopyGuard.baseline(operator, root / "no-pi")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), guard, (), command_hook=commands.append)
        try:
            await recorder.baseline()
            assert recorder.error is None
            if scenario == "attributes_after_baseline":
                (workspace / ".gitattributes").write_text("copy text working-tree-encoding=UTF-16LE\n", newline="\n")
            if scenario == "modified":
                copy.write_bytes(b"ordinary text\n")
            else:
                copy.unlink()
            result = await recorder.capture()
            assert result["status"] == "ok", result
            entry = next(item for item in result["files"] if item["path"] == relative)
            assert entry["text_omitted"] == "credential_copy"
            assert entry["size"] is entry["sha256"] is entry["binary"] is None
            assert "patch" not in entry
            assert any(command[:3] == ("--no-pager", "add", "--refresh") for command in commands)
            report_status = capture.write_failed_run_report(result)
            outputs = [json.dumps(result, ensure_ascii=False).encode()]
            if os.name == "nt":
                assert report_status == "not_written"
            else:
                assert report_status == "written"
                (report,) = reports.iterdir()
                outputs.append(report.read_bytes())
            for output in outputs:
                for value in (
                    secret,
                    converted,
                    hashlib.sha256(secret).hexdigest().encode(),
                    hashlib.sha256(converted).hexdigest().encode(),
                ):
                    assert value not in output
        finally:
            recorder.close()

    async def test_git_mode_large_crlf_credential_variant(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("config", "core.autocrlf", "false")
        operator = workspace.parent / "operator"
        operator.mkdir()
        (operator / "auth.json").write_bytes(b"\n" * capture.FINGERPRINT_LIMIT)
        (workspace / "copy").write_bytes(b"\r\n" * capture.FINGERPRINT_LIMIT)
        git("add", "copy")
        git("commit", "-qm", "credential variant")
        guard = capture.CopyGuard.baseline(operator, workspace.parent / "no-pi")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), guard, ())
        try:
            await recorder.baseline()
            assert recorder.error is None
            (workspace / "copy").unlink()
            result = await recorder.capture()
            (entry,) = result["files"]
            assert result["status"] == "ok" and entry["text_omitted"] == "credential_copy"
            assert entry["size"] is entry["sha256"] is entry["binary"] is None and "patch" not in entry
        finally:
            recorder.close()

    async def test_git_mode_deleted_write_target_copy_guard(self, locations, git_repository):
        from airedale.config.experiment import WriteStep
        from airedale.workdir import WorkspaceManager

        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("config", "core.autocrlf", "true")
        source = workspace.parent / "auth.json"
        source.write_bytes(b"credential\r\n")
        alias = workspace.parent / "auth-alias"
        _make_test_link(alias, source)
        (workspace / "real").mkdir()
        _make_test_link(workspace / "alias", workspace / "real", directory=True)
        WorkspaceManager(config_dir=workspace.parent)._apply_write(
            workspace, WriteStep(path="alias/copy", source_path=str(alias))
        )
        fingerprint = capture.operator_fingerprint(source)
        assert fingerprint is not None
        guard = capture.CopyGuard({fingerprint}, set())
        reader = WorkspaceReader(workspace)
        try:
            guard.remember_write_target(reader, workspace, "alias/copy")
        finally:
            reader.close()
        assert guard.write_targets == {"real/copy"}
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), guard, ())
        try:
            await recorder.baseline()
            (workspace / "real" / "copy").unlink()
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["path"] == "real/copy" and entry["change"] == "deleted"
            assert entry["text_omitted"] == "credential_copy"
            assert entry["size"] is entry["sha256"] is entry["binary"] is None
        finally:
            recorder.close()


class TestChangesAndTexts:
    async def test_git_mode_one_line_change_in_large_file(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        lines = [f"line {i:05}\n" for i in range(10000)]
        (workspace / "file").write_text("".join(lines), newline="\n")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            lines[5000] = "changed\n"
            (workspace / "file").write_text("".join(lines), newline="\n")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert result["status"] == "ok" and "-line 05000\n+changed" in entry["patch"]
        finally:
            recorder.close()

    @pytest.mark.parametrize("replacement", ["directory", "file"])
    async def test_git_mode_file_and_directory_replacements(self, locations, git_repository, replacement):
        _, workspace, clone, _, _ = locations
        if replacement == "directory":
            (workspace / "item").write_text("old\n", newline="\n")
        else:
            (workspace / "item").mkdir()
            (workspace / "item" / "child").write_text("old\n", newline="\n")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            if replacement == "directory":
                (workspace / "item").unlink()
                (workspace / "item").mkdir()
                (workspace / "item" / "child").write_text("new\n", newline="\n")
            else:
                (workspace / "item" / "child").unlink()
                (workspace / "item").rmdir()
                (workspace / "item").write_text("new\n", newline="\n")
            result = await recorder.capture()
            assert result["status"] == "ok", result
            entries = {e["path"]: e for e in result["files"]}
            assert entries["item"]["change"] == ("deleted" if replacement == "directory" else "added")
            assert entries["item/child"]["change"] == ("added" if replacement == "directory" else "deleted")
            assert all("patch" in e for e in entries.values())
        finally:
            recorder.close()

    async def test_git_mode_directory_deleted(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        (workspace / "dir").mkdir()
        for name in ("one", "two"):
            (workspace / "dir" / name).write_text(name + "\n", newline="\n")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            shutil.rmtree(workspace / "dir")
            result = await recorder.capture()
            assert result["status"] == "ok", result
            assert {e["path"] for e in result["files"]} == {"dir/one", "dir/two"}
            assert all(e["change"] == "deleted" and "-" in e["patch"] for e in result["files"])
        finally:
            recorder.close()

    @pytest.mark.parametrize("replace_with_file", [True, False])
    async def test_git_mode_link_replacement(self, locations, git_repository, replace_with_file):
        _, workspace, clone, _, _ = locations
        link = workspace / "link"
        _make_test_link(link, "old")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            link.unlink()
            if replace_with_file:
                link.write_text("new")
            else:
                _make_test_link(link, "new")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["change"] == ("type_changed" if replace_with_file else "modified")
            assert entry["text_omitted"] == "not_a_file" and "patch" not in entry
        finally:
            recorder.close()

    async def test_git_mode_sha256_object_format(self, locations, real_git):
        _, workspace, clone, _, _ = locations
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def git(*args):
            return subprocess.run([real_git, *args], cwd=workspace, env=env, check=True, capture_output=True)

        git("init", "-q", "--object-format=sha256")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (workspace / "file").write_text("old\n", newline="\n")
        git("add", "file")
        git("commit", "-qm", "baseline")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.error is None and recorder.private is not None
            assert recorder.private.snapshot["extensions.objectformat"] == "sha256"
            (workspace / "file").write_text("new\n", newline="\n")
            result = await recorder.capture()
            assert result["status"] == "ok" and "-old\n+new" in result["files"][0]["patch"]
        finally:
            recorder.close()

    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX only: executable mode bits; Windows: not applicable, core.filemode is false"
    )
    async def test_git_mode_mode_only(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        (workspace / "file").chmod(0o644)
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "file").chmod(0o755)
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["change"] == "modified" and entry["text_omitted"] == "no_text_change"
        finally:
            recorder.close()

    async def test_git_mode_crlf_unchanged_and_changed(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("config", "core.autocrlf", "true")
        (workspace / "file").write_bytes(b"old\r\n")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            result = await recorder.capture()
            assert result["status"] == "ok" and result["files"] == []
            (workspace / "file").write_bytes(b"new\r\n")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["patch"] == "--- a/file\n+++ b/file\n@@ -1 +1 @@\n-old\n+new"
        finally:
            recorder.close()

    async def test_git_mode_split_index_in_user_config(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        global_config = capture.Path(os.environ["HOME"]) / ".gitconfig"
        global_config.write_text("[core]\n splitIndex = true\n", newline="\n")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "file").write_text("agent\n", newline="\n")
            result = await recorder.capture()
            assert result["status"] == "ok" and result["files"][0]["change"] == "modified"
        finally:
            recorder.close()

    async def test_git_mode_user_ignore_and_attributes_ignored(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        home = capture.Path(os.environ["HOME"])
        default_ignore = capture.Path(os.environ["XDG_CONFIG_HOME"]) / "git" / "ignore"
        default_ignore.parent.mkdir(parents=True, exist_ok=True)
        default_ignore.write_text("default-ignore.txt\n", newline="\n")
        custom_ignore = home / "global-ignore"
        custom_ignore.write_text("custom-ignore.txt\n", newline="\n")
        (default_ignore.parent / "attributes").write_text("*.txt -text\n", newline="\n")
        (home / ".gitconfig").write_text(
            f"[core]\n excludesFile = {custom_ignore.as_posix()}\n autocrlf = true\n", newline="\n"
        )
        (workspace / "tracked.txt").write_bytes(b"before\r\n")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "default-ignore.txt").write_text("one\n", newline="\n")
            (workspace / "custom-ignore.txt").write_text("two\n", newline="\n")
            (workspace / "tracked.txt").write_bytes(b"after\r\n")
            records, _ = await recorder._list_changes(recorder.clock() + 60)
            tracked = next(record for record in records if record.path == "tracked.txt")
            assert tracked.oid is not None
            blobs = await recorder._old_blobs(records, recorder.clock() + 60)
            assert blobs[tracked.oid].data == b"before\r\n"
            result = await recorder.capture()
            assert result["status"] == "ok", result
            assert {e["path"] for e in result["files"]} == {"default-ignore.txt", "custom-ignore.txt", "tracked.txt"}
        finally:
            recorder.close()

    async def test_git_mode_hostile_variables(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        marker = workspace.parent / "hostile-marker"
        monkeypatch.setenv("GIT_DIR", str(workspace.parent / "wrong"))
        monkeypatch.setenv("GIT_INDEX_FILE", str(workspace.parent / "wrong-index"))
        monkeypatch.setenv("GIT_EXTERNAL_DIFF", f"touch {marker}")
        monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'filter.evil.clean=touch hostile'")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "file").write_text("agent\n", newline="\n")
            result = await recorder.capture()
            assert result["status"] == "ok" and result["files"][0]["change"] == "modified"
            assert not marker.exists()
        finally:
            recorder.close()

    async def test_git_mode_nested_repository(self, locations, git_repository, real_git):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            nested = workspace / "nested"
            nested.mkdir()
            subprocess.run([real_git, "init", "-q"], cwd=nested, check=True, capture_output=True)
            (nested / "file").write_text("hidden")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["path"] == "nested" and entry["kind"] == "other" and entry["text_omitted"] == "not_a_file"
        finally:
            recorder.close()

    async def test_git_mode_empty_baseline_new_file(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("rm", "file")
        git("commit", "-qm", "empty")
        commands = []
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), command_hook=commands.append
        )
        try:
            await recorder.baseline()
            assert recorder.error is None and recorder.kept_count == 0
            (workspace / "new").write_text("added")
            commands.clear()
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["path"] == "new" and entry["change"] == "added"
            assert not any("--refresh" in command for command in commands)
        finally:
            recorder.close()

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: newline in file name; Windows: test_unsafe_names_refused")
    async def test_git_mode_control_name(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "file\nname").write_text("new")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["text_omitted"] == "control_name" and "patch" not in entry
        finally:
            recorder.close()


class TestGitExclusions:
    async def test_git_mode_exclusions(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        (workspace / "private").mkdir()
        (workspace / "private" / "tracked").write_text("original")
        git("add", "private/tracked")
        git("commit", "-qm", "tracked")
        commands = []
        exclusions = capture.exclusion_entries("claude", ("/skills/staged",), ("private",))
        recorder = capture.GitCapture(
            workspace,
            clone,
            WorkdirCaptureConfig(),
            capture.CopyGuard(set(), set()),
            exclusions,
            command_hook=commands.append,
        )
        try:
            await recorder.baseline()
            records = []
            original_consume = capture.consume_nul

            async def record_output(child, accept):
                def record(value):
                    records.append(value)
                    accept(value)

                await original_consume(child, record)

            monkeypatch.setattr(capture, "consume_nul", record_output)
            for name in (
                "private/tracked",
                "PRIVATE/untracked",
                ".dd-ai-devx-codex-home/auth.json",
                ".claude/skills/staged/SKILL.md",
                ".claude/skills/repo/SKILL.md",
            ):
                path = workspace / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("agent")
            result = await recorder.capture()
            assert result["status"] == "ok", result
            assert [e["path"] for e in result["files"]] == [".claude/skills/repo/SKILL.md"]
            assert b".claude/skills/repo/SKILL.md" in records
            assert not any(
                b"private/" in item.lower()
                or b".dd-ai-devx-codex-home" in item.lower()
                or b".claude/skills/staged" in item.lower()
                for item in records
            )
            add_commands = [cmd for cmd in commands if "add" in cmd]
            assert len(add_commands) == 2 and all(
                any(x.startswith("--pathspec-from-file=") for x in cmd) for cmd in add_commands
            )
            for command in (cmd for cmd in commands if "diff-files" in cmd or "--others" in cmd):
                assert ":(exclude,icase,literal)private" in command
        finally:
            recorder.close()

    async def test_git_mode_excluded_gitignore_rule_applies(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (".gitignore",)
        )
        try:
            await recorder.baseline()
            (workspace / ".gitignore").write_text("hidden\n", newline="\n")
            (workspace / "hidden").write_text("secret")
            (workspace / "visible").write_text("yes")
            result = await recorder.capture()
            assert [e["path"] for e in result["files"]] == ["visible"]
            assert "hidden" not in json.dumps(result)
        finally:
            recorder.close()

    @pytest.mark.skipif(sys.platform != "darwin", reason="macOS filename semantics required")
    async def test_git_mode_decomposed_tracked_name_excluded(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        decomposed = "cafe\N{COMBINING ACUTE ACCENT}"
        git("config", "core.precomposeunicode", "false")
        path = workspace / decomposed / "tracked"
        path.parent.mkdir()
        path.write_text("original")
        git("add", f"{decomposed}/tracked")
        git("commit", "-qm", "decomposed")
        tree = git("ls-tree", "-r", "-z", "HEAD").stdout
        line = next(item for item in tree.split(b"\0") if item.endswith(os.fsencode(f"{decomposed}/tracked")))
        original_oid = line.split(b" ")[2].split(b"\t")[0]
        git("config", "core.precomposeunicode", "true")
        path.write_text("setup")
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ("café",)
        )
        try:
            await recorder.baseline()
            assert recorder.error is None and recorder.private is not None
            specs = (capture.Path(recorder.private.storage.path) / "pathspecs").read_bytes()
            assert b":(exclude,literal)" + os.fsencode(f"{decomposed}/tracked") + b"\0" in specs
            index = await recorder.private.command(("ls-files", "-s", "-z"))
            tracked = next(item for item in index.split(b"\0") if item.endswith(os.fsencode(f"{decomposed}/tracked")))
            assert tracked.split(b" ")[1] == original_oid
            path.write_text("agent")
            result = await recorder.capture()
            assert not result["files"]
        finally:
            recorder.close()

    @pytest.mark.skipif(sys.platform != "darwin", reason="macOS filename semantics required")
    async def test_git_mode_unicode_macos(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("config", "core.precomposeunicode", "true")
        recorder = capture.GitCapture(
            workspace,
            clone,
            WorkdirCaptureConfig(),
            capture.CopyGuard(set(), set()),
            ("café", "nai\N{COMBINING DIAERESIS}ve"),
        )
        try:
            await recorder.baseline()
            assert recorder.private is not None
            (workspace / "cafe\N{COMBINING ACUTE ACCENT}").mkdir()
            (workspace / "cafe\N{COMBINING ACUTE ACCENT}" / "file").write_text("hidden")
            (workspace / "naïve").mkdir()
            (workspace / "naïve" / "file").write_text("hidden")
            (workspace / "re\N{COMBINING ACUTE ACCENT}sumé").write_text("visible")
            specs = (capture.Path(recorder.private.storage.path) / "pathspecs").read_bytes()
            assert ":(exclude,icase,literal)naïve".encode() in specs
            result = await recorder.capture()
            assert [(e["path"], e["change"]) for e in result["files"]] == [("résumé", "added")]
        finally:
            recorder.close()

    @pytest.mark.skipif(sys.platform != "linux", reason="Linux filename semantics required")
    async def test_git_mode_unicode_linux(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        _, git = git_repository
        git("config", "core.precomposeunicode", "true")
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ("café",)
        )
        try:
            await recorder.baseline()
            for name in ("café", "cafe\N{COMBINING ACUTE ACCENT}"):
                (workspace / name).mkdir()
                (workspace / name / "file").write_text("content")
            result = await recorder.capture()
            assert [e["path"] for e in result["files"]] == ["cafe\N{COMBINING ACUTE ACCENT}/file"]
        finally:
            recorder.close()


class TestGitCaptureSwap:
    @pytest.mark.parametrize(
        "stage,replacement",
        [
            ("before_read", "link"),
            ("before_open", "link"),
            ("before_open", "directory"),
            ("after_open", "link"),
            ("after_open", "directory"),
        ],
    )
    async def test_git_mode_swap(self, locations, git_repository, stage, replacement):
        _, workspace, clone, _, _ = locations
        outside = workspace.parent / "outside"
        outside.mkdir()
        (outside / "outside-name").write_text("outside marker")
        (workspace / "d").mkdir()
        (workspace / "d" / "f").write_text("baseline")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "d" / "f").write_text("inside")
            done = False

            def hook(phase, name):
                nonlocal done
                if not done and phase == stage and (name == "d" or name == "d/f"):
                    done = True
                    (workspace / "d").rename(workspace / "moved")
                    if replacement == "link":
                        _make_test_link(workspace / "d", outside, directory=True)
                    else:
                        outside.rename(workspace / "d")

            assert recorder.reader is not None
            recorder.reader.hook = hook
            recorder.hook = hook
            result = await recorder.capture()
            assert done and "outside marker" not in str(result) and "outside-name" not in str(result)
            if stage != "after_open":
                assert result["status"] == "partial" and result["reason"] == "changed_during_capture"
                assert result["omitted_files"] == 1 and not result["files"]
            else:
                (entry,) = result["files"]
                assert entry["path"] == "d/f" and "+inside" in entry["patch"]
        finally:
            recorder.close()

    async def test_git_mode_under_load(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        outside = workspace.parent / "outside"
        outside.mkdir()
        (outside / "outside-name").write_text("outside marker")
        (workspace / "d").mkdir()
        (workspace / "d" / "f").write_text("baseline")
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        await recorder.baseline()
        (workspace / "d" / "f").write_text("inside")
        stop = threading.Event()
        failures = []

        def swap():
            while not stop.is_set():
                try:
                    retry_windows_access(lambda: (workspace / "d").rename(workspace / "moved"))
                    _make_test_link(workspace / "d", outside, directory=True)
                    retry_windows_access(lambda: _remove_test_link(workspace / "d", directory=True))
                    retry_windows_access(lambda: (workspace / "moved").rename(workspace / "d"))
                except OSError as exc:
                    failures.append(exc)
                    break

        thread = threading.Thread(target=swap)
        thread.start()
        try:
            until = time.monotonic() + 2
            while time.monotonic() < until:
                result = await recorder.capture()
                assert "outside marker" not in str(result) and "outside-name" not in str(result)
        finally:
            stop.set()
            thread.join()
            recorder.close()
        assert not failures

    @pytest.mark.parametrize("removed", [False, True], ids=["replaced", "removed"])
    async def test_git_mode_root_identity(self, locations, git_repository, monkeypatch, removed):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            workspace.rename(workspace.parent / "old")
            if not removed:
                workspace.mkdir()
            assert recorder.reader is not None and recorder.private is not None
            monkeypatch.setattr(recorder.reader, "read_stat", lambda *args, **kwargs: pytest.fail("unexpected read"))
            monkeypatch.setattr(recorder.private, "command", lambda *args, **kwargs: pytest.fail("unexpected git"))
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "changed_during_capture"
        finally:
            recorder.close()


class TestLimits:
    @pytest.mark.parametrize("mode", ["files", "git"])
    async def test_max_files_through_capture(self, locations, git_repository, mode):
        _, workspace, clone, _, _ = locations
        config = WorkdirCaptureConfig(max_files=3)
        guard = capture.CopyGuard(set(), set())
        recorder = (
            capture.GitCapture(workspace, clone, config, guard, ())
            if mode == "git"
            else capture.FilesCapture(workspace, config, guard, ())
        )
        try:
            await recorder.baseline()
            for i in range(10):
                (workspace / f"f{i}").write_text("text")
            result = await recorder.capture()
            assert result["status"] == "ok" and result["total_files"] == 10
            assert len(result["files"]) == 3 and result["omitted_files"] == 7 and result["truncated"]
        finally:
            recorder.close()

    @pytest.mark.parametrize("mode", ["files", "git"])
    async def test_length_bound(self, locations, git_repository, mode):
        _, workspace, clone, _, _ = locations
        config = WorkdirCaptureConfig(max_files=100, max_bytes=4096, max_file_bytes=4096)
        guard = capture.CopyGuard(set(), set())
        recorder = (
            capture.GitCapture(workspace, clone, config, guard, ())
            if mode == "git"
            else capture.FilesCapture(workspace, config, guard, ())
        )
        try:
            await recorder.baseline()
            for i in range(20):
                (workspace / f"f{i:02}").write_text("é" * 500)
            result = await recorder.capture()
            assert result["status"] == "ok" and result["truncated"]
            assert len(json.dumps(result, ensure_ascii=True)) <= 4096
            assert result["total_files"] == 20
        finally:
            recorder.close()


class TestGitCaptureTime:
    async def test_git_mode_timeout_keeps_final_results(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        clock = [0.0]
        secret = workspace.parent / "auth.json"
        secret.write_text("secret")
        fingerprint = capture.operator_fingerprint(secret)
        assert fingerprint is not None

        def hook(phase, name):
            if phase == "before_text" and name == "c":
                clock[0] = 60.0

        recorder = capture.GitCapture(
            workspace,
            clone,
            WorkdirCaptureConfig(),
            capture.CopyGuard({fingerprint}, set()),
            (),
            hook=hook,
            clock=lambda: clock[0],
        )
        try:
            await recorder.baseline()
            (workspace / "a").write_text("secret")
            _make_test_link(workspace / "b", "missing")
            (workspace / "c").write_text("ordinary")
            result = await recorder.capture()
            entries = {e["path"]: e for e in result["files"]}
            assert result["status"] == "partial" and result["reason"] == "timeout"
            assert entries["a"]["text_omitted"] == "credential_copy"
            assert entries["b"]["text_omitted"] == "not_a_file"
            assert entries["c"]["text_omitted"] == "timeout" and entries["c"]["size"] == 8
        finally:
            recorder.close()

    async def test_git_mode_changed_during_capture_has_priority(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        clock = [0.0]
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            (workspace / "file").write_text("changed")
            (workspace / "other").write_text("text")

            def hook(phase, name):
                if phase == "before_read" and name == "file":
                    (workspace / "file").unlink()
                if phase == "before_text":
                    clock[0] = 60.0

            recorder.hook = hook
            result = await recorder.capture()
            assert result["status"] == "partial" and result["reason"] == "changed_during_capture"
            assert any(e.get("text_omitted") == "timeout" for e in result["files"])
        finally:
            recorder.close()

    async def test_git_mode_full_budget_then_timeout(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        clock = [0.0]

        def hook(phase, name):
            if phase == "before_text" and name == "f1":
                clock[0] = 60.0

        config = WorkdirCaptureConfig(max_bytes=4096, max_file_bytes=4096)
        recorder = capture.GitCapture(
            workspace, clone, config, capture.CopyGuard(set(), set()), (), hook=hook, clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            for i in range(4):
                (workspace / f"f{i}").write_text("x" * 3000)
            result = await recorder.capture()
            assert result["status"] == "partial" and result["reason"] == "timeout"
            assert len(json.dumps(result, ensure_ascii=True)) <= 4096
            assert result["files"][1]["text_omitted"] == "timeout"
        finally:
            recorder.close()

    async def test_git_mode_timeout_before_confirmation(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        clock = [0.0]

        def hook(phase, name):
            if phase == "before_confirmation":
                clock[0] = 60.0

        recorder = capture.GitCapture(
            workspace,
            clone,
            WorkdirCaptureConfig(),
            capture.CopyGuard(set(), set()),
            (),
            hook=hook,
            clock=lambda: clock[0],
        )
        try:
            await recorder.baseline()
            (workspace / "new").write_text("content")
            result = await recorder.capture()
            assert result["status"] == "partial" and result["reason"] == "timeout", result
            assert result["total_files"] == result["omitted_files"] == 1 and not result["files"]
        finally:
            recorder.close()

    async def test_git_mode_timeout_before_guard(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        clock = [0.0]

        def hook(phase, name):
            if phase == "before_guard":
                clock[0] = 60.0

        recorder = capture.GitCapture(
            workspace,
            clone,
            WorkdirCaptureConfig(),
            capture.CopyGuard(set(), set()),
            (),
            hook=hook,
            clock=lambda: clock[0],
        )
        try:
            await recorder.baseline()
            (workspace / "file").write_text("changed")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert result["status"] == "partial" and result["reason"] == "timeout"
            assert entry["text_omitted"] == "timeout" and entry["size"] is entry["sha256"] is entry["binary"] is None
        finally:
            recorder.close()

    async def test_git_mode_timeout_in_listing(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        clock = [0.0]
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            (workspace / "file").write_text("changed")
            assert recorder.private is not None

            def hook(args):
                if "diff-files" in args:
                    clock[0] = 60.0

            recorder.private.hook = hook
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "timeout" and not result["files"]
        finally:
            recorder.close()

    async def test_git_mode_slow_patch_then_new_worker(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        pids = []
        original_start = capture.PatchWorker._start

        async def spy(worker):
            await original_start(worker)
            pids.append(worker.last_pid)

        monkeypatch.setattr(capture.PatchWorker, "_start", spy)
        lines = [f"line {i:05}\n" for i in range(20000)]
        (workspace / "file").write_text("".join(lines), newline="\n")
        (workspace / "z").write_text("old\n", newline="\n")
        recorder = capture.GitCapture(
            workspace,
            clone,
            WorkdirCaptureConfig(max_file_bytes=1000000, max_bytes=1000000),
            capture.CopyGuard(set(), set()),
            (),
        )
        try:
            await recorder.baseline()
            for i in range(0, len(lines), 2):
                lines[i], lines[i + 1] = lines[i + 1], lines[i]
            (workspace / "file").write_text("".join(lines), newline="\n")
            (workspace / "z").write_text("new\n", newline="\n")
            start = time.monotonic()
            result = await recorder.capture()
            assert time.monotonic() - start < 3.0
            entries = {e["path"]: e for e in result["files"]}
            assert entries["file"]["text_omitted"] == "too_slow" and entries["file"]["size"] is not None
            assert "patch" not in entries["file"] and "patch" in entries["z"]
            assert len(pids) == 2 and pids[0] != pids[1]
            for pid in pids:
                assert pid is not None
                assert_reaped(pid)
        finally:
            recorder.close()

    async def test_git_mode_capture_deadline_during_patch(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        lines = [f"line {i:05}\n" for i in range(20000)]
        (workspace / "file").write_text("".join(lines), newline="\n")
        anchor: list[float | None] = [None]

        def clock():
            return 0.0 if anchor[0] is None else 59.5 + time.monotonic() - anchor[0]

        def hook(phase, name):
            if phase == "before_text" and anchor[0] is None:
                anchor[0] = time.monotonic()

        recorder = capture.GitCapture(
            workspace,
            clone,
            WorkdirCaptureConfig(max_file_bytes=1000000, max_bytes=1000000),
            capture.CopyGuard(set(), set()),
            (),
            hook=hook,
            clock=clock,
        )
        try:
            await recorder.baseline()
            for i in range(0, len(lines), 2):
                lines[i], lines[i + 1] = lines[i + 1], lines[i]
            (workspace / "file").write_text("".join(lines), newline="\n")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert result["status"] == "partial" and result["reason"] == "timeout"
            assert entry["text_omitted"] == "timeout" and entry["size"] is not None and "patch" not in entry
        finally:
            recorder.close()


class TestVerifiedBytes:
    async def test_git_mode_change_between_listing_and_read(self, locations, git_repository):
        import hashlib

        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "file").write_text("first\n", newline="\n")

            def hook(phase, name):
                if phase == "before_read" and name == "file":
                    (workspace / "file").write_text("second\n", newline="\n")

            recorder.hook = hook
            result = await recorder.capture()
            (entry,) = result["files"]
            assert entry["size"] == len(b"second\n") and entry["sha256"] == hashlib.sha256(b"second\n").hexdigest()
            assert "+second" in entry["patch"] and "+first" not in entry["patch"]
        finally:
            recorder.close()

    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX only: write during the read; Windows: test_change_during_read_writer_opens"
    )
    async def test_git_mode_file_changes_during_read(self, locations, git_repository, monkeypatch):
        _, workspace, clone, _, _ = locations
        path = workspace / "file"
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            path.write_text("first\n", newline="\n")
            identity = (path.stat().st_dev, path.stat().st_ino)
            original = os.read
            done = False

            def read(fd, size):
                nonlocal done
                data = original(fd, size)
                info = os.fstat(fd)
                if not done and (info.st_dev, info.st_ino) == identity:
                    done = True
                    with path.open("ab") as file:
                        file.write(b"more")
                return data

            monkeypatch.setattr(os, "read", read)
            result = await recorder.capture()
            (entry,) = result["files"]
            assert done and result["status"] == "partial" and result["reason"] == "changed_during_capture"
            assert entry["text_omitted"] == "changed_during_capture"
            assert entry["size"] is entry["sha256"] is entry["binary"] is None
        finally:
            recorder.close()

    @pytest.mark.parametrize("variant", ["wrong_id", "wrong_type", "wrong_size", "short", "nonzero"])
    async def test_git_mode_cat_file_protocol_errors(self, locations, git_repository, real_git, variant):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.private is not None
            wrapper = fake_exe(
                workspace.parent / "git-wrapper",
                "import subprocess,sys\nargs=sys.argv[1:]\n"
                "if args[-2:]==['cat-file','--batch']:\n"
                " oid=sys.stdin.readline().strip()\n"
                f" variant={variant!r}\n"
                " outid=('0'*len(oid)) if variant=='wrong_id' else oid\n"
                " kind='tree' if variant=='wrong_type' else 'blob'\n"
                " size=10 if variant=='wrong_size' else 9\n"
                " sys.stdout.buffer.write(f'{outid} {kind} {size}\\n'.encode())\n"
                " sys.stdout.buffer.write(b'ba' if variant=='short' else b'baseline\\n\\n')\n"
                " sys.stdout.flush()\n"
                " sys.exit(1 if variant=='nonzero' else 0)\n"
                f"sys.exit(subprocess.call([{real_git!r}, *args]))\n",
            )
            recorder.private.executable = str(wrapper)
            (workspace / "file").write_text("changed")
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "git_failed" and not result["files"]
        finally:
            recorder.close()

    @pytest.mark.parametrize("missing", [True, False], ids=["missing", "digest_mismatch"])
    async def test_git_mode_unverified_old_side_null_facts(self, locations, git_repository, missing):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            assert recorder.private is not None
            (workspace / "file").write_text("agent\n", newline="\n")
            records, _ = await recorder._list_changes(recorder.clock() + 60)
            (record,) = records
            assert record.oid is not None
            object_file = capture.Path(recorder.private.objects) / record.oid[:2] / record.oid[2:]
            changed = False

            def hook(args):
                nonlocal changed
                if not changed and "--batch-check" in args:
                    changed = True
                    object_file.chmod(stat.S_IREAD | stat.S_IWRITE)
                    object_file.unlink()
                    if not missing:
                        object_file.write_bytes(zlib.compress(b"blob 9\0tampering"))

            recorder.private.hook = hook
            result = await recorder.capture()
            (entry,) = result["files"]
            assert changed and result["status"] == "partial" and result["reason"] == "changed_during_capture"
            assert entry["text_omitted"] == "changed_during_capture"
            assert entry["size"] is entry["sha256"] is entry["binary"] is None and "patch" not in entry
        finally:
            recorder.close()

    @pytest.mark.parametrize("missing", [True, False], ids=["missing", "digest_mismatch"])
    async def test_git_mode_old_blob_refused(self, locations, git_repository, missing):
        _, workspace, clone, _, _ = locations
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            (workspace / "file").write_text("agent\n", newline="\n")
            records, _ = await recorder._list_changes(recorder.clock() + 60)
            (record,) = records
            assert record.oid is not None and recorder.private is not None
            object_file = capture.Path(recorder.private.objects) / record.oid[:2] / record.oid[2:]
            object_file.chmod(stat.S_IREAD | stat.S_IWRITE)
            if missing:
                object_file.unlink()
            else:
                object_file.unlink()
                object_file.write_bytes(zlib.compress(b"blob 9\0tampering"))
            blob = (await recorder._old_blobs(records, recorder.clock() + 60))[record.oid]
            assert not blob.verified and blob.data is None
        finally:
            recorder.close()


class TestConfigurationCheck:
    @pytest.mark.parametrize("kind", ["drops_global", "sets_system", "adds_parameters"])
    async def test_wrapper_is_refused(self, locations, git_repository, kind):
        _, workspace, clone, _, _ = locations
        real_git = shutil.which("git")
        assert real_git is not None
        home = capture.Path(os.environ["HOME"])
        (home / ".gitconfig").write_text("[marker]\n value = user\n", newline="\n")
        system = workspace.parent / "system.gitconfig"
        system.write_text("[marker]\n value = system\n", newline="\n")
        log = workspace.parent / "commands.log"
        changes = {
            "drops_global": "env.pop('GIT_CONFIG_GLOBAL', None)",
            "sets_system": f"env.pop('GIT_CONFIG_NOSYSTEM', None); env['GIT_CONFIG_SYSTEM'] = {str(system)!r}",
            "adds_parameters": "env['GIT_CONFIG_PARAMETERS'] = \"'marker.value=parameter'\"",
        }
        wrapper = fake_exe(
            workspace.parent / "wrapper",
            "import os,subprocess,sys\n"
            f"with open({str(log)!r}, 'a', encoding='utf-8') as f: f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            f"env = dict(os.environ)\n{changes[kind]}\n"
            f"sys.exit(subprocess.call([{real_git!r}, *sys.argv[1:]], env=env))\n",
        )
        with pytest.raises(capture.CaptureError, match="git_unsafe"):
            await capture.PrivateGitDirectory.create(workspace, clone, executable=str(wrapper))
        lines = log.read_text().splitlines()
        assert lines[-1] == "--no-pager config --list --show-scope -z"

    @pytest.mark.parametrize("reply", ["set", "malformed", "nonzero"])
    async def test_attribute_check_fail_closed(self, locations, git_repository, monkeypatch, reply):
        root, workspace, clone, _, _ = locations
        real_git = shutil.which("git")
        assert real_git is not None
        log = root / "commands.log"
        values = b"".join(
            b"airedale-attribute-probe\0" + attr.encode() + (b"\0set\0" if i == 0 else b"\0unset\0")
            for i, attr in enumerate(capture._CONVERSION_ATTRIBUTES)
        )
        response = {"set": values, "malformed": b"malformed", "nonzero": b""}[reply]
        wrapper = fake_exe(
            root / "git-wrapper",
            "import subprocess,sys\n"
            f"with open({str(log)!r}, 'a', encoding='utf-8') as f: f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "if 'check-attr' in sys.argv:\n"
            f" sys.stdout.buffer.write({response!r}); sys.exit({int(reply == 'nonzero')})\n"
            f"sys.exit(subprocess.call([{real_git!r}, *sys.argv[1:]]))\n",
        )
        monkeypatch.setattr(capture.shutil, "which", lambda name: str(wrapper) if name == "git" else None)
        recorder = capture.GitCapture(workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), ())
        try:
            await recorder.baseline()
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "git_unsafe"
            lines = log.read_text().splitlines()
            assert " check-attr " in f" {lines[-1]} "
            assert not any(" read-tree " in f" {line} " for line in lines)
        finally:
            recorder.close()

    async def test_old_git_version(self, locations, git_repository):
        _, workspace, clone, _, _ = locations
        fake = fake_exe(workspace.parent / "old-git", "print('git version 2.31.0')\n")
        with pytest.raises(capture.CaptureError, match="git_unsafe"):
            await capture.PrivateGitDirectory.create(workspace, clone, executable=str(fake))


class TestGitRunnerStop:
    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: process groups; Windows: test_git_runner_stop_windows")
    async def test_runner_timeout_after_stdout_closed(self, tmp_path, monkeypatch, caplog):
        script = tmp_path / "fake-git"
        script.write_text(f"#!{sys.executable}\nimport os,time\nos.close(1)\ntime.sleep(60)\n")
        script.chmod(0o700)
        loop = asyncio.get_running_loop()
        original = loop.subprocess_exec
        children = []

        async def spy(*args, **kwargs):
            pair = await original(*args, **kwargs)
            children.append(pair)
            return pair

        monkeypatch.setattr(loop, "subprocess_exec", spy)
        start = time.monotonic()
        with pytest.raises(capture.CaptureError, match="timeout"):
            await capture.run_git_process(str(script), (), cwd=str(tmp_path), env={}, deadline=loop.time() + 0.5)
        assert time.monotonic() - start < 2.5
        transport, protocol = children[0]
        assert protocol.exited.done() and not protocol.exited.cancelled()
        assert transport.get_returncode() is not None and "did not stop" not in caplog.text
        with pytest.raises(ChildProcessError):
            os.waitpid(transport.get_pid(), os.WNOHANG)

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: process groups; Windows: test_git_runner_stop_windows")
    async def test_runner_stop_with_paused_stdout(self, tmp_path, monkeypatch, caplog):
        script = tmp_path / "fake-git"
        script.write_text(f"#!{sys.executable}\nimport os,time\nos.write(1,b'x'*1048576)\ntime.sleep(60)\n")
        script.chmod(0o700)
        loop = asyncio.get_running_loop()
        original = loop.subprocess_exec
        children = []

        async def spy(*args, **kwargs):
            pair = await original(*args, **kwargs)
            children.append(pair)
            return pair

        async def hold(protocol):
            await asyncio.sleep(60)
            return b""

        monkeypatch.setattr(loop, "subprocess_exec", spy)
        start = time.monotonic()
        with pytest.raises(capture.CaptureError, match="timeout"):
            await capture.run_git_process(
                str(script), (), cwd=str(tmp_path), env={}, deadline=loop.time() + 0.5, consume=hold
            )
        assert time.monotonic() - start < 2.5
        transport, protocol = children[0]
        assert protocol.eof and not protocol.buffer and "did not stop" not in caplog.text
        with pytest.raises(ChildProcessError):
            os.waitpid(transport.get_pid(), os.WNOHANG)

    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX only: fork; Windows: test_git_runner_exited_parent_with_open_stdout"
    )
    async def test_runner_stop_leader_exited_helper_holds_stdout(self, tmp_path, monkeypatch, caplog):
        script = tmp_path / "fake-git"
        pidfile = tmp_path / "helper.pid"
        script.write_text(
            f"#!{sys.executable}\nimport os,time\npid=os.fork()\n"
            f"if pid:\n open({str(pidfile)!r},'w').write(str(pid)); os._exit(0)\n"
            "time.sleep(60)\n"
        )
        script.chmod(0o700)
        loop = asyncio.get_running_loop()
        original = loop.subprocess_exec
        children = []
        signals = []
        original_killpg = capture.os.killpg

        async def spy(*args, **kwargs):
            pair = await original(*args, **kwargs)
            children.append(pair)
            return pair

        def killpg(pid, sig):
            signals.append((pid, sig))
            original_killpg(pid, sig)

        monkeypatch.setattr(loop, "subprocess_exec", spy)
        monkeypatch.setattr(capture.os, "killpg", killpg)
        monkeypatch.setattr(capture, "CHILD_STOP_LIMIT_SECONDS", 0.5)
        start = time.monotonic()
        try:
            with pytest.raises(capture.CaptureError, match="timeout"):
                await capture.run_git_process(str(script), (), cwd=str(tmp_path), env={}, deadline=loop.time() + 0.5)
            assert time.monotonic() - start < 1.5
            transport, _ = children[0]
            assert transport.get_returncode() == 0 and not signals
            assert transport.get_pipe_transport(1).is_closing()
            assert caplog.text.count("Workspace capture child did not stop within the limit") == 1
        finally:
            if pidfile.exists():
                with capture.contextlib.suppress(ProcessLookupError):
                    os.kill(int(pidfile.read_text()), signal.SIGKILL)


class TestPrivateReport:
    @pytest.fixture
    def report_dir(self, tmp_path, monkeypatch):
        directory = tmp_path / "reports"
        monkeypatch.setenv("AIREDALE_OUTPUT_DIR", str(directory))
        return directory

    def test_report_written_0600(self, report_dir):
        if os.name == "nt":
            pytest.skip("private reports are not written on Windows")
        result = {"files": [{"path": "file", "content": "text"}]}
        assert capture.write_failed_run_report(result) == "written"
        (path,) = list(report_dir.iterdir())
        assert path.name.startswith("workspace-run-") and path.name.endswith(".json")
        assert path.stat().st_mode & 0o777 == 0o600
        assert json.loads(path.read_text()) == result

    async def test_report_has_no_credential(self, report_dir, tmp_path):
        if os.name == "nt":
            pytest.skip("private reports are not written on Windows")
        root = tmp_path / "workspace"
        root.mkdir()
        credential = tmp_path / "auth.json"
        credential.write_text("synthetic credential")
        fingerprint = capture.operator_fingerprint(credential)
        assert fingerprint is not None
        recorder = capture.FilesCapture(root, WorkdirCaptureConfig(), capture.CopyGuard({fingerprint}, set()), ())
        try:
            await recorder.baseline()
            (root / "copy").write_bytes(credential.read_bytes())
            result = await recorder.capture()
            assert capture.write_failed_run_report(result) == "written"
            (path,) = list(report_dir.iterdir())
            assert "synthetic credential" not in path.read_text() and fingerprint[1] not in path.read_text()
        finally:
            recorder.close()

    def test_empty_capture_no_report(self, report_dir, monkeypatch):
        monkeypatch.setattr(capture, "open_private_report", lambda _: pytest.fail("unexpected report"))
        assert capture.write_failed_run_report({"files": []}) == "none"
        assert not report_dir.exists()

    def test_report_failure_not_written(self, report_dir, monkeypatch, caplog):
        def fail(_):
            raise OSError("private details")

        monkeypatch.setattr(capture, "open_private_report", fail)
        assert capture.write_failed_run_report({"files": [{"path": "f"}]}) == "not_written"
        assert not report_dir.exists() and "Workspace capture report could not be written" in caplog.text
        assert "private details" not in caplog.text

    def test_empty_capture_report_none(self, monkeypatch):
        monkeypatch.setattr(capture, "open_private_report", lambda _: pytest.fail("unexpected report"))
        result = {
            "mode": "files",
            "status": "error",
            "reason": "unsafe_platform",
            "truncated": False,
            "total_files": 0,
            "omitted_files": 0,
            "files": [],
        }
        report = capture.write_failed_run_report(result)
        assert capture.metadata_summary(result, run_failed=True, report=report)["report"] == "none"

    def test_summary_fields_only(self):
        result = {
            "mode": "git",
            "status": "ok",
            "reason": None,
            "truncated": False,
            "total_files": 1,
            "omitted_files": 0,
            "files": [{"content": "private"}],
            "limits": {"exclude": ["private"]},
        }
        assert capture.metadata_summary(result, run_failed=False) == {
            "mode": "git",
            "status": "ok",
            "reason": None,
            "truncated": False,
            "total_files": 1,
            "omitted_files": 0,
            "run_failed": False,
        }
        summary = capture.metadata_summary(result, run_failed=True, report="written")
        assert summary["report"] == "written" and len(summary) == 8
        assert "private" not in str(summary)


class TestCaptureTime:
    async def test_files_timeout_in_text_step(self, tmp_path):
        clock = [0.0]
        secret = tmp_path / "auth"
        secret.write_text("secret")
        fingerprint = capture.operator_fingerprint(secret)
        assert fingerprint is not None
        root = tmp_path / "workspace"
        root.mkdir()

        def hook(phase, name):
            if phase == "before_text" and name == "c":
                clock[0] = 60.0

        recorder = capture.FilesCapture(
            root, WorkdirCaptureConfig(), capture.CopyGuard({fingerprint}, set()), (), hook=hook, clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            (root / "a").write_text("secret")
            _make_test_link(root / "b", "missing")
            (root / "c").write_text("ordinary")
            result = await recorder.capture()
            assert result["status"] == "partial" and result["reason"] == "timeout"
            entries = {e["path"]: e for e in result["files"]}
            assert entries["a"]["text_omitted"] == "credential_copy"
            assert entries["b"]["text_omitted"] == "not_a_file"
            assert entries["c"]["text_omitted"] == "timeout" and entries["c"]["size"] == 8
        finally:
            recorder.close()

    async def test_files_timeout_before_guard_decision(self, tmp_path):
        clock = [0.0]

        def hook(phase, name):
            if phase == "before_guard":
                clock[0] = 60.0

        recorder = capture.FilesCapture(
            tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), hook=hook, clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            (tmp_path / "file").write_text("ordinary")
            result = await recorder.capture()
            (entry,) = result["files"]
            assert result["reason"] == "timeout" and entry["text_omitted"] == "timeout"
            assert entry["size"] is entry["sha256"] is entry["binary"] is None
        finally:
            recorder.close()

    async def test_files_timeout_in_listing(self, tmp_path):
        clock = [0.0]
        recorder = capture.FilesCapture(
            tmp_path, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            (tmp_path / "file").write_text("ordinary")
            assert recorder.reader is not None
            recorder.reader.hook = lambda phase, name: clock.__setitem__(0, 60.0) if phase == "before_stat" else None
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "timeout" and not result["files"]
        finally:
            recorder.close()

    async def test_files_full_budget_then_timeout(self, tmp_path):
        clock = [0.0]

        def hook(phase, name):
            if phase == "before_text" and name == "f1":
                clock[0] = 60.0

        config = WorkdirCaptureConfig(max_bytes=4096, max_file_bytes=4096)
        recorder = capture.FilesCapture(
            tmp_path, config, capture.CopyGuard(set(), set()), (), hook=hook, clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            for i in range(4):
                (tmp_path / f"f{i}").write_text("x" * 3000)
            result = await recorder.capture()
            assert result["reason"] == "timeout" and len(json.dumps(result, ensure_ascii=True)) <= 4096
            assert result["files"][1]["text_omitted"] == "timeout"
        finally:
            recorder.close()

    async def test_files_changed_during_capture_has_priority(self, tmp_path):
        clock = [0.0]
        root = tmp_path / "workspace"
        root.mkdir()
        recorder = capture.FilesCapture(
            root, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), clock=lambda: clock[0]
        )
        try:
            await recorder.baseline()
            (root / "bad").write_text("bad")
            (root / "good").write_text("good")

            def hook(phase, name):
                if phase == "before_open" and name == "bad":
                    (root / "bad").unlink()
                if phase == "before_text":
                    clock[0] = 60.0

            assert recorder.reader is not None
            recorder.reader.hook = hook
            recorder.hook = hook
            result = await recorder.capture()
            assert result["status"] == "partial" and result["reason"] == "changed_during_capture"
            assert any(e.get("text_omitted") == "timeout" for e in result["files"])
        finally:
            recorder.close()


class TestPlatform:
    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX only: NT capability on another platform; Windows: test_nt_capability_on_windows"
    )
    def test_nt_capability_on_linux(self):
        assert not capture.capture_supported("nt")

    @pytest.mark.skipif(os.name != "nt", reason="Windows NT API required")
    def test_nt_capability_on_windows(self):
        assert capture.capture_supported()

    def test_reader_capability_missing(self, monkeypatch):
        monkeypatch.setattr(capture, "reader_supported", lambda _name: False)
        assert not capture.capture_supported("posix")


class TestExclusionRules:
    def test_codex_home_and_ascii_variant(self):
        exclusions = capture.exclusion_entries("pi", (), ())
        assert capture.excluded(".DD-AI-DEVX-CODEX-HOME/auth.json", exclusions)

    @pytest.mark.parametrize("engine,root", [("claude", ".claude"), ("codex", ".codex")])
    def test_staged_names_per_engine(self, engine, root):
        exclusions = capture.exclusion_entries(engine, ("/skills/my-skill",), ())
        assert capture.excluded(f"{root}/skills/my-skill/SKILL.md", exclusions)
        assert not capture.excluded(".claude/skills/other/SKILL.md", exclusions)

    def test_exclude_prefix(self):
        assert capture.excluded("node_modules/x", ("node_modules",))
        assert not capture.excluded("node_modules2/x", ("node_modules",))

    def test_repo_skill_not_matched(self):
        assert not capture.excluded(".claude/skills/repo/SKILL.md", capture.exclusion_entries("claude", (), ()))

    def test_non_ascii_variant_not_matched(self):
        assert not capture.excluded("CAFÉ/file", ("café",))


class TestNameForm:
    def test_composed_only_on_darwin(self):
        name = "cafe\N{COMBINING ACUTE ACCENT}"
        assert capture.match_form(name, platform="linux", precompose=True) == name
        assert capture.match_form(name, platform="darwin", precompose=True) == unicodedata.normalize("NFC", name)
        assert capture.match_form(name, platform="darwin", precompose=False) == name

    def test_decomposed_config_entry_composed_for_pathspecs(self):
        (pathspec,) = capture.pathspec_entries(("cafe\N{COMBINING ACUTE ACCENT}",), platform="darwin", precompose=True)
        assert pathspec == ":(exclude,icase,literal)café"

    def test_native_name_kept_for_open(self):
        name = "cafe\N{COMBINING ACUTE ACCENT}"
        capture.match_form(name, platform="darwin", precompose=True)
        assert name == "cafe\N{COMBINING ACUTE ACCENT}"


class TestTextBuilder:
    def test_line_split_rule(self):
        from airedale.patch_worker import lines

        assert lines("a\r\nb\n") == ["a", "b"]

    def test_patch_exact_text(self):
        from airedale.patch_worker import build_patch

        assert build_patch("old\n", "new\n", "f", 1000) == ("patch", "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-old\n+new")

    def test_added_and_deleted_patches(self):
        from airedale.patch_worker import build_patch

        added = build_patch(None, "new\n", "f", 1000)[1]
        deleted = build_patch("old\n", None, "f", 1000)[1]
        assert added is not None and added.startswith("--- /dev/null\n+++ b/f")
        assert deleted is not None and deleted.startswith("--- a/f\n+++ /dev/null")

    def test_no_text_change(self):
        from airedale.patch_worker import build_patch

        assert build_patch("x\r\n", "x\n", "f", 1000) == ("equal", None)

    def test_final_newline_not_shown(self):
        from airedale.patch_worker import build_patch

        assert build_patch("x", "x\n", "f", 1000) == ("equal", None)
        assert build_patch("x\r", "x", "f", 1000)[0] == "patch"

    def test_control_name(self):
        assert capture.text_input(b"x", path="a\nb") == (None, "control_name")

    def test_binary_and_not_utf8(self):
        assert capture.text_input(b"x\0y", path="f") == (None, "binary")
        assert capture.text_input(b"\xff", path="f") == (None, "not_utf8")

    def test_diff_input_bounds(self, monkeypatch):
        monkeypatch.setattr(capture, "TEXT_INPUT_LIMIT", 4)
        assert capture.text_input(b"xxxxx", path="f") == (None, "too_large")
        monkeypatch.setattr(capture, "TEXT_INPUT_LIMIT", 100)
        monkeypatch.setattr(capture, "TEXT_LINE_LIMIT", 2)
        assert capture.text_input(b"a\nb\nc", path="f") == (None, "too_large")

    def test_files_content_decoded(self):
        assert capture.text_input("café".encode(), path="f") == ("café", None)


class TestFill:
    def test_max_files(self):
        fill = capture.CaptureFill(WorkdirCaptureConfig(max_files=3), "files", 10)
        for i in range(10):
            fill.add({"path": str(i), "text_omitted": "budget"})
        assert len(fill.entries) == 3 and fill.output["omitted_files"] == 7
        assert fill.output["truncated"]

    def test_text_above_max_file_bytes(self):
        fill = capture.CaptureFill(WorkdirCaptureConfig(max_file_bytes=4), "files", 1)
        assert fill.add({"path": "f", "text_omitted": "budget"})
        fill.text(0, "content", "hello")
        assert fill.entries[0]["text_omitted"] == "too_large"

    def test_budget_fill(self):
        fill = capture.CaptureFill(WorkdirCaptureConfig(max_bytes=4096, max_file_bytes=4096), "files", 2)
        assert fill.add({"path": "a", "text_omitted": "budget"})
        assert fill.add({"path": "b", "text_omitted": "budget"})
        fill.text(0, "content", "x" * 3000)
        fill.text(1, "content", "y" * 3000)
        assert fill.entries[0]["content"] == "x" * 3000
        assert fill.entries[1]["text_omitted"] == "budget"
        assert fill.output["truncated"]

    def test_reserve_longest_codes(self):
        import json

        fill = capture.CaptureFill(WorkdirCaptureConfig(max_bytes=4096, max_file_bytes=4096), "files", 2)
        assert fill.add({"path": "a", "text_omitted": "budget"})
        fill.text(0, "content", "x" * 3700)
        fill.partial("timeout")
        assert len(json.dumps(fill.output, ensure_ascii=True)) <= 4096

    def test_reason_priority(self):
        fill = capture.CaptureFill(WorkdirCaptureConfig(), "files", 0)
        fill.partial("timeout")
        fill.partial("changed_during_capture")
        fill.partial("unreadable_paths")
        assert fill.output["reason"] == "changed_during_capture"


class TestPatchWorker:
    async def test_worker_matches_in_process(self, tmp_path):
        from airedale.patch_worker import build_patch

        worker = capture.PatchWorker(str(tmp_path))
        try:
            for old, new in [(b"old\n", b"new\n"), (b"x\r\n", b"x\n")]:
                result = await worker.request(old, new, "f", 1000, asyncio.get_running_loop().time() + 5)
                assert result == build_patch(old.decode(), new.decode(), "f", 1000)
        finally:
            await worker.close()

    async def test_large_fast_reply(self, tmp_path):
        old = "".join(f"old{i:05} " + "x" * 40 + "\n" for i in range(5000)).encode()
        new = "".join(f"new{i:05} " + "y" * 40 + "\n" for i in range(5000)).encode()
        from airedale.patch_worker import build_patch

        worker = capture.PatchWorker(str(tmp_path))
        try:
            start = time.monotonic()
            result = await worker.request(old, new, "f", 1000000, asyncio.get_running_loop().time() + 5)
            assert time.monotonic() - start < 1
            assert result == build_patch(old.decode(), new.decode(), "f", 1000000)
            assert result[0] == "patch" and result[1] is not None and len(result[1]) > 256 * 1024
        finally:
            await worker.close()

    async def test_slow_input_too_slow(self, tmp_path):
        lines = [f"line {i:05}\n" for i in range(20000)]
        old = "".join(lines).encode()
        for i in range(0, len(lines), 2):
            lines[i], lines[i + 1] = lines[i + 1], lines[i]
        worker = capture.PatchWorker(str(tmp_path))
        start = time.monotonic()
        try:
            assert await worker.request(
                old, "".join(lines).encode(), "f", 1000000, asyncio.get_running_loop().time() + 20
            ) == ("too_slow", None)
            assert time.monotonic() - start < 3
            assert worker.transport is None
            assert worker.last_pid is not None
            assert_reaped(worker.last_pid)
            assert (await worker.request(b"a", b"b", "f", 1000, asyncio.get_running_loop().time() + 5))[0] == "patch"
        finally:
            await worker.close()

    async def test_undrained_large_request_expires(self, tmp_path, monkeypatch):
        script = tmp_path / "sleep.py"
        script.write_text("import time; time.sleep(60)")
        monkeypatch.setattr(capture, "PATCH_TIME_LIMIT_SECONDS", 0.5)
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        start = time.monotonic()
        try:
            assert await worker.request(b"x" * 2000000, b"y", "f", 2000000, asyncio.get_running_loop().time() + 5) == (
                "too_slow",
                None,
            )
            assert time.monotonic() - start < 1.0
            assert worker.last_pid is not None
            assert_reaped(worker.last_pid)
        finally:
            await worker.close()

    async def test_stop_with_paused_stdout(self, tmp_path, monkeypatch, caplog):
        script = tmp_path / "sleep.py"
        script.write_text("import os,time; os.write(1, b'x'*1048576); time.sleep(60)")
        monkeypatch.setattr(capture, "PATCH_TIME_LIMIT_SECONDS", 0.5)
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        original_start = worker._start
        protocols = []

        async def start_worker():
            await original_start()
            protocols.append(worker.protocol)

        monkeypatch.setattr(worker, "_start", start_worker)
        start = time.monotonic()
        try:
            assert await worker.request(b"x" * 2000000, b"y", "f", 2000000, asyncio.get_running_loop().time() + 5) == (
                "too_slow",
                None,
            )
            assert time.monotonic() - start < 2.5
            assert "did not stop" not in caplog.text
            assert protocols[0] is not None and protocols[0].eof and not protocols[0].buffer
            assert worker.last_pid is not None
            assert_reaped(worker.last_pid)
        finally:
            await worker.close()

    async def test_cancel_in_flight_request(self, tmp_path):
        script = tmp_path / "sleep.py"
        script.write_text("import time; time.sleep(60)")
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        task = asyncio.create_task(
            worker.request(b"x" * 2000000, b"y", "f", 2000000, asyncio.get_running_loop().time() + 5)
        )
        ticks = 0
        stop = asyncio.Event()

        async def ticker():
            nonlocal ticks
            while not stop.is_set():
                await asyncio.sleep(0.01)
                ticks += 1

        sibling = asyncio.create_task(ticker())
        try:
            await asyncio.sleep(0.3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert ticks >= 15 and worker.transport is None and worker.last_pid is not None
            assert_reaped(worker.last_pid)
        finally:
            stop.set()
            await sibling
            await worker.close()

    async def test_new_worker_after_stop(self, tmp_path, monkeypatch):
        script = tmp_path / "sleep.py"
        script.write_text("import time; time.sleep(60)")
        monkeypatch.setattr(capture, "PATCH_TIME_LIMIT_SECONDS", 0.1)
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        try:
            assert await worker.request(b"a", b"b", "f", 1000, asyncio.get_running_loop().time() + 5) == (
                "too_slow",
                None,
            )
            old_pid = worker.last_pid
            worker.script = str(capture.Path(capture.__file__).with_name("patch_worker.py"))
            monkeypatch.setattr(capture, "PATCH_TIME_LIMIT_SECONDS", 2.0)
            assert (await worker.request(b"a", b"b", "f", 1000, asyncio.get_running_loop().time() + 5))[0] == "patch"
            assert worker.last_pid != old_pid
        finally:
            await worker.close()

    async def test_capture_deadline_before_text_limit(self, tmp_path):
        lines = [f"line {i:05}\n" for i in range(20000)]
        old = "".join(lines).encode()
        for i in range(0, len(lines), 2):
            lines[i], lines[i + 1] = lines[i + 1], lines[i]
        clock = [0.0]
        worker = capture.PatchWorker(str(tmp_path), hook=lambda: clock.__setitem__(0, 59.5), clock=lambda: clock[0])
        try:
            assert await worker.request(old, "".join(lines).encode(), "f", 1000000, 60.0) == ("timeout", None)
            assert clock[0] == 59.5 and worker.transport is None and worker.last_pid is not None
            assert_reaped(worker.last_pid)
        finally:
            await worker.close()

    async def test_character_bound_too_large(self, tmp_path):
        worker = capture.PatchWorker(str(tmp_path))
        try:
            assert await worker.request(b"a", b"b", "f", 5, asyncio.get_running_loop().time() + 5) == (
                "too_large",
                None,
            )
        finally:
            await worker.close()

    async def test_worker_exit_internal_error(self, tmp_path):
        script = tmp_path / "exit.py"
        script.write_text("pass")
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        with pytest.raises(capture.CaptureError, match="internal_error"):
            await worker.request(b"a", b"b", "f", 1000, asyncio.get_running_loop().time() + 5)
        assert worker.transport is None and worker.last_pid is not None
        assert_reaped(worker.last_pid)

    async def test_worker_isolation(self, tmp_path, monkeypatch):
        loop = asyncio.get_running_loop()
        original = loop.subprocess_exec
        seen = []

        async def spy(factory, *args, **kwargs):
            seen.append((factory, args, kwargs))
            return await original(factory, *args, **kwargs)

        monkeypatch.setattr(loop, "subprocess_exec", spy)
        worker = capture.PatchWorker(str(tmp_path))
        try:
            await worker.request(b"a", b"b", "f", 1000, loop.time() + 5)
            factory, args, kwargs = seen[0]
            assert factory is capture.ChildProtocol and args[0] == sys.executable and args[1] == "-I"
            assert kwargs["env"] == capture.patch_worker_environment(os.environ, windows=os.name == "nt")
            assert kwargs["cwd"] == str(tmp_path)
            if os.name == "nt":
                assert "SYSTEMROOT" in kwargs["env"]
            assert kwargs["stderr"] == asyncio.subprocess.DEVNULL and kwargs["start_new_session"] is True
        finally:
            await worker.close()

    async def test_child_protocol_bounded_buffer(self):
        loop = asyncio.get_running_loop()
        transport, protocol = await loop.subprocess_exec(
            capture.ChildProtocol,
            sys.executable,
            "-c",
            "import os; os.write(1, b'x'*1048576)",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            async with asyncio.timeout(2):
                while not protocol.paused:
                    await asyncio.sleep(0.01)
                assert len(protocol.buffer) > 256 * 1024
                chunks = []
                while chunk := await protocol.read_chunk():
                    assert len(chunk) <= 65536
                    chunks.append(chunk)
                await protocol.exited
            assert b"".join(chunks) == b"x" * 1048576
            assert not protocol.paused
        finally:
            await capture.stop_child(transport, protocol)

    async def test_cancel_close_stops_and_reaps_child(self, tmp_path):
        script = tmp_path / "sleep.py"
        script.write_text("import time; time.sleep(60)")
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        await worker._start()
        transport, protocol = worker.transport, worker.protocol
        assert transport is not None and protocol is not None
        pid = transport.get_pid()
        task = asyncio.create_task(worker.close())
        try:
            await asyncio.sleep(0)
            assert not task.done()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert worker.transport is None and worker.protocol is None and transport.is_closing()
            assert protocol.exited.done() and not protocol.exited.cancelled()
            assert_reaped(pid)
        finally:
            if not task.done():
                task.cancel()
                with capture.contextlib.suppress(asyncio.CancelledError):
                    await task
            await worker.stop()

    async def test_close_timeout_stops_and_reaps_child(self, tmp_path):
        script = tmp_path / "sleep.py"
        script.write_text("import time; time.sleep(60)")
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        await worker._start()
        protocol = worker.protocol
        pid = worker.last_pid
        assert protocol is not None and pid is not None
        try:
            await worker.close()
            assert worker.transport is None and protocol.exited.done() and not protocol.exited.cancelled()
            assert_reaped(pid)
        finally:
            await worker.stop()

    async def test_end_closes_and_reaps(self, tmp_path):
        worker = capture.PatchWorker(str(tmp_path))
        await worker.request(b"a", b"b", "f", 1000, asyncio.get_running_loop().time() + 5)
        pid = worker.last_pid
        assert pid is not None
        await worker.close()
        assert worker.transport is None
        assert_reaped(pid)

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: process groups; Windows: test_stop_child_order_windows")
    @pytest.mark.parametrize("returncode", [None, 0])
    async def test_stop_child_order(self, monkeypatch, returncode):
        events = []

        class Pipe:
            def close(self):
                events.append("stdin")

        class Transport:
            def get_pipe_transport(self, fd):
                return Pipe()

            def get_returncode(self):
                return returncode

            def get_pid(self):
                return 123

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

        monkeypatch.setattr(capture.os, "killpg", lambda pid, signal: events.append("kill"))
        await capture.stop_child(
            cast("asyncio.SubprocessTransport", Transport()), cast("capture.ChildProtocol", Protocol())
        )
        assert events == (
            ["stdin", "kill", "drain", "exit", "close"] if returncode is None else ["stdin", "drain", "exit", "close"]
        )

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: process groups; Windows: test_stop_child_order_windows")
    async def test_stop_child_signal_permission_error_still_drains(self, monkeypatch, caplog):
        events = []

        class Pipe:
            def close(self):
                events.append("stdin")

        class Transport:
            def get_pipe_transport(self, fd):
                return Pipe()

            def get_returncode(self):
                return None

            def get_pid(self):
                return 123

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

        def refused(pid, sig):
            raise PermissionError("private details")

        monkeypatch.setattr(capture.os, "killpg", refused)
        await capture.stop_child(
            cast("asyncio.SubprocessTransport", Transport()), cast("capture.ChildProtocol", Protocol())
        )
        assert events == ["stdin", "drain", "exit", "close"]
        assert "Workspace capture child could not be signalled" in caplog.text and "private details" not in caplog.text

    async def test_frame_length_bound(self, tmp_path):
        script = tmp_path / "bad.py"
        script.write_text("import os,struct,time; os.write(1, b'P'+struct.pack('!I', 4001)); time.sleep(60)")
        worker = capture.PatchWorker(str(tmp_path), script=str(script))
        with pytest.raises(capture.CaptureError, match="internal_error"):
            await worker.request(b"a", b"b", "f", 1000, asyncio.get_running_loop().time() + 5)
        assert worker.transport is None and worker.last_pid is not None
        assert_reaped(worker.last_pid)


class TestCopyGuardRules:
    def test_unreadable_operator_file_guard_incomplete(self, tmp_path, monkeypatch):
        def fail(*args, **kwargs):
            if os.name == "nt":
                raise capture.nt.NtError(0xC0000022)
            raise PermissionError("refused")

        if os.name == "nt":
            monkeypatch.setattr(capture.nt, "open_handle", fail)
        else:
            monkeypatch.setattr(capture.os, "open", fail)
        with pytest.raises(capture.CaptureError, match="guard_incomplete"):
            capture.operator_fingerprint(tmp_path / "auth.json")

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: FIFO; Windows: test_operator_link_to_directory")
    def test_operator_fifo_refused_without_blocking(self, tmp_path):
        path = tmp_path / "auth.json"
        os.mkfifo(path)
        with pytest.raises(capture.CaptureError, match="guard_incomplete"):
            capture.operator_fingerprint(path)

    def test_dangling_operator_link_guard_incomplete(self, tmp_path):
        path = tmp_path / "auth.json"
        if os.name == "nt":
            make_symlink(path, tmp_path / "missing")
        else:
            path.symlink_to("missing")
        with pytest.raises(capture.CaptureError, match="guard_incomplete"):
            capture.operator_fingerprint(path)

    def test_large_operator_file_guard_incomplete(self, tmp_path):
        path = tmp_path / "auth.json"
        path.write_bytes(b"x" * (capture.FINGERPRINT_LIMIT + 1))
        with pytest.raises(capture.CaptureError, match="guard_incomplete"):
            capture.operator_fingerprint(path)

    @pytest.mark.parametrize("kind", ["large", "link", "unreadable"])
    def test_codex_copy_refused(self, tmp_path, monkeypatch, kind):
        home = tmp_path / ".dd-ai-devx-codex-home"
        home.mkdir()
        auth = home / "auth.json"
        if kind == "link":
            if os.name == "nt":
                make_symlink(auth, tmp_path / "target")
            else:
                auth.symlink_to(tmp_path / "target")
        else:
            auth.write_bytes(b"x" * (capture.FINGERPRINT_LIMIT + 1 if kind == "large" else 1))
        reader = WorkspaceReader(tmp_path)
        try:
            if kind == "unreadable":

                def fail(*args, **kwargs):
                    raise capture.ReaderError("unreadable")

                monkeypatch.setattr(reader, "read", fail)
            with pytest.raises(capture.CaptureError, match="guard_incomplete"):
                capture.codex_fingerprint(reader)
        finally:
            reader.close()

    @pytest.mark.parametrize("source", ["operator", "codex"])
    def test_guard_matches_line_ending_variants(self, tmp_path, source):
        import hashlib

        data = b"first\r\nsecond\nthird\r\n"
        if source == "operator":
            operator = tmp_path / "operator"
            operator.mkdir()
            (operator / "auth.json").write_bytes(data)
            guard = capture.CopyGuard.baseline(operator, tmp_path / "no-pi")
        else:
            home = tmp_path / ".dd-ai-devx-codex-home"
            home.mkdir()
            (home / "auth.json").write_bytes(data)
            guard = capture.CopyGuard(set(), set())
            reader = WorkspaceReader(tmp_path)
            try:
                guard.refresh_codex(reader)
            finally:
                reader.close()
        lf = data.replace(b"\r\n", b"\n")
        for value in (data, lf, lf.replace(b"\n", b"\r\n")):
            assert guard.matches("copy", len(value), hashlib.sha256(value).hexdigest())
        assert not guard.matches("copy", 5, hashlib.sha256(b"other").hexdigest())

    def test_codex_home_refreshed_copy(self, tmp_path):
        home = tmp_path / ".dd-ai-devx-codex-home"
        home.mkdir()
        (home / "auth.json").write_bytes(b"refreshed")
        reader = WorkspaceReader(tmp_path)
        try:
            guard = capture.CopyGuard(set(), set())
            guard.refresh_codex(reader)
            fingerprint = capture.operator_fingerprint(home / "auth.json")
            assert fingerprint is not None
            assert guard.matches("copy", *fingerprint)
        finally:
            reader.close()

    def test_write_target_canonical(self, tmp_path):
        from airedale.config.experiment import WriteStep
        from airedale.workdir import WorkspaceManager

        root = tmp_path / "workspace"
        root.mkdir()
        (root / "d").mkdir()
        source = tmp_path / "auth.json"
        source.write_bytes(b"synthetic credential")
        source_alias = tmp_path / "source-alias"
        if os.name == "nt":
            make_symlink(root / "alias", root / "d", directory=True)
            make_symlink(source_alias, source)
        else:
            (root / "alias").symlink_to(root / "d", target_is_directory=True)
            source_alias.symlink_to(source)
        fp = capture.operator_fingerprint(source)
        assert fp is not None
        WorkspaceManager(config_dir=tmp_path)._apply_write(
            root, WriteStep(path="alias/credential", source_path=str(source_alias))
        )
        reader = WorkspaceReader(root)
        try:
            guard = capture.CopyGuard({fp}, set())
            guard.remember_write_target(reader, root, "alias/credential")
            assert guard.write_targets == {"d/credential"}
        finally:
            reader.close()

    @pytest.mark.parametrize("path", ["missing", "missing/child", "folder/missing"])
    def test_absent_write_target_is_skipped(self, tmp_path, path):
        (tmp_path / "folder").mkdir()
        reader = WorkspaceReader(tmp_path)
        try:
            guard = capture.CopyGuard(set(), set())
            guard.remember_write_target(reader, tmp_path, path)
            assert not guard.write_targets
        finally:
            reader.close()

    def test_dangling_write_target_guard_incomplete(self, tmp_path):
        if os.name == "nt":
            make_symlink(tmp_path / "target", tmp_path / "missing")
        else:
            (tmp_path / "target").symlink_to("missing")
        reader = WorkspaceReader(tmp_path)
        try:
            with pytest.raises(capture.CaptureError, match="guard_incomplete"):
                capture.CopyGuard(set(), set()).remember_write_target(reader, tmp_path, "target")
        finally:
            reader.close()

    @pytest.mark.parametrize("kind", ["directory-link", "file-link-parent", "fifo", "fifo-parent"])
    def test_unsafe_replaced_write_target_guard_incomplete(self, tmp_path, kind):
        if kind == "directory-link":
            (tmp_path / "dir").mkdir()
            if os.name == "nt":
                make_symlink(tmp_path / "target", tmp_path / "dir", directory=True)
            else:
                (tmp_path / "target").symlink_to("dir", target_is_directory=True)
            path = "target"
        elif kind == "file-link-parent":
            (tmp_path / "file").write_text("x")
            if os.name == "nt":
                make_symlink(tmp_path / "target", tmp_path / "file")
            else:
                (tmp_path / "target").symlink_to("file")
            path = "target/child"
        else:
            if os.name == "nt":
                pytest.skip("POSIX only: FIFO; Windows: test_offline_file_is_other")
            os.mkfifo(tmp_path / "target")
            path = "target/child" if kind == "fifo-parent" else "target"
        reader = WorkspaceReader(tmp_path)
        try:
            with pytest.raises(capture.CaptureError, match="guard_incomplete"):
                capture.CopyGuard(set(), set()).remember_write_target(reader, tmp_path, path)
        finally:
            reader.close()

    def test_file_link_parent_is_rejected_before_resolve(self, tmp_path, monkeypatch):
        (tmp_path / "file").write_text("x")
        _make_test_link(tmp_path / "target", tmp_path / "file")
        reader = WorkspaceReader(tmp_path)
        try:

            def fail_resolve(*args, **kwargs):
                pytest.fail("resolved a path with a file-link parent")

            monkeypatch.setattr(capture.Path, "resolve", fail_resolve)
            with pytest.raises(capture.CaptureError, match="guard_incomplete"):
                capture.CopyGuard(set(), set()).remember_write_target(reader, tmp_path, "target/child")
        finally:
            reader.close()

    @pytest.mark.parametrize("path", ["directory", "file/child"])
    def test_replacement_reader_error_guard_incomplete(self, tmp_path, monkeypatch, path):
        (tmp_path / "directory").mkdir()
        (tmp_path / "file").write_text("x")
        reader = WorkspaceReader(tmp_path)
        try:

            def fail(*args, **kwargs):
                raise capture.ReaderError("changed_during_capture")

            monkeypatch.setattr(reader, "_open_checked" if os.name == "nt" else "_open", fail)
            with pytest.raises(capture.CaptureError, match="guard_incomplete"):
                capture.CopyGuard(set(), set()).remember_write_target(reader, tmp_path, path)
        finally:
            reader.close()

    def test_unreadable_write_target_guard_incomplete(self, tmp_path, monkeypatch):
        from airedale.workspace_reader import Entry

        (tmp_path / "target").write_text("content")
        reader = WorkspaceReader(tmp_path)
        try:
            monkeypatch.setattr(reader, "read", lambda *args, **kwargs: Entry(kind="file", reason="unreadable"))
            with pytest.raises(capture.CaptureError, match="guard_incomplete"):
                capture.CopyGuard(set(), set()).remember_write_target(reader, tmp_path, "target")
        finally:
            reader.close()

    @pytest.mark.parametrize("observed_id", [None, "wrong"], ids=["missing", "digest_mismatch"])
    def test_unverified_old_side_null_facts(self, observed_id):
        from airedale.workspace_reader import Entry

        guard = capture.CopyGuard(set(), set())
        record = {
            "path": "modified",
            "change": "modified",
            "kind": "file",
            "size": None,
            "sha256": None,
            "binary": None,
        }
        new = Entry(kind="file", size=3, sha256="digest", binary=False, content=b"new")
        assert guard.protect(record, new, old_verified=observed_id == "expected") == "changed_during_capture"
        assert record["size"] is record["sha256"] is record["binary"] is None
        assert record["text_omitted"] == "changed_during_capture"

    def test_fingerprint_never_serialized(self):
        from airedale.workspace_reader import Entry

        guard = capture.CopyGuard({(5, "secret-digest")}, set())
        record = {"path": "f", "change": "modified", "kind": "file", "size": None, "sha256": None, "binary": None}
        entry = Entry(kind="file", size=4, sha256="new-digest", binary=False, content=b"data")
        assert guard.protect(record, entry, old_fingerprint=(5, "secret-digest")) == "credential_copy"
        assert record["size"] is record["sha256"] is record["binary"] is None
        assert "secret-digest" not in json.dumps(record)

    def test_guard_uses_digest_of_large_file(self, tmp_path, monkeypatch):
        from airedale import workspace_reader

        monkeypatch.setattr(workspace_reader, "DIFF_INPUT_LIMIT", 4096)
        path = tmp_path / "file"
        path.write_bytes(b"x" * 16384)
        fp = capture.operator_fingerprint(path)
        assert fp is not None
        reader = WorkspaceReader(tmp_path)
        try:
            entry = reader.read(("file",))
            assert entry.content is None
            guard = capture.CopyGuard({fp}, set())
            assert guard.matches("file", entry.size, entry.sha256)
            path.write_bytes(b"x" * (capture.FINGERPRINT_LIMIT + 1))
            larger = reader.read(("file",))
            assert not guard.matches("file", larger.size, larger.sha256)
        finally:
            reader.close()


class TestStorageLocation:
    async def test_git_mode_unsafe_storage_no_git_command(self, locations, git_repository, unsafe_storage):
        _, workspace, clone, _, _ = locations
        commands = []
        recorder = capture.GitCapture(
            workspace, clone, WorkdirCaptureConfig(), capture.CopyGuard(set(), set()), (), command_hook=commands.append
        )
        try:
            await recorder.baseline()
            result = await recorder.capture()
            assert result["status"] == "error" and result["reason"] == "unsafe_storage" and not commands
        finally:
            recorder.close()

    def test_xdg_cache_in_temp_refused(self, tmp_path, monkeypatch, unsafe_storage):
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(tmp_path / "workspace", tmp_path / "clone")
        assert not (tmp_path / "cache").exists()

    def test_home_in_temp_refused(self, tmp_path, monkeypatch, unsafe_storage):
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(tmp_path / "workspace", tmp_path / "clone")
        assert not (tmp_path / "home").exists()

    def test_cache_link_into_temp_refused(self, tmp_path, monkeypatch, unsafe_storage):
        target = tmp_path / "target"
        target.mkdir()
        alias = tmp_path / "alias"
        if os.name == "nt":
            make_symlink(alias, target, directory=True)
        else:
            alias.symlink_to(target, target_is_directory=True)
        monkeypatch.setenv("XDG_CACHE_HOME", str(alias))
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(tmp_path / "workspace", tmp_path / "clone")
        assert not list(target.iterdir())

    def test_case_alias_into_refused_root(self, locations, monkeypatch):
        _, workspace, clone, _, tmp = locations
        alias = tmp.with_name(tmp.name.upper())
        if not alias.exists():
            pytest.skip("case-insensitive filesystem required")
        monkeypatch.setenv("XDG_CACHE_HOME", str(alias / "not-created"))
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(workspace, clone)
        assert not (tmp / "not-created").exists()

    def test_cache_outside_ok(self, locations):
        _, workspace, clone, cache, _ = locations
        storage = capture.prepare_private_storage(workspace, clone)
        path = storage.path
        assert path.startswith(str(cache / "airedale") + os.sep)
        assert os.path.isdir(path)
        storage.close()
        assert not os.path.exists(path)

    def test_airedale_child_link_into_temp_refused(self, locations):
        _, workspace, clone, cache, tmp = locations
        cache.mkdir()
        storage = capture.prepare_private_storage(workspace, clone)
        storage.close()
        (cache / "airedale").rmdir()
        if os.name == "nt":
            make_symlink(cache / "airedale", tmp, directory=True)
        else:
            (cache / "airedale").symlink_to(tmp, target_is_directory=True)
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(workspace, clone)
        assert not list(tmp.iterdir())

    @pytest.mark.parametrize("exists", [False, True])
    def test_base_link_swapped_after_check(self, locations, monkeypatch, exists):
        _, workspace, clone, cache, tmp = locations
        if exists:
            cache.mkdir()
        alias = tmp / "alias"
        if os.name == "nt":
            make_symlink(alias, cache, directory=True)
        else:
            alias.symlink_to(cache, target_is_directory=True)
        target = tmp / "target"
        target.mkdir()
        monkeypatch.setenv("XDG_CACHE_HOME", str(alias))

        def swap():
            if os.name == "nt":
                os.rmdir(alias)
                make_symlink(alias, target, directory=True)
            else:
                alias.unlink()
                alias.symlink_to(target, target_is_directory=True)

        storage = capture.prepare_private_storage(workspace, clone, hook=swap)
        try:
            assert storage.path.startswith(str(cache / "airedale") + os.sep)
            assert not list(target.iterdir())
        finally:
            storage.close()

    def test_alias_base_uses_canonical_paths(self, locations, monkeypatch):
        _, workspace, clone, cache, tmp = locations
        alias = tmp / "alias"
        if os.name == "nt":
            make_symlink(alias, cache, directory=True)
        else:
            alias.symlink_to(cache, target_is_directory=True)
        monkeypatch.setenv("XDG_CACHE_HOME", str(alias))
        storage = capture.prepare_private_storage(workspace, clone)
        try:
            assert storage.path.startswith(str(cache) + os.sep)
        finally:
            storage.close()

    def test_canonical_airedale_replaced_after_check(self, locations):
        _, workspace, clone, cache, tmp = locations
        cache.mkdir()
        parent = cache / "airedale"
        parent.mkdir(mode=0o700)
        target = tmp / "target"
        target.mkdir()

        def swap():
            parent.rmdir()
            if os.name == "nt":
                make_symlink(parent, target, directory=True)
            else:
                parent.symlink_to(target, target_is_directory=True)

        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(workspace, clone, hook=swap)
        assert not list(target.iterdir())

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: mode bits; Windows: test_private_storage_refusals")
    def test_airedale_child_bad_mode_refused(self, locations):
        _, workspace, clone, cache, _ = locations
        cache.mkdir()
        (cache / "airedale").mkdir(mode=0o755)
        (cache / "airedale").chmod(0o755)
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(workspace, clone)

    @pytest.mark.skipif(os.name == "nt", reason="POSIX only: UID; Windows: test_private_storage_acl")
    def test_airedale_child_other_owner_refused(self, locations, monkeypatch):
        _, workspace, clone, _, _ = locations
        monkeypatch.setattr(capture.os, "getuid", lambda: -1)
        with pytest.raises(capture.CaptureError, match="unsafe_storage"):
            capture.prepare_private_storage(workspace, clone)
