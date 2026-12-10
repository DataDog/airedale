# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Descriptor-bound reads of workspace entries."""

from __future__ import annotations

import hashlib
import ntpath
import os
import stat
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from airedale import nt_files as nt

if sys.platform == "win32":
    try:
        import msvcrt
    except ImportError:
        msvcrt = None

if TYPE_CHECKING:
    from pathlib import Path

HASH_LIMIT = 64 * 1024 * 1024
DIFF_INPUT_LIMIT = 1024 * 1024
_READ_SIZE = 64 * 1024


class ReaderError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def reader_supported(os_name: str = os.name) -> bool:
    if os_name == "nt":
        return (
            sys.platform == "win32"
            and msvcrt is not None
            and nt.available()
            and sys.getwindowsversion().platform_version[2] >= 17763
        )
    if os_name != "posix":
        return False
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
    native: os.stat_result | None = None


@dataclass(frozen=True)
class Listed:
    name: str
    meta: Meta | None = None


@dataclass
class Directory:
    fd: int
    windows: bool = False
    owned: bool = True

    def close(self) -> None:
        if not self.owned:
            return
        if self.windows:
            nt.close_handle(self.fd)
        else:
            os.close(self.fd)


@dataclass
class File:
    fd: int
    info: os.stat_result | Meta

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


def _flag(name: str) -> int:
    return getattr(os, name)


def _part(name: str) -> None:
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise ReaderError("changed_during_capture")


class WorkspaceReader:
    def __new__(cls, root: str | Path, *, hook: Hook | None = None) -> WorkspaceReader:
        if cls is WorkspaceReader and sys.platform == "win32":
            return object.__new__(NtWorkspaceReader)
        return object.__new__(cls)

    def __init__(self, root: str | Path, *, hook: Hook | None = None):
        if not reader_supported():
            raise ReaderError("unsafe_platform")
        self.root_path = os.fspath(root)
        self.hook = hook
        try:
            self.fd = os.open(
                self.root_path, os.O_RDONLY | _flag("O_DIRECTORY") | _flag("O_NOFOLLOW") | _flag("O_CLOEXEC")
            )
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
            fd = os.open(self.root_path, os.O_RDONLY | _flag("O_DIRECTORY") | _flag("O_NOFOLLOW") | _flag("O_CLOEXEC"))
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
        flags = os.O_RDONLY | _flag("O_NOFOLLOW") | _flag("O_CLOEXEC")
        flags |= _flag("O_DIRECTORY") if directory else _flag("O_NONBLOCK")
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
        assert before.native is not None
        fd, _ = self._open(parent.fd, name, before.native, directory=True)
        return Directory(fd)

    def open_file_at(self, parent: Directory, name: str, before: Meta) -> File:
        assert before.native is not None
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
            assert isinstance(file.info, os.stat_result)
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

    def git_blob_id(self, parts: tuple[str, ...], algorithm: str) -> str:
        if not parts or algorithm not in ("sha1", "sha256"):
            raise ReaderError("changed_during_capture")
        parent = self.open_directory(parts[:-1])
        try:
            before = self.stat_at(parent, parts[-1])
            if before.kind != "file":
                raise ReaderError("changed_during_capture")
            file = self.open_file_at(parent, parts[-1], before)
            try:
                info = file.info if isinstance(file.info, Meta) else _meta(file.info)
                digest = hashlib.new(algorithm)
                digest.update(f"blob {info.size}\0".encode("ascii"))
                count = 0
                while count < info.size:
                    chunk = os.read(file.fd, min(_READ_SIZE, info.size - count))
                    if not chunk:
                        break
                    digest.update(chunk)
                    count += len(chunk)
                if isinstance(file.info, Meta):
                    if sys.platform != "win32" or msvcrt is None:
                        raise ReaderError("unsafe_platform")
                    after = _nt_facts(msvcrt.get_osfhandle(file.fd))
                else:
                    after = _meta(os.fstat(file.fd))
                if count != info.size or after.marker != info.marker:
                    raise ReaderError("changed_during_capture")
                return digest.hexdigest()
            except PermissionError as exc:
                raise ReaderError("unreadable") from exc
            except OSError as exc:
                raise ReaderError("changed_during_capture") from exc
            finally:
                file.close()
        finally:
            parent.close()

    def _read_file(self, fd: int, info: os.stat_result, hash_limit: int) -> Entry:
        return self._read_common(fd, _meta(info), hash_limit, lambda: _meta(os.fstat(fd)))

    def _read_common(self, fd: int, info: Meta, hash_limit: int, query: Callable[[], Meta]) -> Entry:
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
            after = query()
            if after.marker != info.marker:
                return Entry(kind="file", reason="changed_during_capture")
            if info.size > hash_limit:
                return Entry(
                    kind="file",
                    size=info.size,
                    binary=b"\0" in binary_prefix,
                    mtime_ns=info.mtime_ns,
                    inode=info.identity[1],
                    reason="too_large",
                )
            if info.size == count:
                return Entry(
                    kind="file",
                    size=count,
                    sha256=digest.hexdigest(),
                    binary=b"\0" in binary_prefix,
                    content=bytes(retained) if count <= DIFF_INPUT_LIMIT else None,
                    mtime_ns=info.mtime_ns,
                    inode=info.identity[1],
                )
            return Entry(kind="file", reason="changed_during_capture")
        except PermissionError:
            return Entry(kind="file", reason="unreadable")
        except ReaderError as exc:
            return Entry(kind="file", reason=exc.reason)
        except OSError:
            return Entry(kind="file", reason="changed_during_capture")


