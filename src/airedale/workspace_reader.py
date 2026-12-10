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


@dataclass(frozen=True)
class Meta:
    kind: str
    identity: tuple[int, int]
    size: int
    mtime_ns: int
    marker: tuple[int, ...]
    native: os.stat_result


@dataclass(frozen=True)
class Listed:
    name: str


@dataclass
class Directory:
    fd: int

    def close(self) -> None:
        os.close(self.fd)


@dataclass
class File:
    fd: int
    info: os.stat_result

    def close(self) -> None:
        os.close(self.fd)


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


def _meta(info: os.stat_result) -> Meta:
    return Meta(
        kind=_kind(info),
        identity=(info.st_dev, info.st_ino),
        size=info.st_size,
        mtime_ns=info.st_mtime_ns,
        marker=(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns),
        native=info,
    )


def _part(name: str) -> None:
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise ReaderError("changed_during_capture")


class WorkspaceReader:
    def __init__(self, root: str | Path, *, hook: Hook | None = None):
        if not reader_supported():
            raise ReaderError("unsafe_platform")
        self.root_path = os.fspath(root)
        self.hook = hook
        try:
            self.fd = os.open(self.root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as exc:
            raise ReaderError("baseline_failed") from exc
        try:
            root_stat = os.fstat(self.fd)
        except OSError as exc:
            os.close(self.fd)
            raise ReaderError("baseline_failed") from exc
        self.identity = (root_stat.st_dev, root_stat.st_ino)
        self.root = Directory(self.fd)

    def close(self) -> None:
        self.root.close()

    def check_root(self) -> None:
        try:
            fd = os.open(self.root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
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

    def lookup(self, parent: Directory, name: str) -> Meta | None:
        _part(name)
        try:
            return _meta(os.stat(name, dir_fd=parent.fd, follow_symlinks=False))
        except FileNotFoundError:
            return None
        except PermissionError as exc:
            raise ReaderError("unreadable") from exc
        except OSError as exc:
            raise ReaderError("changed_during_capture") from exc

    def stat_at(self, parent: Directory, name: str) -> Meta:
        return _meta(self._stat(parent.fd, name))

    def listing(self, directory: Directory) -> list[Listed]:
        try:
            with os.scandir(directory.fd) as entries:
                return [Listed(entry.name) for entry in entries]
        except PermissionError as exc:
            raise ReaderError("unreadable") from exc
        except OSError as exc:
            raise ReaderError("changed_during_capture") from exc

    def stat_listed(self, directory: Directory, listed: Listed) -> Meta:
        return self.stat_at(directory, listed.name)

    def open_directory_at(self, parent: Directory, name: str, before: Meta) -> Directory:
        fd, _ = self._open(parent.fd, name, before.native, directory=True)
        return Directory(fd)

    def open_file_at(self, parent: Directory, name: str, before: Meta) -> File:
        fd, info = self._open(parent.fd, name, before.native, directory=False)
        return File(fd, info)

    def open_directory(self, parts: tuple[str, ...]) -> Directory:
        directory = Directory(os.dup(self.root.fd))
        try:
            for name in parts:
                before = self.stat_at(directory, name)
                if before.kind != "directory":
                    raise ReaderError("changed_during_capture")
                child = self.open_directory_at(directory, name, before)
                directory.close()
                directory = child
            return directory
        except BaseException:
            directory.close()
            raise

    def names(self, parts: tuple[str, ...] = ()) -> list[str]:
        directory = self.open_directory(parts)
        try:
            return [item.name for item in self.listing(directory)]
        finally:
            directory.close()

    def read_at(self, parent: Directory, name: str, *, hash_limit: int | None = None) -> Entry:
        return self.read_stat(parent, name, self.stat_at(parent, name), hash_limit=hash_limit)

    def read_stat(self, parent: Directory, name: str, before: Meta, *, hash_limit: int | None = None) -> Entry:
        if before.kind != "file":
            return Entry(kind=before.kind, mtime_ns=before.mtime_ns, inode=before.identity[1])
        file = self.open_file_at(parent, name, before)
        try:
            return self._read_file(file.fd, file.info, HASH_LIMIT if hash_limit is None else hash_limit)
        finally:
            file.close()

    def read(self, parts: tuple[str, ...], *, hash_limit: int | None = None) -> Entry:
        if not parts:
            raise ReaderError("changed_during_capture")
        parent = self.open_directory(parts[:-1])
        try:
            return self.read_at(parent, parts[-1], hash_limit=hash_limit)
        finally:
            parent.close()

    def _read_file(self, fd: int, info: os.stat_result, hash_limit: int) -> Entry:
        digest = hashlib.sha256()
        retained = bytearray()
        binary_prefix = bytearray()
        count = 0
        try:
            while count < hash_limit:
                chunk = os.read(fd, min(_READ_SIZE, hash_limit - count))
                if not chunk:
                    break
                count += len(chunk)
                if len(binary_prefix) < 8000:
                    binary_prefix.extend(chunk[: 8000 - len(binary_prefix)])
                digest.update(chunk)
                if len(retained) < DIFF_INPUT_LIMIT:
                    retained.extend(chunk[: DIFF_INPUT_LIMIT - len(retained)])
            after = os.fstat(fd)
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            ):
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
