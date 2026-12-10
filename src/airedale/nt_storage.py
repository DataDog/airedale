# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Private capture storage on local Windows file systems."""

from __future__ import annotations

import contextlib
import os
import secrets
import struct
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from airedale import nt_files as nt
from airedale import workspace_reader

if sys.platform == "win32":
    import msvcrt

if TYPE_CHECKING:
    from collections.abc import Callable

_SYNC = 0x100000
_READ_ATTRIBUTES = 0x80
_WRITE_ATTRIBUTES = 0x100
_READ_CONTROL = 0x20000
_DELETE = 0x10000
_DIRECTORY = 1
_NON_DIRECTORY = 0x40
_SEQUENTIAL = 4
_SYNCHRONOUS = 0x20
_OPEN_REPARSE = 0x200000
_OPTIONS = _SYNCHRONOUS | _OPEN_REPARSE


class StorageError(Exception):
    pass


def _nt_path(path: str) -> str:
    if not nt.valid_root_form(path):
        raise StorageError("unsafe storage")
    return "\\??\\" + path.replace("/", "\\")


def _open(
    name: str,
    parent: int | None,
    access: int,
    disposition: int,
    options: int,
    *,
    share: int = 7,
    security: bytes | None = None,
) -> int:
    return nt.open_handle(
        name,
        parent=parent,
        access=access | _SYNC,
        share=share,
        disposition=disposition,
        options=options | _OPTIONS,
        security=security,
    )


def _check_directory(handle: int, user: bytes | None = None) -> tuple[int, int]:
    facts = workspace_reader._nt_facts(handle)
    if facts.kind != "directory":
        raise StorageError("unsafe storage")
    if user is not None and not nt.private_security_descriptor_allowed(nt.query_security(handle), user):
        raise StorageError("unsafe storage")
    return facts.identity


def create_directory(parent: int, name: str) -> int:
    return _open(name, parent, 1 | _READ_ATTRIBUTES, 2, _DIRECTORY)


def _fd(handle: int, flags: int) -> int:
    try:
        if sys.platform != "win32":
            raise StorageError("Windows required")
        return msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
    except BaseException:
        nt.close_handle(handle)
        raise


def create_file(parent: int, name: str) -> tuple[int, int]:
    handle = _open(name, parent, 2 | _READ_ATTRIBUTES | _WRITE_ATTRIBUTES, 2, _NON_DIRECTORY | _SEQUENTIAL, share=1)
    return handle, _fd(handle, os.O_WRONLY)


def write_file(parent: int, name: str, data: bytes) -> None:
    _, fd = create_file(parent, name)
    try:
        offset = 0
        while offset < len(data):
            count = os.write(fd, data[offset:])
            if count <= 0:
                raise StorageError("write failed")
            offset += count
    finally:
        os.close(fd)


def _delete_entry(parent: int, name: str, attributes: int) -> None:
    is_directory = bool(attributes & 0x10) and not bool(attributes & 0x400)
    access = _DELETE | _READ_ATTRIBUTES | _WRITE_ATTRIBUTES | (1 if is_directory else 0)
    handle = _open(name, parent, access, 1, _DIRECTORY if is_directory else 0)
    try:
        data = nt.query_information(handle, 35, 8)
        actual_attributes = struct.unpack_from("<I", data)[0]
        if is_directory and actual_attributes & 0x10 and not actual_attributes & 0x400:
            _delete_children(handle)
        elif is_directory and not actual_attributes & 0x400:
            raise StorageError("changed storage")
        nt.delete_handle(handle)
    finally:
        nt.close_handle(handle)


def _delete_children(parent: int) -> None:
    for entry in nt.list_directory(parent):
        _delete_entry(parent, entry.name, entry.attributes)


@dataclass
class NtPrivateStorage:
    path: str
    parent_fd: int
    fd: int
    name: str

    def close(self) -> None:
        try:
            try:
                _delete_children(self.fd)
                nt.delete_handle(self.fd)
            finally:
                nt.close_handle(self.fd)
        finally:
            nt.close_handle(self.parent_fd)


