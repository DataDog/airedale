# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Descriptor-bound reads of workspace entries."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

HASH_LIMIT = 64 * 1024 * 1024
DIFF_INPUT_LIMIT = 1024 * 1024
_READ_SIZE = 64 * 1024


class ReaderError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def reader_supported() -> bool:
    return (
        os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
        and os.scandir in os.supports_fd
        and all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK"))
    )


@dataclass(frozen=True)
class Entry:
    kind: str
    size: int | None = None
    sha256: str | None = None
    binary: bool | None = None
    content: bytes | None = None
    mtime_ns: int | None = None
    inode: int | None = None
    reason: str | None = None


Hook = Callable[[str, str], None]


def _kind(info: os.stat_result) -> str:
    if stat.S_ISREG(info.st_mode):
        return "file"
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    return "other"


def _identity(info: os.stat_result) -> tuple[int, int, str]:
    return info.st_dev, info.st_ino, _kind(info)


def _part(name: str) -> None:
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise ReaderError("changed_during_capture")


class WorkspaceReader:
    def __init__(self, root: str | Path, *, hook: Hook | None = None):
        if not reader_supported():
            raise ReaderError("unsafe_platform")
        self.root = os.fspath(root)
        self.hook = hook
        try:
            self.fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as exc:
            raise ReaderError("baseline_failed") from exc
        try:
            root_stat = os.fstat(self.fd)
        except OSError as exc:
            os.close(self.fd)
            raise ReaderError("baseline_failed") from exc
        self.identity = (root_stat.st_dev, root_stat.st_ino)

    def close(self) -> None:
        os.close(self.fd)

    def check_root(self) -> None:
        try:
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) != self.identity:
                    raise ReaderError("changed_during_capture")
            finally:
                os.close(fd)
        except OSError as exc:
            raise ReaderError("changed_during_capture") from exc

    def _hook(self, phase: str, name: str) -> None:
        if self.hook:
            self.hook(phase, name)

    def _stat(self, parent: int, name: str) -> os.stat_result:
        _part(name)
        self._hook("before_stat", name)
        try:
            return os.stat(name, dir_fd=parent, follow_symlinks=False)
        except PermissionError as exc:
            raise ReaderError("unreadable") from exc
        except OSError as exc:
            raise ReaderError("changed_during_capture") from exc

    def _open(self, parent: int, name: str, before: os.stat_result, *, directory: bool) -> tuple[int, os.stat_result]:
        self._hook("before_open", name)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
        flags |= os.O_DIRECTORY if directory else os.O_NONBLOCK
        try:
            fd = os.open(name, flags, dir_fd=parent)
        except PermissionError as exc:
            raise ReaderError("unreadable") from exc
        except OSError as exc:
            raise ReaderError("changed_during_capture") from exc
        try:
            after = os.fstat(fd)
            if _identity(before) != _identity(after) or after.st_dev != self.identity[0]:
                raise ReaderError("changed_during_capture")
            if _kind(after) != ("directory" if directory else "file"):
                raise ReaderError("changed_during_capture")
            self._hook("after_open", name)
            return fd, after
        except BaseException:
            os.close(fd)
            raise

    def open_directory(self, parts: tuple[str, ...]) -> int:
        fd = os.dup(self.fd)
        try:
            for name in parts:
                before = self._stat(fd, name)
                if _kind(before) != "directory":
                    raise ReaderError("changed_during_capture")
                child, _ = self._open(fd, name, before, directory=True)
                os.close(fd)
                fd = child
            return fd
        except BaseException:
            os.close(fd)
            raise

    def names(self, parts: tuple[str, ...] = ()) -> list[str]:
        fd = self.open_directory(parts)
        try:
            with os.scandir(fd) as entries:
                return [entry.name for entry in entries]
        except PermissionError as exc:
            raise ReaderError("unreadable") from exc
        except OSError as exc:
            raise ReaderError("changed_during_capture") from exc
        finally:
            os.close(fd)

    def read_at(self, parent: int, name: str, *, hash_limit: int | None = None) -> Entry:
        return self.read_stat(parent, name, self._stat(parent, name), hash_limit=hash_limit)

    def read_stat(self, parent: int, name: str, before: os.stat_result, *, hash_limit: int | None = None) -> Entry:
        kind = _kind(before)
        if kind != "file":
            return Entry(kind=kind, mtime_ns=before.st_mtime_ns, inode=before.st_ino)
        fd, opened = self._open(parent, name, before, directory=False)
        try:
            return self._read_file(fd, opened, HASH_LIMIT if hash_limit is None else hash_limit)
        finally:
            os.close(fd)

    def read(self, parts: tuple[str, ...], *, hash_limit: int | None = None) -> Entry:
        if not parts:
            raise ReaderError("changed_during_capture")
        parent = self.open_directory(parts[:-1])
        try:
            return self.read_at(parent, parts[-1], hash_limit=hash_limit)
        finally:
            os.close(parent)

    def _read_file(self, fd: int, info: os.stat_result, hash_limit: int) -> Entry:
        digest = hashlib.sha256()
        retained = bytearray()
        binary_prefix = bytearray()
        count = 0
        try:
            while count < hash_limit:
                chunk = os.read(fd, min(_READ_SIZE, hash_limit - count))
                if not chunk:
                    if count != info.st_size:
                        return Entry(kind="file", reason="changed_during_capture")
                    return Entry(
                        kind="file",
                        size=count,
                        sha256=digest.hexdigest(),
                        binary=b"\0" in binary_prefix,
                        content=bytes(retained) if count <= DIFF_INPUT_LIMIT else None,
                        mtime_ns=info.st_mtime_ns,
                        inode=info.st_ino,
                    )
                count += len(chunk)
                if len(binary_prefix) < 8000:
                    binary_prefix.extend(chunk[: 8000 - len(binary_prefix)])
                digest.update(chunk)
                if len(retained) < DIFF_INPUT_LIMIT:
                    retained.extend(chunk[: DIFF_INPUT_LIMIT - len(retained)])
            if os.fstat(fd).st_size != info.st_size:
                return Entry(kind="file", reason="changed_during_capture")
            if info.st_size > hash_limit:
                return Entry(
                    kind="file",
                    size=info.st_size,
                    binary=b"\0" in binary_prefix,
                    mtime_ns=info.st_mtime_ns,
                    inode=info.st_ino,
                    reason="too_large",
                )
            if info.st_size == count:
                return Entry(
                    kind="file",
                    size=count,
                    sha256=digest.hexdigest(),
                    binary=b"\0" in binary_prefix,
                    content=bytes(retained) if count <= DIFF_INPUT_LIMIT else None,
                    mtime_ns=info.st_mtime_ns,
                    inode=info.st_ino,
                )
            return Entry(kind="file", reason="changed_during_capture")
        except PermissionError:
            return Entry(kind="file", reason="unreadable")
        except OSError:
            return Entry(kind="file", reason="changed_during_capture")
