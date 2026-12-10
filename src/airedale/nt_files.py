# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Pure NT file record and name helpers."""

from __future__ import annotations

import ctypes
import ntpath
import struct
from dataclasses import dataclass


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
