# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from airedale.agent_env import WINDOWS_REQUIRED_NAMES

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows NT API required")

U32 = ctypes.c_uint32
PTR = ctypes.c_void_p
STATUS_SHARING_VIOLATION = 0xC0000043
STATUS_OBJECT_NAME_COLLISION = 0xC0000035
READ_ATTRIBUTES = 0x80
WRITE_ATTRIBUTES = 0x100
SYNCHRONIZE = 0x100000
DELETE = 0x10000
READ_CONTROL = 0x20000
DIRECTORY = 0x1
NON_DIRECTORY = 0x40
SYNCHRONOUS = 0x20
REPARSE = 0x200000
SHARE_ALL = 7


class UnicodeString(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_uint16), ("MaximumLength", ctypes.c_uint16), ("Buffer", PTR)]


class ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("Length", U32),
        ("RootDirectory", PTR),
        ("ObjectName", ctypes.POINTER(UnicodeString)),
        ("Attributes", U32),
        ("SecurityDescriptor", PTR),
        ("SecurityQualityOfService", PTR),
    ]


class StatusUnion(ctypes.Union):
    _fields_ = [("Status", ctypes.c_int32), ("Pointer", PTR)]


class IoStatus(ctypes.Structure):
    _fields_ = [("value", StatusUnion), ("Information", ctypes.c_size_t)]


