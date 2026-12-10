# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for descriptor-bound workspace reads."""

from __future__ import annotations

import os
import subprocess
import threading
import time

import pytest
from support.windows_links import make_symlink, retry_windows_access

from airedale import workspace_reader as module
from airedale.workspace_reader import ReaderError, WorkspaceReader

windows = os.name == "nt"


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "d").mkdir()
    (root / "d" / "f").write_bytes(b"inside")
    (outside / "f").write_bytes(b"outside marker")
    return root, outside


def link_to(link, target, *, directory=False):
    if windows:
        make_symlink(link, target, directory=directory)
    else:
        link.symlink_to(target, target_is_directory=directory)


def read(tree, hook=None):
    root, _ = tree
    reader = WorkspaceReader(root, hook=hook)
    try:
        return reader.read(("d", "f"))
    finally:
        reader.close()


def swap_to_link(root, outside):
    (root / "d").rename(root / "moved")
    link_to(root / "d", outside, directory=True)


@pytest.mark.parametrize("algorithm", ["sha1", "sha256"])
@pytest.mark.parametrize("data", [b"", b"hello\n", b"a" * (module._READ_SIZE + 1)])
def test_git_blob_id_matches_git(tmp_path, algorithm, data):
    root = tmp_path / "root"
    root.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "-q", f"--object-format={algorithm}", str(root)], check=True, env=env)
    (root / "file").write_bytes(data)
    expected = subprocess.check_output(["git", "hash-object", "file"], cwd=root, text=True, env=env).strip()
    reader = WorkspaceReader(root)
    try:
        assert reader.git_blob_id(("file",), algorithm) == expected
    finally:
        reader.close()


@pytest.mark.skipif(windows, reason="POSIX only: write during the read; Windows: test_change_during_read_writer_opens")
def test_git_blob_id_refuses_change_during_read(tmp_path, monkeypatch):
    path = tmp_path / "file"
    path.write_bytes(b"a" * (module._READ_SIZE + 1))
    original = os.read
    changed = False

    def change(fd, size):
        nonlocal changed
        data = original(fd, size)
        if not changed:
            path.write_bytes(b"changed")
            changed = True
        return data

    reader = WorkspaceReader(tmp_path)
    try:
        monkeypatch.setattr(module.os, "read", change)
        with pytest.raises(ReaderError, match="changed_during_capture"):
            reader.git_blob_id(("file",), "sha1")
        assert changed
    finally:
        reader.close()


def test_link_before_stat(tree):
    root, outside = tree
    swap_to_link(root, outside)
    reader = WorkspaceReader(root)
    try:
        entry = reader.read(("d",))
        assert entry.kind == "symlink" and entry.content is None
        with pytest.raises(ReaderError, match="changed_during_capture"):
            reader.read(("d", "f"))
    finally:
        reader.close()


def test_link_between_stat_and_open(tree):
    root, outside = tree

    def hook(phase, name):
        if phase == "before_open" and name == "d":
            swap_to_link(root, outside)

    with pytest.raises(ReaderError, match="changed_during_capture"):
        read(tree, hook)


def test_directory_between_stat_and_open(tree):
    root, outside = tree

    def hook(phase, name):
        if phase == "before_open" and name == "d":
            (root / "d").rename(root / "moved")
            outside.rename(root / "d")

    with pytest.raises(ReaderError, match="changed_during_capture"):
        read(tree, hook)


@pytest.mark.parametrize("replacement", ["link", "directory"])
def test_swap_after_open(tree, replacement):
    root, outside = tree

    def hook(phase, name):
        if phase == "after_open" and name == "d":
            (root / "d").rename(root / "moved")
            if replacement == "link":
                link_to(root / "d", outside, directory=True)
            else:
                outside.rename(root / "d")

    assert read(tree, hook).content == b"inside"


def test_moved_in_directory_is_content(tree):
    root, outside = tree
    (root / "d").rename(root / "moved")
    outside.rename(root / "d")
    assert read(tree).content == b"outside marker"


