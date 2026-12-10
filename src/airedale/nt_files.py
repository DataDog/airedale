# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""NT file records and handle-relative operations."""

from __future__ import annotations

import contextlib
import ctypes
import ntpath
import struct
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


class UnicodeString(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_uint16), ("MaximumLength", ctypes.c_uint16), ("Buffer", ctypes.c_void_p)]


class ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_uint32),
        ("RootDirectory", ctypes.c_void_p),
        ("ObjectName", ctypes.POINTER(UnicodeString)),
        ("Attributes", ctypes.c_uint32),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IoStatusUnion(ctypes.Union):
    _fields_ = [("Status", ctypes.c_int32), ("Pointer", ctypes.c_void_p)]


class IoStatusBlock(ctypes.Structure):
    _fields_ = [("value", _IoStatusUnion), ("Information", ctypes.c_size_t)]


class FileBasicInformation(ctypes.Structure):
    _fields_ = [
        ("CreationTime", ctypes.c_int64),
        ("LastAccessTime", ctypes.c_int64),
        ("LastWriteTime", ctypes.c_int64),
        ("ChangeTime", ctypes.c_int64),
        ("FileAttributes", ctypes.c_uint32),
    ]


class FileStandardInformation(ctypes.Structure):
    _fields_ = [
        ("AllocationSize", ctypes.c_int64),
        ("EndOfFile", ctypes.c_int64),
        ("NumberOfLinks", ctypes.c_uint32),
        ("DeletePending", ctypes.c_ubyte),
        ("Directory", ctypes.c_ubyte),
    ]


class FileInternalInformation(ctypes.Structure):
    _fields_ = [("IndexNumber", ctypes.c_int64)]


class FileAttributeTagInformation(ctypes.Structure):
    _fields_ = [("FileAttributes", ctypes.c_uint32), ("ReparseTag", ctypes.c_uint32)]


class FileIdBothDirectoryInformation(ctypes.Structure):
    _fields_ = [
        ("NextEntryOffset", ctypes.c_uint32),
        ("FileIndex", ctypes.c_uint32),
        ("CreationTime", ctypes.c_int64),
        ("LastAccessTime", ctypes.c_int64),
        ("LastWriteTime", ctypes.c_int64),
        ("ChangeTime", ctypes.c_int64),
        ("EndOfFile", ctypes.c_int64),
        ("AllocationSize", ctypes.c_int64),
        ("FileAttributes", ctypes.c_uint32),
        ("FileNameLength", ctypes.c_uint32),
        ("EaSize", ctypes.c_uint32),
        ("ShortNameLength", ctypes.c_ubyte),
        ("ShortName", ctypes.c_uint16 * 12),
        ("FileId", ctypes.c_int64),
        ("FileName", ctypes.c_uint16 * 1),
    ]


class FileFsVolumeInformation(ctypes.Structure):
    _fields_ = [("VolumeCreationTime", ctypes.c_int64), ("VolumeSerialNumber", ctypes.c_uint32)]


_STATUS_CLASSES = {
    0xC0000034: "missing",
    0xC000003A: "missing",
    0xC000000F: "missing",
    0xC0000056: "missing",
    0xC0000123: "missing",
    0xC0000022: "denied",
    0xC0000061: "denied",
    0xC0000043: "in_use",
    0xC0000103: "wrong_kind",
    0xC00000BA: "wrong_kind",
    0x8000002D: "link_or_recall",
    0xC000050B: "link_or_recall",
    0xC0000279: "link_or_recall",
    0xC0000267: "link_or_recall",
    0xC0000003: "not_supported",
    0xC0000002: "not_supported",
    0xC00000BB: "not_supported",
    0xC0000010: "not_supported",
    0xC000000D: "not_supported",
    0x80000005: "size",
    0xC0000023: "size",
    0xC0000004: "size",
    0x80000006: "end",
    0xC0000035: "name_taken",
    0x00000103: "pending",
}


def status_class(status: int) -> str:
    status &= 0xFFFFFFFF
    return "success" if status == 0 else _STATUS_CLASSES.get(status, "other")


_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{suffix}" for prefix in ("COM", "LPT") for suffix in "0123456789¹²³"
}