class Native:
    def __init__(self) -> None:
        dll = getattr(ctypes, "WinDLL", None)
        assert dll is not None
        self.nt: Any = dll("ntdll")
        self.kernel: Any = dll("kernel32", use_last_error=True)
        self.shell: Any = dll("shell32", use_last_error=True)
        self.nt.NtCreateFile.argtypes = [
            ctypes.POINTER(PTR),
            U32,
            ctypes.POINTER(ObjectAttributes),
            ctypes.POINTER(IoStatus),
            PTR,
            U32,
            U32,
            U32,
            U32,
            PTR,
            U32,
        ]
        self.nt.NtCreateFile.restype = ctypes.c_int32
        for name in ("NtQueryInformationFile", "NtSetInformationFile", "NtQueryVolumeInformationFile"):
            function = getattr(self.nt, name)
            function.argtypes = [PTR, ctypes.POINTER(IoStatus), PTR, U32, ctypes.c_int]
            function.restype = ctypes.c_int32
        self.nt.NtQueryDirectoryFile.argtypes = [
            PTR,
            PTR,
            PTR,
            PTR,
            ctypes.POINTER(IoStatus),
            PTR,
            U32,
            ctypes.c_int,
            ctypes.c_ubyte,
            PTR,
            ctypes.c_ubyte,
        ]
        self.nt.NtQueryDirectoryFile.restype = ctypes.c_int32
        self.nt.NtQuerySecurityObject.argtypes = [PTR, U32, PTR, U32, ctypes.POINTER(U32)]
        self.nt.NtQuerySecurityObject.restype = ctypes.c_int32
        self.nt.NtOpenProcessTokenEx.argtypes = [PTR, U32, U32, ctypes.POINTER(PTR)]
        self.nt.NtOpenProcessTokenEx.restype = ctypes.c_int32
        self.nt.NtQueryInformationToken.argtypes = [PTR, ctypes.c_int, PTR, U32, ctypes.POINTER(U32)]
        self.nt.NtQueryInformationToken.restype = ctypes.c_int32
        self.nt.NtClose.argtypes = [PTR]
        self.nt.NtClose.restype = ctypes.c_int32
        self.kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, U32, U32, PTR, U32, U32, PTR]
        self.kernel.CreateFileW.restype = PTR
        self.kernel.CloseHandle.argtypes = [PTR]
        self.kernel.CloseHandle.restype = ctypes.c_int
        self.kernel.CreateFileMappingW.argtypes = [PTR, PTR, U32, U32, U32, ctypes.c_wchar_p]
        self.kernel.CreateFileMappingW.restype = PTR
        self.kernel.MapViewOfFile.argtypes = [PTR, U32, U32, U32, ctypes.c_size_t]
        self.kernel.MapViewOfFile.restype = PTR
        self.kernel.UnmapViewOfFile.argtypes = [PTR]
        self.kernel.UnmapViewOfFile.restype = ctypes.c_int
        self.kernel.GetShortPathNameW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, U32]
        self.kernel.GetShortPathNameW.restype = U32
        self.kernel.GetVolumeNameForVolumeMountPointW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, U32]
        self.kernel.GetVolumeNameForVolumeMountPointW.restype = ctypes.c_int
        self.shell.IsUserAnAdmin.argtypes = []
        self.shell.IsUserAnAdmin.restype = ctypes.c_int

    def open(
        self,
        name: str,
        *,
        parent: int | None = None,
        access: int = READ_ATTRIBUTES | SYNCHRONIZE,
        share: int = SHARE_ALL,
        disposition: int = 1,
        options: int = REPARSE | SYNCHRONOUS,
        security: bytes | None = None,
    ) -> tuple[int, int | None]:
        raw = name.encode("utf-16-le", "surrogatepass")
        buf = ctypes.create_string_buffer(raw)
        string = UnicodeString(len(raw), len(raw), ctypes.cast(buf, PTR))
        sd = ctypes.create_string_buffer(security) if security is not None else None
        attributes = ObjectAttributes(
            ctypes.sizeof(ObjectAttributes),
            parent,
            ctypes.pointer(string),
            0x40,
            ctypes.cast(sd, PTR) if sd is not None else None,
            None,
        )
        result = PTR()
        ios = IoStatus()
        status = self.nt.NtCreateFile(
            ctypes.byref(result),
            access,
            ctypes.byref(attributes),
            ctypes.byref(ios),
            None,
            0,
            share,
            disposition,
            options,
            None,
            0,
        )
        return status & 0xFFFFFFFF, result.value

    @contextmanager
    def opened(self, name: str, **kwargs: Any) -> Iterator[int]:
        status, handle = self.open(name, **kwargs)
        assert status == 0 and handle is not None, f"open {name!r}: NTSTATUS 0x{status:08x}"
        try:
            yield handle
        finally:
            assert self.nt.NtClose(handle) == 0

    def query(self, handle: int, cls: int, *, volume: bool = False) -> bytes:
        buf = ctypes.create_string_buffer(1024)
        ios = IoStatus()
        function = self.nt.NtQueryVolumeInformationFile if volume else self.nt.NtQueryInformationFile
        status = function(handle, ctypes.byref(ios), buf, len(buf), cls) & 0xFFFFFFFF
        assert status == 0, f"query class {cls}: NTSTATUS 0x{status:08x}"
        return bytes(buf.raw[: ios.Information])

    def token_sid(self) -> bytes:
        token = PTR()
        assert self.nt.NtOpenProcessTokenEx(PTR(-1), 8, 0, ctypes.byref(token)) == 0
        try:
            size = U32()
            self.nt.NtQueryInformationToken(token, 1, None, 0, ctypes.byref(size))
            assert 0 < size.value <= 65536
            buf = ctypes.create_string_buffer(size.value)
            assert self.nt.NtQueryInformationToken(token, 1, buf, len(buf), ctypes.byref(size)) == 0
            pointer = PTR.from_buffer(buf).value
            start = ctypes.addressof(buf)
            assert pointer is not None and start <= pointer and pointer + 8 <= start + len(buf)
            count = ctypes.c_ubyte.from_address(pointer + 1).value
            length = 8 + 4 * count
            assert pointer + length <= start + len(buf)
            return ctypes.string_at(pointer, length)
        finally:
            assert self.nt.NtClose(token) == 0

    def security(self, handle: int) -> bytes:
        size = U32()
        self.nt.NtQuerySecurityObject(handle, 5, None, 0, ctypes.byref(size))
        assert 0 < size.value <= 65536
        buf = ctypes.create_string_buffer(size.value)
        status = self.nt.NtQuerySecurityObject(handle, 5, buf, len(buf), ctypes.byref(size)) & 0xFFFFFFFF
        assert status == 0, f"security query: NTSTATUS 0x{status:08x}"
        return buf.raw[: size.value]