def test_swap_under_load(tree):
    root, outside = tree
    stop = threading.Event()
    errors = []

    def swap():
        while not stop.is_set():
            try:
                retry_windows_access(lambda: (root / "d").rename(root / "real"))
                link_to(root / "d", outside, directory=True)
                if windows:
                    retry_windows_access(lambda: os.rmdir(root / "d"))
                else:
                    (root / "d").unlink()
                retry_windows_access(lambda: (root / "real").rename(root / "d"))
            except OSError as exc:
                errors.append(exc)
                break

    thread = threading.Thread(target=swap)
    thread.start()
    try:
        until = time.monotonic() + 2
        while time.monotonic() < until:
            try:
                assert read(tree).content == b"inside"
            except ReaderError as exc:
                assert exc.reason == "changed_during_capture"
    finally:
        stop.set()
        thread.join()
    assert not errors


def _check_root_replacement(tree, removed):
    root, _ = tree
    reader = WorkspaceReader(root)
    try:
        root.rename(root.parent / "old")
        if not removed:
            root.mkdir()
        with pytest.raises(ReaderError, match="changed_during_capture"):
            reader.check_root()
    finally:
        reader.close()


def test_root_replaced(tree):
    _check_root_replacement(tree, False)


def test_root_removed(tree):
    _check_root_replacement(tree, True)


def test_part_with_slash_refused(tree, monkeypatch):
    root, outside = tree
    link_to(root / "link", outside, directory=True)
    reader = WorkspaceReader(root)
    calls = []
    original_stat, original_open = os.stat, os.open

    def stat_spy(path, *args, **kwargs):
        calls.append(path)
        return original_stat(path, *args, **kwargs)

    def open_spy(path, *args, **kwargs):
        calls.append(path)
        return original_open(path, *args, **kwargs)

    if windows:
        original_nt_open = module.nt.open_handle

        def nt_open_spy(*args, **kwargs):
            calls.append(args[0])
            return original_nt_open(*args, **kwargs)

        monkeypatch.setattr(module.nt, "open_handle", nt_open_spy)
    else:
        monkeypatch.setattr(module.os, "stat", stat_spy)
        monkeypatch.setattr(module.os, "open", open_spy)
    try:
        for part in ("", "link/", "a/b"):
            with pytest.raises(ReaderError, match="changed_during_capture"):
                reader.read((part,))
        assert not calls
    finally:
        reader.close()


def test_final_link_refused(tree):
    root, outside = tree
    link_to(root / "link", outside / "f")
    reader = WorkspaceReader(root)
    try:
        entry = reader.read(("link",))
        assert entry.kind == "symlink" and entry.content is None
    finally:
        reader.close()


@pytest.mark.skipif(windows, reason="POSIX only: FIFO; Windows: test_offline_file_is_other")
def test_fifo_not_read(tree):
    root, _ = tree
    os.mkfifo(root / "fifo")
    reader = WorkspaceReader(root)
    try:
        assert reader.read(("fifo",)).kind == "other"
    finally:
        reader.close()