def valid_name(name: str) -> bool:
    if not name or name in (".", "..") or name[-1] in ". ":
        return False
    if any(ord(char) < 32 or char in '/\\:*?"<>|' for char in name):
        return False
    if name.split(".", 1)[0].rstrip(" ").upper() in _RESERVED:
        return False
    return len(name.encode("utf-16-le", "surrogatepass")) <= 510


def valid_root_form(path: str) -> bool:
    drive, tail = ntpath.splitdrive(path)
    return (
        len(drive) == 2
        and drive[0].isascii()
        and drive[0].isalpha()
        and drive[1] == ":"
        and tail.startswith(("/", "\\"))
    )


def _sid(authority: int, *subauthorities: int) -> bytes:
    return (
        bytes((1, len(subauthorities)))
        + authority.to_bytes(6, "big")
        + b"".join(struct.pack("<I", value) for value in subauthorities)
    )


_SYSTEM = _sid(5, 18)
_ADMINISTRATORS = _sid(5, 32, 544)
_OWNER_RIGHTS = _sid(3, 4)
_CREATOR_OWNER = _sid(3, 0)


def _read_sid(data: bytes, offset: int, end: int) -> bytes:
    if offset < 0 or offset + 8 > end or end > len(data) or data[offset] != 1:
        raise ValueError("invalid SID")
    length = 8 + 4 * data[offset + 1]
    if data[offset + 1] > 15 or offset + length > end:
        raise ValueError("invalid SID")
    return data[offset : offset + length]


def build_private_security_descriptor(user: bytes) -> bytes:
    if _read_sid(user, 0, len(user)) != user:
        raise ValueError("invalid SID")
    aces = b"".join(
        struct.pack("<BBHI", 0, 3, 8 + len(sid), 0x1F01FF) + sid for sid in (user, _SYSTEM, _ADMINISTRATORS)
    )
    acl = struct.pack("<BBHHH", 2, 0, 8 + len(aces), 3, 0) + aces
    return struct.pack("<BBHIIII", 1, 0, 0x9004, 20, 0, 0, 20 + len(user)) + user + acl


def private_security_descriptor_allowed(data: bytes, user: bytes) -> bool:
    try:
        if _read_sid(user, 0, len(user)) != user or len(data) < 20:
            return False
        revision, _, control, owner, _, _, dacl = struct.unpack_from("<BBHIIII", data)
        if revision != 1 or control & 0x8004 != 0x8004 or owner < 20 or dacl < 20:
            return False
        if _read_sid(data, owner, len(data)) != user or dacl + 8 > len(data):
            return False
        acl_revision, _, acl_size, count, _ = struct.unpack_from("<BBHHH", data, dacl)
        end = dacl + acl_size
        if acl_revision not in (2, 4) or acl_size < 8 or end > len(data):
            return False
        allowed = {user, _SYSTEM, _ADMINISTRATORS, _OWNER_RIGHTS, _CREATOR_OWNER}
        offset = dacl + 8
        for _ in range(count):
            if offset + 8 > end:
                return False
            kind, _, size, _ = struct.unpack_from("<BBHI", data, offset)
            if kind not in (0, 1) or size < 16 or offset + size > end:
                return False
            sid = _read_sid(data, offset + 8, offset + size)
            if offset + 8 + len(sid) != offset + size or (kind == 0 and sid not in allowed):
                return False
            offset += size
        return offset == end
    except (ValueError, struct.error, OverflowError):
        return False


@dataclass(frozen=True)
class DirectoryRecord:
    name: str
    file_id: int
    attributes: int
    reparse_tag: int
    size: int
    last_write_time: int
    change_time: int