@pytest.fixture
def api() -> Native:
    return Native()


def nt_path(path: Path) -> str:
    return "\\??\\" + str(path.absolute())


def sid(authority: int, *parts: int) -> bytes:
    return bytes([1, len(parts)]) + authority.to_bytes(6, "big") + b"".join(struct.pack("<I", p) for p in parts)


def descriptor(owner: bytes) -> bytes:
    entries = [owner, sid(5, 18), sid(5, 32, 544)]
    aces = b"".join(struct.pack("<BBHI", 0, 3, 8 + len(entry), 0x1F01FF) + entry for entry in entries)
    acl = struct.pack("<BBHHH", 2, 0, 8 + len(aces), len(entries), 0) + aces
    return struct.pack("<BBHIIII", 1, 0, 0x9004, 20, 0, 0, 20 + len(owner)) + owner + acl


def sid_at(data: bytes, offset: int) -> bytes:
    assert offset >= 0 and offset + 8 <= len(data)
    end = offset + 8 + 4 * data[offset + 1]
    assert end <= len(data)
    return data[offset:end]


def make_junction(path: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(target)], check=True, capture_output=True)


def test_probe_platform(api: Native, tmp_path: Path) -> None:
    get_version = getattr(sys, "getwindowsversion", None)
    assert get_version is not None
    version = get_version().platform_version
    assert version[2] >= 17763, version
    assert api.shell.IsUserAnAdmin()
    with api.opened(nt_path(tmp_path), options=REPARSE | SYNCHRONOUS | DIRECTORY) as handle:
        device = api.query(handle, 4, volume=True)
        device_type, characteristics = struct.unpack_from("<II", device)
        assert device_type == 7 and not characteristics & 0x10, (device_type, characteristics)
        fs = api.query(handle, 5, volume=True)
        name_len = struct.unpack_from("<I", fs, 8)[0]
        assert fs[12 : 12 + name_len].decode("utf-16-le") == "NTFS"


def test_probe_handle_facts(api: Native, tmp_path: Path) -> None:
    file = tmp_path / "file"
    file.write_bytes(b"data")
    directory = tmp_path / "dir"
    directory.mkdir()
    junction = tmp_path / "junction"
    make_junction(junction, directory)
    link = tmp_path / "link"
    os.symlink(file, link)
    for path in (file, directory, junction, link):
        with api.opened(nt_path(path)) as handle:
            for cls in (35, 4, 5, 6):
                api.query(handle, cls)
            api.query(handle, 1, volume=True)
    with api.opened(nt_path(directory), options=REPARSE | SYNCHRONOUS | DIRECTORY) as handle:
        assert struct.unpack_from("<I", api.query(handle, 71))[0] == 0


def test_probe_listing_ids_and_tags(api: Native, tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "file").write_bytes(b"x")
    make_junction(tmp_path / "junction", target)
    os.symlink(tmp_path / "file", tmp_path / "link")
    found: dict[str, tuple[int, int]] = {}
    with api.opened(
        nt_path(tmp_path), access=1 | READ_ATTRIBUTES | SYNCHRONIZE, options=REPARSE | SYNCHRONOUS | DIRECTORY
    ) as handle:
        first = True
        while True:
            buf = ctypes.create_string_buffer(65536)
            ios = IoStatus()
            status = (
                api.nt.NtQueryDirectoryFile(
                    handle, None, None, None, ctypes.byref(ios), buf, len(buf), 37, 0, None, int(first)
                )
                & 0xFFFFFFFF
            )
            first = False
            if status == 0x80000006:
                break
            assert status == 0 and ios.Information, f"listing: NTSTATUS 0x{status:08x}"
            data = buf.raw[: ios.Information]
            offset = 0
            while True:
                assert offset + 104 <= len(data)
                next_offset = struct.unpack_from("<I", data, offset)[0]
                name_len = struct.unpack_from("<I", data, offset + 60)[0]
                tag = struct.unpack_from("<I", data, offset + 64)[0]
                file_id = struct.unpack_from("<Q", data, offset + 96)[0]
                assert name_len % 2 == 0 and offset + 104 + name_len <= len(data)
                name = data[offset + 104 : offset + 104 + name_len].decode("utf-16-le")
                found[name] = (file_id, tag)
                if not next_offset:
                    break
                assert next_offset >= 104 and offset + next_offset < len(data)
                offset += next_offset
        for name in ("file", "target", "junction", "link"):
            with api.opened(name, parent=handle) as child:
                assert found[name][0] == struct.unpack_from("<Q", api.query(child, 6))[0], name
        assert found["junction"][1] == 0xA0000003
        assert found["link"][1] == 0xA000000C