@pytest.mark.skipif(windows, reason="POSIX only: device identity; Windows: test_other_volume_not_entered")
def test_other_device_not_entered(tree, monkeypatch):
    root, _ = tree
    reader = WorkspaceReader(root)
    real_stat, real_fstat = os.stat, os.fstat

    def change_device(info):
        values = list(info)
        values[2] = reader.identity[0] + 1
        return os.stat_result(values)

    def stat_spy(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        return change_device(info) if path == "d" else info

    def fstat_spy(fd):
        return change_device(real_fstat(fd))

    monkeypatch.setattr(module.os, "stat", stat_spy)
    monkeypatch.setattr(module.os, "fstat", fstat_spy)
    try:
        with pytest.raises(ReaderError, match="changed_during_capture"):
            reader.read(("d", "f"))
    finally:
        reader.close()


@pytest.mark.skipif(windows, reason="POSIX only: file mode; Windows: test_unreadable_file_with_deny_entry")
def test_unreadable_file(tree):
    if os.geteuid() == 0:
        pytest.skip("root can read mode 000 files")
    root, _ = tree
    (root / "d" / "f").chmod(0)
    reader = WorkspaceReader(root)
    try:
        with pytest.raises(ReaderError, match="unreadable"):
            reader.read(("d", "f"))
    finally:
        reader.close()


@pytest.mark.skipif(windows, reason="POSIX only: O_* flags; Windows: not applicable, NT capability checks")
@pytest.mark.parametrize("flag", ["O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK"])
def test_missing_flag(tree, monkeypatch, flag):
    monkeypatch.delattr(module.os, flag)
    with pytest.raises(ReaderError, match="unsafe_platform"):
        WorkspaceReader(tree[0])


@pytest.mark.skipif(windows, reason="POSIX only: dir_fd; Windows: not applicable, NT capability checks")
@pytest.mark.parametrize(
    "attr,func",
    [
        ("supports_dir_fd", "open"),
        ("supports_dir_fd", "stat"),
        ("supports_follow_symlinks", "stat"),
        ("supports_fd", "scandir"),
    ],
)
def test_missing_function(tree, monkeypatch, attr, func):
    monkeypatch.setattr(module.os, attr, getattr(module.os, attr) - {getattr(module.os, func)})
    with pytest.raises(ReaderError, match="unsafe_platform"):
        WorkspaceReader(tree[0])


def test_binary_prefix_when_text_is_not_retained(tree, monkeypatch):
    root, _ = tree
    (root / "d" / "f").write_bytes(b"x" * 5000 + b"\0" + b"y" * 5000)
    monkeypatch.setattr(module, "DIFF_INPUT_LIMIT", 4096)
    entry = read(tree)
    assert entry.content is None and entry.binary is True


def test_one_read_per_file(tree, monkeypatch):
    calls = []
    original = os.read

    def spy(fd, count):
        calls.append(count)
        return original(fd, count)

    monkeypatch.setattr(module.os, "read", spy)
    entry = read(tree)
    assert entry.content == b"inside"
    assert len(calls) == 2


def test_hash_and_diff_limits(tree, monkeypatch):
    monkeypatch.setattr(module, "DIFF_INPUT_LIMIT", 3)
    result = read(tree)
    assert result.size == 6 and result.sha256 is not None and result.content is None
    monkeypatch.setattr(module, "HASH_LIMIT", 4)
    result = read(tree)
    assert result.size == 6 and result.sha256 is None and result.reason == "too_large"


@pytest.mark.skipif(windows, reason="POSIX only: write during the read; Windows: test_change_during_read_writer_opens")
@pytest.mark.parametrize("at_limit", [False, True])
def test_same_size_change_during_read_is_refused(tree, monkeypatch, at_limit):
    root, _ = tree
    path = root / "d" / "f"
    path.write_bytes(b"a" * 65536 + b"b" * 65536)
    before = path.stat()
    original = os.read
    changed = False

    def change(fd, count):
        nonlocal changed
        data = original(fd, count)
        if not changed and (os.fstat(fd).st_dev, os.fstat(fd).st_ino) == (before.st_dev, before.st_ino):
            changed = True
            path.write_bytes(b"c" * 65536 + b"d" * 65536)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return data

    if at_limit:
        monkeypatch.setattr(module, "HASH_LIMIT", before.st_size)
    monkeypatch.setattr(module.os, "read", change)
    result = read(tree)
    assert changed and result.reason == "changed_during_capture"
    assert result.size is result.sha256 is result.binary is result.content is None


@pytest.mark.skipif(windows, reason="POSIX only: write during the read; Windows: test_change_during_read_writer_opens")
@pytest.mark.parametrize("new", [b"changed and longer", b"x"])
def test_file_grows_and_shrinks_during_read(tree, monkeypatch, new):
    root, _ = tree
    original = os.read

    def change(fd, count):
        (root / "d" / "f").write_bytes(new)
        return original(fd, count)

    monkeypatch.setattr(module.os, "read", change)
    result = read(tree)
    assert result.reason == "changed_during_capture"
    assert result.size is None and result.sha256 is None and result.content is None