def parse_directory_page(data: bytes, information: int) -> list[DirectoryRecord]:
    if information <= 0 or information > len(data):
        raise ValueError("invalid directory page")
    records = []
    offset = 0
    while True:
        if offset + 104 > information:
            raise ValueError("invalid directory page")
        next_offset = struct.unpack_from("<I", data, offset)[0]
        name_length = struct.unpack_from("<I", data, offset + 60)[0]
        end = offset + 104 + name_length
        record_end = offset + next_offset if next_offset else information
        if name_length % 2 or end > information or end > record_end:
            raise ValueError("invalid directory page")
        if next_offset and (next_offset % 8 or record_end >= information or next_offset < 104 + name_length):
            raise ValueError("invalid directory page")
        name = data[offset + 104 : end].decode("utf-16-le", "surrogatepass")
        if name not in (".", ".."):
            attributes, tag = struct.unpack_from("<I4xI", data, offset + 56)
            records.append(
                DirectoryRecord(
                    name=name,
                    file_id=struct.unpack_from("<q", data, offset + 96)[0],
                    attributes=attributes,
                    reparse_tag=tag if attributes & 0x400 else 0,
                    size=struct.unpack_from("<q", data, offset + 40)[0],
                    last_write_time=struct.unpack_from("<q", data, offset + 24)[0],
                    change_time=struct.unpack_from("<q", data, offset + 32)[0],
                )
            )
        if not next_offset:
            return records
        offset = record_end


class NtError(Exception):
    def __init__(self, status: int):
        self.status = status & 0xFFFFFFFF
        self.category = status_class(status)
        super().__init__(self.category)


_pending_calls: list[tuple[object, ...]] = []


def _check(status: int, *keepalive: object) -> None:
    if status & 0xFFFFFFFF == 0x103:
        _pending_calls.append(keepalive)
    if status != 0:
        raise NtError(status)


_ntdll: ctypes.CDLL | None = None
if sys.platform == "win32":
    with contextlib.suppress(OSError):
        _ntdll = ctypes.WinDLL("ntdll")

if _ntdll is not None:
    _p = ctypes.c_void_p
    _u = ctypes.c_uint32
    _c = ctypes.c_int
    _b = ctypes.c_ubyte
    _ntdll.NtCreateFile.argtypes = [_p, _u, _p, _p, _p, _u, _u, _u, _u, _p, _u]
    _ntdll.NtQueryDirectoryFile.argtypes = [_p, _p, _p, _p, _p, _p, _u, _c, _b, _p, _b]
    _ntdll.NtQueryInformationFile.argtypes = [_p, _p, _p, _u, _c]
    _ntdll.NtSetInformationFile.argtypes = [_p, _p, _p, _u, _c]
    _ntdll.NtQueryVolumeInformationFile.argtypes = [_p, _p, _p, _u, _c]
    _ntdll.NtQuerySecurityObject.argtypes = [_p, _u, _p, _u, _p]
    _ntdll.NtOpenProcessTokenEx.argtypes = [_p, _u, _u, _p]
    _ntdll.NtQueryInformationToken.argtypes = [_p, _c, _p, _u, _p]
    _ntdll.NtClose.argtypes = [_p]
    for _name in (
        "NtCreateFile",
        "NtQueryDirectoryFile",
        "NtQueryInformationFile",
        "NtSetInformationFile",
        "NtQueryVolumeInformationFile",
        "NtQuerySecurityObject",
        "NtOpenProcessTokenEx",
        "NtQueryInformationToken",
        "NtClose",
    ):
        getattr(_ntdll, _name).restype = ctypes.c_int32


def available() -> bool:
    return _ntdll is not None


def _library() -> ctypes.CDLL:
    if _ntdll is None:
        raise NtError(0xC00000BB)
    return _ntdll


def close_handle(handle: int) -> None:
    _check(_library().NtClose(ctypes.c_void_p(handle)))


def open_handle(
    name: str,
    *,
    parent: int | None,
    access: int,
    share: int,
    disposition: int,
    options: int,
    security: bytes | None = None,
) -> int:
    if parent is not None and not valid_name(name):
        raise NtError(0xC000000D)
    encoded = name.encode("utf-16-le", "surrogatepass")
    if not encoded or len(encoded) > 65534:
        raise NtError(0xC000000D)
    name_buffer = ctypes.create_string_buffer(encoded)
    unicode_name = UnicodeString(len(encoded), len(encoded), ctypes.addressof(name_buffer))
    descriptor = ctypes.create_string_buffer(security) if security is not None else None
    attributes = ObjectAttributes(
        ctypes.sizeof(ObjectAttributes),
        parent,
        ctypes.pointer(unicode_name),
        0x40,
        ctypes.addressof(descriptor) if descriptor is not None else None,
        None,
    )
    output = ctypes.c_void_p()
    io = IoStatusBlock()
    status = _library().NtCreateFile(
        ctypes.byref(output),
        access,
        ctypes.byref(attributes),
        ctypes.byref(io),
        None,
        0,
        share,
        disposition,
        options,
        None,
        0,
    )
    try:
        _check(status, output, io, attributes, unicode_name, name_buffer, descriptor)
    except NtError:
        if status & 0xFFFFFFFF == 0x103 and output.value is not None:
            with contextlib.suppress(NtError):
                close_handle(output.value)
        raise
    if output.value is None:
        raise NtError(0xC000000D)
    return output.value