def test_probe_relative_open_access(api: Native, tmp_path: Path) -> None:
    (tmp_path / "file").write_bytes(b"x")
    with api.opened(nt_path(tmp_path), options=REPARSE | SYNCHRONOUS | DIRECTORY) as parent:
        with api.opened("file", parent=parent):
            pass
        with api.opened("created", parent=parent, disposition=2, options=REPARSE | SYNCHRONOUS | DIRECTORY):
            pass


def test_probe_deny_write_sharing(api: Native, tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"content")
    invalid = PTR(-1).value
    writer = api.kernel.CreateFileW(str(path), 0x40000000 | 0x80000000, 7, None, 3, 0, None)
    assert writer and writer != invalid
    try:
        status, handle = api.open(
            nt_path(path),
            access=1 | READ_ATTRIBUTES | SYNCHRONIZE,
            share=5,
            options=REPARSE | SYNCHRONOUS | NON_DIRECTORY,
        )
        if handle:
            api.nt.NtClose(handle)
        assert status == STATUS_SHARING_VIOLATION, f"writer: NTSTATUS 0x{status:08x}"
        mapping = api.kernel.CreateFileMappingW(writer, None, 4, 0, 0, None)
        assert mapping
        try:
            view = api.kernel.MapViewOfFile(mapping, 2, 0, 0, 0)
            assert view
        finally:
            assert api.kernel.CloseHandle(mapping)
    finally:
        assert api.kernel.CloseHandle(writer)
    try:
        status, handle = api.open(
            nt_path(path),
            access=1 | READ_ATTRIBUTES | SYNCHRONIZE,
            share=5,
            options=REPARSE | SYNCHRONOUS | NON_DIRECTORY,
        )
        if handle:
            api.nt.NtClose(handle)
        assert status == STATUS_SHARING_VIOLATION, f"mapping: NTSTATUS 0x{status:08x}"
    finally:
        assert api.kernel.UnmapViewOfFile(view)
    with api.opened(
        nt_path(path), access=1 | READ_ATTRIBUTES | SYNCHRONIZE, share=5, options=REPARSE | SYNCHRONOUS | NON_DIRECTORY
    ):
        with pytest.raises(PermissionError) as error:
            other = api.kernel.CreateFileW(str(path), 0x40000000, 7, None, 3, 0, None)
            if other == invalid:
                last_error = getattr(ctypes, "get_last_error", None)
                win_error = getattr(ctypes, "WinError", None)
                assert last_error is not None and win_error is not None
                raise win_error(last_error())
            if other:
                assert api.kernel.CloseHandle(other)
        assert getattr(error.value, "winerror", None) == 32


def test_probe_short_name_unique(api: Native, tmp_path: Path) -> None:
    path = tmp_path / "sensitive_data"
    path.write_bytes(b"x")
    buf = ctypes.create_unicode_buffer(32768)
    length = api.kernel.GetShortPathNameW(str(path), buf, len(buf))
    assert 0 < length < len(buf)
    short = Path(buf.value).name
    if short.casefold() != path.name.casefold():
        with api.opened(nt_path(tmp_path), options=REPARSE | SYNCHRONOUS | DIRECTORY) as parent:
            status, handle = api.open(
                short, parent=parent, disposition=2, options=REPARSE | SYNCHRONOUS | NON_DIRECTORY
            )
            if handle:
                api.nt.NtClose(handle)
            assert status == STATUS_OBJECT_NAME_COLLISION, f"short name: NTSTATUS 0x{status:08x}"