def prepare(
    base: str,
    refused: tuple[str, ...],
    inside: Callable[[str, tuple[str, ...]], bool],
    hook: Callable[[], None] | None = None,
) -> NtPrivateStorage:
    base = os.path.realpath(base)
    parent_path = os.path.join(base, "airedale")
    if inside(base, refused) or inside(os.path.realpath(parent_path), refused):
        raise StorageError("unsafe storage")
    if hook:
        hook()
    base_handle: int | None = None
    parent: int | None = None
    capture: int | None = None
    name = ""
    path = ""
    try:
        os.makedirs(base, mode=0o700, exist_ok=True)
        user = nt.current_user_sid()
        descriptor = nt.build_private_security_descriptor(user)
        base_handle = _open(_nt_path(base), None, _READ_ATTRIBUTES, 1, _DIRECTORY)
        _check_directory(base_handle)
        parent = _open("airedale", base_handle, _READ_ATTRIBUTES | _READ_CONTROL, 3, _DIRECTORY, security=descriptor)
        identity = _check_directory(parent, user)
        if os.path.realpath(parent_path) != parent_path:
            raise StorageError("unsafe storage")
        check = _open(_nt_path(parent_path), None, _READ_ATTRIBUTES, 1, _DIRECTORY)
        try:
            if _check_directory(check) != identity:
                raise StorageError("unsafe storage")
        finally:
            nt.close_handle(check)
        for _ in range(10):
            name = "capture-" + secrets.token_hex(16)
            try:
                capture = _open(
                    name,
                    parent,
                    1 | _READ_ATTRIBUTES | _WRITE_ATTRIBUTES | _READ_CONTROL | _DELETE,
                    2,
                    _DIRECTORY,
                    security=descriptor,
                )
                break
            except nt.NtError as exc:
                if exc.category != "name_taken":
                    raise
                name = ""
        if capture is None:
            raise StorageError("unsafe storage")
        path = os.path.join(parent_path, name)
        _check_directory(capture, user)
        if inside(os.path.realpath(path), refused) or os.path.realpath(path) != path:
            raise StorageError("unsafe storage")
        nt.close_handle(base_handle)
        base_handle = None
        result = NtPrivateStorage(path, parent, capture, name)
        parent = capture = None
        return result
    except (nt.NtError, workspace_reader.ReaderError, OSError, ValueError, StorageError) as exc:
        raise StorageError("unsafe storage") from exc
    finally:
        try:
            if capture is not None:
                try:
                    with contextlib.suppress(nt.NtError):
                        nt.delete_handle(capture)
                finally:
                    nt.close_handle(capture)
        finally:
            try:
                if parent is not None:
                    nt.close_handle(parent)
            finally:
                if base_handle is not None:
                    nt.close_handle(base_handle)


def copy_index(storage: NtPrivateStorage) -> None:
    try:
        old = _open("capture.index", storage.fd, _DELETE | _READ_ATTRIBUTES | _WRITE_ATTRIBUTES, 1, 0)
    except nt.NtError as exc:
        if exc.category != "missing":
            raise
    else:
        try:
            attributes = struct.unpack_from("<I", nt.query_information(old, 35, 8))[0]
            if attributes & 0x10 and not attributes & 0x400:
                raise StorageError("changed storage")
            nt.delete_handle(old)
        finally:
            nt.close_handle(old)
    source = _open("baseline.index", storage.fd, 1 | _READ_ATTRIBUTES, 1, _NON_DIRECTORY | _SEQUENTIAL, share=5)
    source_fd = _fd(source, os.O_RDONLY)
    try:
        facts = workspace_reader._nt_facts(source)
        if facts.kind != "file":
            raise StorageError("changed storage")
        basic = nt.query_information(source, 4, 40)
        access_time, write_time = struct.unpack_from("<qq", basic, 8)
        target, target_fd = create_file(storage.fd, "capture.index")
        try:
            while chunk := os.read(source_fd, 65536):
                offset = 0
                while offset < len(chunk):
                    count = os.write(target_fd, chunk[offset:])
                    if count <= 0:
                        raise StorageError("write failed")
                    offset += count
            nt.set_information(target, 4, struct.pack("<qqqqII", 0, access_time, write_time, 0, 0, 0))
        finally:
            os.close(target_fd)
    finally:
        os.close(source_fd)