def query_information(handle: int, information_class: int, size: int, *, volume: bool = False) -> bytes:
    if size <= 0 or size > 65536:
        raise ValueError("invalid buffer size")
    buffer = ctypes.create_string_buffer(size)
    io = IoStatusBlock()
    library = _library()
    query = library.NtQueryVolumeInformationFile if volume else library.NtQueryInformationFile
    status = query(ctypes.c_void_p(handle), ctypes.byref(io), buffer, size, information_class)
    _check(status, buffer, io)
    if io.Information > size:
        raise NtError(0xC0000004)
    return buffer.raw[: io.Information]


def set_information(handle: int, information_class: int, data: bytes) -> None:
    buffer = ctypes.create_string_buffer(data)
    io = IoStatusBlock()
    status = _library().NtSetInformationFile(
        ctypes.c_void_p(handle), ctypes.byref(io), buffer, len(data), information_class
    )
    _check(status, buffer, io)


def delete_handle(handle: int) -> None:
    set_information(handle, 64, struct.pack("<I", 0x13))


def _variable_query(query: Callable[..., int]) -> tuple[ctypes.Array[ctypes.c_char], int]:
    length = ctypes.c_uint32()
    status = query(None, 0, ctypes.byref(length))
    if status & 0xFFFFFFFF not in (0xC0000023, 0x80000005):
        _check(status, length)
    if length.value == 0 or length.value > 65536:
        raise NtError(0xC0000004)
    buffer = ctypes.create_string_buffer(length.value)
    status = query(buffer, len(buffer), ctypes.byref(length))
    _check(status, buffer, length)
    if length.value == 0 or length.value > len(buffer):
        raise NtError(0xC0000004)
    return buffer, length.value


def query_security(handle: int) -> bytes:
    query = _library().NtQuerySecurityObject
    buffer, length = _variable_query(lambda data, size, out: query(ctypes.c_void_p(handle), 5, data, size, out))
    return buffer.raw[:length]


def current_user_sid() -> bytes:
    library = _library()
    token = ctypes.c_void_p()
    _check(library.NtOpenProcessTokenEx(ctypes.c_void_p(-1), 8, 0, ctypes.byref(token)), token)
    if token.value is None:
        raise NtError(0xC000000D)
    try:
        query = library.NtQueryInformationToken
        buffer, length = _variable_query(lambda data, size, out: query(token, 1, data, size, out))
        if length < ctypes.sizeof(ctypes.c_void_p):
            raise NtError(0xC0000004)
        pointer = ctypes.c_void_p.from_buffer(buffer).value
        start = ctypes.addressof(buffer)
        if pointer is None or pointer < start or pointer >= start + length:
            raise NtError(0xC0000004)
        try:
            return _read_sid(buffer.raw, pointer - start, length)
        except ValueError as exc:
            raise NtError(0xC0000004) from exc
    finally:
        close_handle(token.value)


def list_directory(handle: int) -> list[DirectoryRecord]:
    buffer = ctypes.create_string_buffer(65536)
    records: list[DirectoryRecord] = []
    first = True
    while True:
        io = IoStatusBlock()
        status = _library().NtQueryDirectoryFile(
            ctypes.c_void_p(handle), None, None, None, ctypes.byref(io), buffer, len(buffer), 37, 0, None, int(first)
        )
        code = status & 0xFFFFFFFF
        if code == 0x80000006 or (first and code == 0xC000000F):
            return records
        _check(status, buffer, io)
        try:
            records.extend(parse_directory_page(buffer.raw, io.Information))
        except ValueError as exc:
            raise NtError(0xC0000004) from exc
        first = False
