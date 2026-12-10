# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for pure NT file helpers."""

import ctypes
import struct
from types import SimpleNamespace

import pytest

from airedale import nt_files as nt
from airedale import nt_storage
from airedale import workspace_reader as reader


def test_record_layouts():
    assert nt.FileIdBothDirectoryInformation.FileId.offset == 96
    assert nt.FileIdBothDirectoryInformation.FileName.offset == 104
    assert ctypes.sizeof(nt.FileBasicInformation) == 40
    assert ctypes.sizeof(nt.FileStandardInformation) == 24
    assert ctypes.sizeof(nt.FileInternalInformation) == 8
    assert ctypes.sizeof(nt.FileAttributeTagInformation) == 8
    assert nt.FileFsVolumeInformation.VolumeSerialNumber.offset == 8
    pointer = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(nt.UnicodeString) == (16 if pointer == 8 else 8)
    assert ctypes.sizeof(nt.ObjectAttributes) == (48 if pointer == 8 else 24)
    assert ctypes.sizeof(nt.IoStatusBlock) == 2 * pointer


def record(name, *, next_offset=0, attributes=0, tag=0):
    encoded = name.encode("utf-16-le", "surrogatepass")
    length = next_offset or 104 + len(encoded)
    data = bytearray(length)
    struct.pack_into("<I", data, 0, next_offset)
    struct.pack_into("<q", data, 24, 123)
    struct.pack_into("<q", data, 32, 456)
    struct.pack_into("<q", data, 40, 42)
    struct.pack_into("<III", data, 56, attributes, len(encoded), tag)
    struct.pack_into("<q", data, 96, 99)
    data[104 : 104 + len(encoded)] = encoded
    return bytes(data)


def test_listing_page_parser():
    data = record(".", next_offset=112) + record("..", next_offset=112) + record("entry", attributes=0x400, tag=3)
    assert nt.parse_directory_page(data, len(data)) == [nt.DirectoryRecord("entry", 99, 0x400, 3, 42, 123, 456)]
    for corrupt in (b"", bytes(103), record("a")[:104], record("a", next_offset=112)):
        with pytest.raises(ValueError):
            nt.parse_directory_page(corrupt, len(corrupt))
    odd = bytearray(record("a"))
    struct.pack_into("<I", odd, 60, 1)
    with pytest.raises(ValueError):
        nt.parse_directory_page(bytes(odd), len(odd))
    with pytest.raises(ValueError):
        nt.parse_directory_page(record("a"), 0)


@pytest.mark.parametrize(
    "status,expected",
    [
        (0, "success"),
        (0xC0000034, "missing"),
        (0xC000003A, "missing"),
        (0xC000000F, "missing"),
        (0xC0000056, "missing"),
        (0xC0000123, "missing"),
        (0xC0000022, "denied"),
        (0xC0000061, "denied"),
        (0xC0000043, "in_use"),
        (0xC0000103, "wrong_kind"),
        (0xC00000BA, "wrong_kind"),
        (0x8000002D, "link_or_recall"),
        (0xC000050B, "link_or_recall"),
        (0xC0000279, "link_or_recall"),
        (0xC0000267, "link_or_recall"),
        (0xC0000003, "not_supported"),
        (0xC0000002, "not_supported"),
        (0xC00000BB, "not_supported"),
        (0xC0000010, "not_supported"),
        (0xC000000D, "not_supported"),
        (0x80000005, "size"),
        (0xC0000023, "size"),
        (0xC0000004, "size"),
        (0x80000006, "end"),
        (0xC0000035, "name_taken"),
        (0x103, "pending"),
        (1, "other"),
    ],
)
def test_status_classes(status, expected):
    assert nt.status_class(status) == expected
    assert nt.status_class(ctypes.c_int32(status).value) == expected


@pytest.mark.parametrize(
    "name", ["", ".", "..", "CON", "nul.txt", "COM¹", "CONIN$", "a:b", "a\\b", "x.", "x ", "a" * 256]
)
def test_name_rules_refuse(name):
    assert not nt.valid_name(name)


@pytest.mark.parametrize("name", ["aux_file.c", " lead", "\ud800"])
def test_name_rules_accept(name):
    assert nt.valid_name(name)