def test_probe_security_descriptor(api: Native, tmp_path: Path) -> None:
    owner = api.token_sid()
    with (
        api.opened(nt_path(tmp_path), options=REPARSE | SYNCHRONOUS | DIRECTORY) as parent,
        api.opened(
            "private",
            parent=parent,
            disposition=2,
            access=READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE,
            options=REPARSE | SYNCHRONOUS | DIRECTORY,
            security=descriptor(owner),
        ) as handle,
    ):
        data = api.security(handle)
        _, _, control, owner_offset, _, _, dacl_offset = struct.unpack_from("<BBHIIII", data)
        assert control & 0x9004 == 0x9004
        assert sid_at(data, owner_offset) == owner
        _, _, acl_size, count, _ = struct.unpack_from("<BBHHH", data, dacl_offset)
        assert count == 3 and dacl_offset + acl_size <= len(data)
        offset = dacl_offset + 8
        actual = []
        for _ in range(count):
            kind, flags, size, mask = struct.unpack_from("<BBHI", data, offset)
            assert kind == 0 and flags & 3 == 3 and mask == 0x1F01FF
            actual.append(sid_at(data, offset + 8))
            offset += size
        assert set(actual) == {owner, sid(5, 18), sid(5, 32, 544)}


def test_probe_posix_delete_read_only(api: Native, tmp_path: Path) -> None:
    path = tmp_path / "readonly"
    path.write_bytes(b"x")
    os.chmod(path, 0o444)
    with api.opened(
        nt_path(path), access=DELETE | WRITE_ATTRIBUTES | SYNCHRONIZE, options=REPARSE | SYNCHRONOUS | NON_DIRECTORY
    ) as handle:
        info = U32(0x13)
        ios = IoStatus()
        status = api.nt.NtSetInformationFile(handle, ctypes.byref(ios), ctypes.byref(info), 4, 64) & 0xFFFFFFFF
        assert status == 0, f"delete: NTSTATUS 0x{status:08x}"
    assert not path.exists()


def test_probe_links_and_mount_point(api: Native, tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    file = target / "file"
    file.write_bytes(b"x")
    os.symlink(file, tmp_path / "file-link")
    os.symlink(target, tmp_path / "dir-link", target_is_directory=True)
    make_junction(tmp_path / "junction", target)
    mount = tmp_path / "mount"
    mount.mkdir()
    root = Path(os.environ["SYSTEMROOT"]).anchor
    volume = ctypes.create_unicode_buffer(1024)
    assert api.kernel.GetVolumeNameForVolumeMountPointW(root, volume, len(volume))
    subprocess.run(["mountvol", str(mount), volume.value], check=True, capture_output=True)
    try:
        assert mount.exists()
    finally:
        subprocess.run(["mountvol", str(mount), "/D"], check=True, capture_output=True)


def test_probe_worker_environment() -> None:
    env = {name: value for name, value in os.environ.items() if name.upper() in WINDOWS_REQUIRED_NAMES}
    result = subprocess.run([sys.executable, "-I", "-c", "print(1)"], env=env, capture_output=True, check=True)
    assert result.stdout.strip() == b"1"


def test_probe_git_junction_is_link(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    (target / "marker").write_text("outside", encoding="utf-8")
    env = os.environ.copy()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    subprocess.run(["git", "init", str(repo)], env=env, check=True, capture_output=True)
    make_junction(repo / "link", target)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], env=env, check=True, capture_output=True)
    result = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-s"], env=env, check=True, capture_output=True, text=True
    )
    entries = result.stdout.splitlines()
    assert len(entries) == 1 and entries[0].startswith("120000 ") and entries[0].endswith("\tlink"), entries