def _nt_kind(attributes: int, tag: int) -> str:
    if attributes & 0x400:
        return "symlink" if tag & 0x20000000 else "other"
    if attributes & (0x1000 | 0x40000 | 0x400000):
        return "other"
    return "directory" if attributes & 0x10 else "file"


def _nt_reason(exc: nt.NtError) -> str:
    return "unreadable" if exc.category == "denied" else "changed_during_capture"


def _nt_time(ticks: int) -> int:
    return (ticks - 116444736000000000) * 100


def _nt_facts(handle: int) -> Meta:
    try:
        tag_data = nt.query_information(handle, 35, 8)
        basic = nt.query_information(handle, 4, 40)
        standard = nt.query_information(handle, 5, 24)
        internal = nt.query_information(handle, 6, 8)
        volume = nt.query_information(handle, 1, 1024, volume=True)
        attributes, tag = struct.unpack_from("<II", tag_data)
        last_write, change = struct.unpack_from("<qq", basic, 16)
        size = struct.unpack_from("<q", standard, 8)[0]
        pending = standard[20]
        file_id = struct.unpack_from("<q", internal)[0]
        serial = struct.unpack_from("<I", volume, 8)[0]
        if pending or size < 0 or bool(standard[21]) != bool(attributes & 0x10):
            raise ReaderError("changed_during_capture")
        kind = _nt_kind(attributes, tag)
        return Meta(kind, (serial, file_id), size, _nt_time(last_write), (serial, file_id, size, last_write, change))
    except nt.NtError as exc:
        raise ReaderError(_nt_reason(exc)) from exc
    except (struct.error, IndexError) as exc:
        raise ReaderError("changed_during_capture") from exc


def _nt_case_clear(handle: int) -> None:
    try:
        data = nt.query_information(handle, 71, 4)
        if struct.unpack_from("<I", data)[0] != 0:
            raise ReaderError("changed_during_capture")
    except (nt.NtError, struct.error) as exc:
        raise ReaderError("changed_during_capture") from exc