@pytest.mark.parametrize("path", ["C:workspace", "\\workspace", "workspace", "\\\\server\\share\\x", "\\\\?\\C:\\x"])
def test_root_path_form_refuses(path):
    assert not nt.valid_root_form(path)


def test_root_path_form_accepts():
    assert nt.valid_root_form("C:\\x\\y")


def test_reader_handle_facts(monkeypatch):
    basic = bytearray(40)
    struct.pack_into("<qq", basic, 16, 1234, 2345)
    standard = bytearray(24)
    struct.pack_into("<q", standard, 8, 7)
    volume = bytearray(12)
    struct.pack_into("<I", volume, 8, 42)
    values = {
        (35, False): struct.pack("<II", 0x80, 0),
        (4, False): bytes(basic),
        (5, False): bytes(standard),
        (6, False): struct.pack("<q", 101),
        (1, True): bytes(volume),
    }
    monkeypatch.setattr(nt, "query_information", lambda handle, cls, size, *, volume=False: values[(cls, volume)])
    facts = reader._nt_facts(1)
    assert facts.kind == "file"
    assert facts.identity == (42, 101)
    assert facts.marker == (42, 101, 7, 1234, 2345)


def test_reader_open_rejects_changed_volume(monkeypatch):
    instance = object.__new__(reader.NtWorkspaceReader)
    instance.identity = (42, 1)
    instance.hook = None
    facts = reader.Meta("directory", (43, 2), 0, 0, (43, 2, 0, 0, 0))
    closed = []
    monkeypatch.setattr(nt, "open_handle", lambda *args, **kwargs: 99)
    monkeypatch.setattr(nt, "close_handle", closed.append)
    monkeypatch.setattr(reader, "_nt_facts", lambda handle: facts)
    with pytest.raises(reader.ReaderError, match="changed_during_capture"):
        instance.open_directory_at(reader.Directory(8, windows=True), "entry", facts)
    assert closed == [99]


def test_reader_open_rejects_unsafe_name_before_call(monkeypatch):
    instance = object.__new__(reader.NtWorkspaceReader)
    instance.identity = (42, 1)
    instance.hook = None
    facts = reader.Meta("directory", (42, 2), 0, 0, (42, 2, 0, 0, 0))

    def fail(*args, **kwargs):
        pytest.fail("invalid name reached the NT open")

    monkeypatch.setattr(nt, "open_handle", fail)
    with pytest.raises(reader.ReaderError, match="changed_during_capture"):
        instance.open_directory_at(reader.Directory(8, windows=True), "a/b", facts)


def test_open_rejects_unsafe_names_before_system_call(monkeypatch):
    def fail():
        pytest.fail("system call reached")

    monkeypatch.setattr(nt, "_library", fail)
    for name in ("CON", "nul.txt", "COM¹", "CONIN$", "a:b", "a\\b", "x.", "x ", "a" * 256):
        with pytest.raises(nt.NtError):
            nt.open_handle(name, parent=1, access=0, share=0, disposition=1, options=0)


def test_pending_status_keeps_call_buffers():
    marker = object()
    before = len(nt._pending_calls)
    with pytest.raises(nt.NtError, match="pending"):
        nt._check(0x103, marker)
    assert len(nt._pending_calls) == before + 1
    assert nt._pending_calls[-1] == (marker,)


def test_open_uses_relative_unicode_name(monkeypatch):
    def create(output, access, attributes, io, allocation, file_attributes, share, disposition, options, ea, ea_size):
        attrs = ctypes.cast(attributes, ctypes.POINTER(nt.ObjectAttributes)).contents
        assert attrs.RootDirectory == 123
        name = attrs.ObjectName.contents
        assert ctypes.string_at(name.Buffer, name.Length).decode("utf-16-le") == "entry"
        assert attrs.Attributes == 0x40
        ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p)).contents.value = 456
        return 0

    monkeypatch.setattr(nt, "_library", lambda: SimpleNamespace(NtCreateFile=create))
    assert nt.open_handle("entry", parent=123, access=1, share=7, disposition=1, options=0) == 456


def test_listing_rejects_empty_success_page(monkeypatch):
    monkeypatch.setattr(nt, "_library", lambda: SimpleNamespace(NtQueryDirectoryFile=lambda *args: 0))
    with pytest.raises(nt.NtError, match="size"):
        nt.list_directory(123)