class NtWorkspaceReader(WorkspaceReader):
    _SYNCHRONIZE = 0x100000
    _READ_ATTRIBUTES = 0x80
    _OPEN_REPARSE = 0x200000
    _SYNCHRONOUS = 0x20
    _NO_RECALL = 0x400000
    _DIRECTORY = 1
    _NON_DIRECTORY = 0x40
    _SEQUENTIAL = 4

    def __init__(self, root: str | Path, *, hook: Hook | None = None):
        given = os.fspath(root)
        if not nt.valid_root_form(given) or not reader_supported("nt"):
            raise ReaderError("unsafe_platform")
        resolved = os.path.abspath(given)
        drive, tail = ntpath.splitdrive(resolved)
        parts = tuple(part for part in tail.replace("/", "\\").split("\\") if part)
        if not nt.valid_root_form(resolved) or not parts or not all(nt.valid_name(part) for part in parts):
            raise ReaderError("unsafe_platform")
        self.root_path = "\\??\\" + drive + "\\" + "\\".join(parts)
        self.hook = hook
        try:
            handle = self._open_root()
        except nt.NtError as exc:
            raise ReaderError("baseline_failed") from exc
        self.root = Directory(handle, windows=True)
        try:
            info = _nt_facts(handle)
            _nt_case_clear(handle)
            filesystem = nt.query_information(handle, 5, 1024, volume=True)
            device = nt.query_information(handle, 4, 8, volume=True)
            length = struct.unpack_from("<I", filesystem, 8)[0]
            if length % 2 or 12 + length > len(filesystem):
                raise ReaderError("unsafe_platform")
            name = filesystem[12 : 12 + length].decode("utf-16-le", "strict")
            device_type, characteristics = struct.unpack_from("<II", device)
            if info.kind != "directory" or name != "NTFS" or device_type != 7 or characteristics & 0x10:
                raise ReaderError("unsafe_platform")
            self.identity = info.identity
        except (ReaderError, nt.NtError, struct.error, UnicodeError) as exc:
            self.root.close()
            raise ReaderError("unsafe_platform") from exc

    def _open_root(self) -> int:
        return nt.open_handle(
            self.root_path,
            parent=None,
            access=1 | self._READ_ATTRIBUTES | self._SYNCHRONIZE,
            share=7,
            disposition=1,
            options=self._DIRECTORY | self._SYNCHRONOUS | self._OPEN_REPARSE,
        )

    def check_root(self) -> None:
        try:
            handle = self._open_root()
            try:
                if _nt_facts(handle).identity != self.identity:
                    raise ReaderError("changed_during_capture")
                _nt_case_clear(self.root.fd)
            finally:
                nt.close_handle(handle)
        except nt.NtError as exc:
            raise ReaderError("changed_during_capture") from exc

    def _lookup(self, parent: Directory, name: str, *, hook: bool) -> Meta | None:
        if not nt.valid_name(name):
            raise ReaderError("changed_during_capture")
        if hook:
            self._hook("before_stat", name)
        try:
            handle = nt.open_handle(
                name,
                parent=parent.fd,
                access=self._READ_ATTRIBUTES | self._SYNCHRONIZE,
                share=7,
                disposition=1,
                options=self._SYNCHRONOUS | self._OPEN_REPARSE | self._NO_RECALL,
            )
        except nt.NtError as exc:
            if exc.category == "missing":
                return None
            raise ReaderError(_nt_reason(exc)) from exc
        try:
            return _nt_facts(handle)
        finally:
            nt.close_handle(handle)

    def lookup(self, parent: Directory, name: str) -> Meta | None:
        return self._lookup(parent, name, hook=False)

    def stat_at(self, parent: Directory, name: str) -> Meta:
        result = self._lookup(parent, name, hook=True)
        if result is None:
            raise ReaderError("changed_during_capture")
        return result

    def listing(self, directory: Directory) -> list[Listed]:
        try:
            records = nt.list_directory(directory.fd)
        except nt.NtError as exc:
            raise ReaderError(_nt_reason(exc)) from exc
        return [
            Listed(
                record.name,
                Meta(
                    _nt_kind(record.attributes, record.reparse_tag),
                    (self.identity[0], record.file_id),
                    record.size,
                    _nt_time(record.last_write_time),
                    (self.identity[0], record.file_id, record.size, record.last_write_time, record.change_time),
                ),
            )
            for record in records
        ]

    def stat_listed(self, directory: Directory, listed: Listed) -> Meta:
        if not nt.valid_name(listed.name) or listed.meta is None:
            raise ReaderError("changed_during_capture")
        self._hook("before_stat", listed.name)
        return listed.meta

    def _open_checked(self, parent: Directory, name: str, before: Meta, *, directory: bool) -> tuple[int, Meta]:
        if not nt.valid_name(name):
            raise ReaderError("changed_during_capture")
        self._hook("before_open", name)
        try:
            handle = nt.open_handle(
                name,
                parent=parent.fd,
                access=1 | self._READ_ATTRIBUTES | self._SYNCHRONIZE,
                share=7 if directory else 5,
                disposition=1,
                options=self._SYNCHRONOUS
                | self._OPEN_REPARSE
                | (self._DIRECTORY if directory else self._NON_DIRECTORY | self._SEQUENTIAL | self._NO_RECALL),
            )
        except nt.NtError as exc:
            raise ReaderError(_nt_reason(exc)) from exc
        try:
            after = _nt_facts(handle)
            expected = "directory" if directory else "file"
            if after.identity != before.identity or after.identity[0] != self.identity[0] or after.kind != expected:
                raise ReaderError("changed_during_capture")
            if directory:
                _nt_case_clear(handle)
            self._hook("after_open", name)
            return handle, after
        except BaseException:
            nt.close_handle(handle)
            raise

    def open_directory_at(self, parent: Directory, name: str, before: Meta) -> Directory:
        handle, _ = self._open_checked(parent, name, before, directory=True)
        return Directory(handle, windows=True)

    def open_file_at(self, parent: Directory, name: str, before: Meta) -> File:
        handle, info = self._open_checked(parent, name, before, directory=False)
        try:
            if sys.platform != "win32" or msvcrt is None:
                raise ReaderError("unsafe_platform")
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            nt.close_handle(handle)
            raise
        return File(fd, info)

    def open_directory(self, parts: tuple[str, ...]) -> Directory:
        parent = Directory(self.root.fd, windows=True, owned=False)
        try:
            for name in parts:
                before = self.stat_at(parent, name)
                if before.kind != "directory":
                    raise ReaderError("changed_during_capture")
                child = self.open_directory_at(parent, name, before)
                parent.close()
                parent = child
            return parent
        except BaseException:
            parent.close()
            raise

    def read_stat(self, parent: Directory, name: str, before: Meta, *, hash_limit: int | None = None) -> Entry:
        if before.kind != "file":
            return Entry(kind=before.kind, mtime_ns=before.mtime_ns, inode=before.identity[1])
        file = self.open_file_at(parent, name, before)
        try:
            assert isinstance(file.info, Meta)
            if sys.platform != "win32" or msvcrt is None:
                raise ReaderError("unsafe_platform")
            get_handle = msvcrt.get_osfhandle
            return self._read_common(
                file.fd,
                file.info,
                HASH_LIMIT if hash_limit is None else hash_limit,
                lambda: _nt_facts(get_handle(file.fd)),
            )
        finally:
            file.close()