def test_variable_query_retries_with_bounded_size():
    calls = []

    def query(buffer, size, length):
        calls.append(size)
        ctypes.cast(length, ctypes.POINTER(ctypes.c_uint32)).contents.value = 4
        if buffer is None:
            return ctypes.c_int32(0xC0000023).value
        ctypes.memmove(buffer, b"data", 4)
        return 0

    buffer, length = nt._variable_query(query)
    assert buffer.raw[:length] == b"data"
    assert calls == [0, 4]


def test_variable_query_rejects_oversized_result():
    def query(buffer, size, length):
        ctypes.cast(length, ctypes.POINTER(ctypes.c_uint32)).contents.value = 65537
        return ctypes.c_int32(0xC0000023).value

    with pytest.raises(nt.NtError):
        nt._variable_query(query)


def test_private_delete_does_not_enter_reparse_point(monkeypatch):
    calls = []
    monkeypatch.setattr(nt_storage, "_open", lambda *args, **kwargs: 88)
    monkeypatch.setattr(nt, "query_information", lambda *args, **kwargs: struct.pack("<II", 0x410, 0xA0000003))
    monkeypatch.setattr(nt, "list_directory", lambda handle: pytest.fail("reparse point was entered"))
    monkeypatch.setattr(nt, "delete_handle", lambda handle: calls.append(("delete", handle)))
    monkeypatch.setattr(nt, "close_handle", lambda handle: calls.append(("close", handle)))
    nt_storage._delete_entry(12, "link", 0x10)
    assert calls == [("delete", 88), ("close", 88)]


def test_private_delete_closes_handle_on_failure(monkeypatch):
    calls = []
    monkeypatch.setattr(nt_storage, "_open", lambda *args, **kwargs: 88)
    monkeypatch.setattr(nt, "query_information", lambda *args, **kwargs: struct.pack("<II", 0x80, 0))

    def fail(handle):
        raise nt.NtError(0xC0000022)

    monkeypatch.setattr(nt, "delete_handle", fail)
    monkeypatch.setattr(nt, "close_handle", calls.append)
    with pytest.raises(nt.NtError):
        nt_storage._delete_entry(12, "file", 0x80)
    assert calls == [88]


def test_private_close_releases_parent_when_removal_fails(monkeypatch):
    storage = nt_storage.NtPrivateStorage("path", 10, 11, "name")
    closed = []

    def fail(handle):
        raise nt.NtError(0xC0000022)

    monkeypatch.setattr(nt_storage, "_delete_children", fail)
    monkeypatch.setattr(nt, "close_handle", closed.append)
    with pytest.raises(nt.NtError):
        storage.close()
    assert closed == [11, 10]


def test_security_descriptor_policy():
    user = b"\x01\x01\x00\x00\x00\x00\x00\x05" + struct.pack("<I", 1000)
    descriptor = nt.build_private_security_descriptor(user)
    assert nt.private_security_descriptor_allowed(descriptor, user)
    assert not nt.private_security_descriptor_allowed(descriptor, user[:-1])
    assert not nt.private_security_descriptor_allowed(descriptor[:-1], user)
    wrong_owner = nt.build_private_security_descriptor(user[:-4] + struct.pack("<I", 1001))
    assert not nt.private_security_descriptor_allowed(wrong_owner, user)
    unprotected = bytearray(descriptor)
    struct.pack_into("<H", unprotected, 2, 0x8004)
    assert not nt.private_security_descriptor_allowed(bytes(unprotected), user)
    null_dacl = bytearray(descriptor)
    struct.pack_into("<I", null_dacl, 16, 0)
    assert not nt.private_security_descriptor_allowed(bytes(null_dacl), user)
    object_ace = bytearray(descriptor)
    dacl = struct.unpack_from("<I", object_ace, 16)[0]
    object_ace[dacl + 8] = 5
    assert not nt.private_security_descriptor_allowed(bytes(object_ace), user)
    everyone = bytearray(descriptor)
    sid = dacl + 8 + 8
    everyone[sid + 7] = 1
    struct.pack_into("<I", everyone, sid + 8, 0)
    assert not nt.private_security_descriptor_allowed(bytes(everyone), user)
