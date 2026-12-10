# Windows workspace capture with an NT handle-relative reader

## 1. Problem statement

### Current behavior

All facts below are observed on `origin/main` at `ae71a3e`, unless a line says "inferred".

- `capture_supported` returns `os_name != "nt" and reader_supported()` (`src/airedale/workspace_capture.py:86-87`). `FilesCapture.baseline` (`:738-740`) and `GitCapture.baseline` (`:1374-1376`) then record `error` / `unsafe_platform`. A Windows run gets no workspace entries.
- The reader needs `dir_fd`, `follow_symlinks`, `os.scandir(fd)` and the flags `O_DIRECTORY`, `O_NOFOLLOW`, `O_CLOEXEC`, `O_NONBLOCK` (`src/airedale/workspace_reader.py:30-37`). Python on Windows has none of them. No Python path API can bind a child open to a verified parent handle on Windows.
- The change check compares `(st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)` before and after a read (`workspace_reader.py:207-215`). On Windows, Python's `st_ctime` is the creation time (Python `os.stat_result` documentation). A same-size write with a restored modification time is then not detected.
- The name check `_part` (`workspace_reader.py:69-72`) refuses only an empty name, `.`, `..`, `/` and NUL.
- More POSIX-only code is on the capture path than the issue lists:
  - `codex_fingerprint` (`workspace_capture.py:219-246`) and `CopyGuard.remember_write_target` (`:285-337`) call `os.stat(..., dir_fd=...)`. `remember_write_target` also passes `str(target)` to `self.matches(...)` and to `self.write_targets.add(...)` (`:336-337`). On Windows, `str(target)` has `\` separators, while capture paths use `/`.
  - `prepare_private_storage` (`:874-924`) calls `os.getuid()` and checks mode `0700`.
  - `_private_write` (`:1014-1017`), `PrivateGitDirectory._make_layout` (`:1125-1157`), `_copy_private_index` (`:1273-1294`) and `PrivateStorage.close` (`:866-871`) use `dir_fd`.
  - `stop_child` (`:488-509`) calls `os.killpg(..., signal.SIGKILL)`.
  - `PatchWorker._start` (`:529-544`) starts the worker with `env={}`. The Python `subprocess` documentation states that on Windows the environment must have a valid `SystemRoot` to run a side-by-side assembly, so an empty environment can stop a program from starting. The repository already keeps the required names in `WINDOWS_REQUIRED_NAMES` (`src/airedale/agent_env.py:45`).
  - `operator_fingerprint` (`:189-216`) opens without `O_BINARY` and compares `st_ctime_ns`.
  - The object-store check in `PrivateGitDirectory._checked_command` (`:1226-1230`) accepts any `os.lstat` result with `S_ISDIR`. Inferred: a junction passes, because Python reports a junction as a directory (`os.path.islink` is false for a junction; Python 3.12 added `os.path.isjunction` for it).
  - `_inside` (`:134-161`) calls `os.path.commonpath`, which raises `ValueError` for two paths on different drives.
- `test-windows` runs `uv run pytest -rs` on `windows-latest` with Python 3.13 (`.github/workflows/ci.yml:82-100`). `tests/test_workspace_reader.py:18` skips the whole module on `nt`. `tests/test_workspace_capture.py` has 24 `os.name == "nt"` checks that skip tests. Only `TestPlatform` (`:2594-2600`) runs capture code on Windows.
- The private report helper writes no file where `os.open` has no `dir_fd` (`src/airedale/private_report.py:46-48`). A failed Windows run cannot write its workspace report.
- Git for Windows `2.56.1.windows.2` on `windows-latest` follows an NTFS junction in `git add -A`. A probe added a junction `link` to an outside directory with one file; the index then held `100644 ... link/marker`, not one `120000` entry for `link` (`DataDog/airedale#92`, CI run 48347088640, job 148457060347, `test_probe_git_junction_is_link`, 2026-12-09). Git for Windows has no setting that makes it stage a junction or a volume mount point as a link; it stages a directory symbolic link as a link (`compat/mingw.c` of Git for Windows and its "Symbolic Links" page, seen through a web search on 2026-12-09). So, on Windows, a baseline `git add -A` (`workspace_capture.py:1411-1413`) can put the bytes of files outside the workspace in the private index, and a later deletion patch takes its old side from that index with no reader check (`GitCapture._read_record` returns at once for status `D`, `:1604-1605`).

### Impact

Each Windows capture returns `unsafe_platform`. Windows runs have no review data. The `test-windows` job checks no capture behavior.

### Goals

1. Workspace capture in files mode and in git mode on Windows, on local NTFS. The output schema and the reasons stay the same as on POSIX.
2. Each POSIX reader rule also holds on Windows: handle-relative traversal, no link following, identity binding, no volume crossing, change detection, read budgets.
3. Windows-only risks are closed: all reparse point kinds, NTFS per-directory case sensitivity, ambiguous Windows names, alternate data streams.
4. `test-windows` proves the behavior on the real Windows API.

### Exclusions

- ReFS (also Dev Drive), FAT, exFAT, network shares and other file systems. They get `unsafe_platform`.
- Windows builds earlier than 17763 (Windows 10 1809, Windows Server 2019). They get `unsafe_platform`.
- Private reports on Windows (pi, Claude and workspace reports). They stay not written.
- No change to the POSIX reader contract, the output schema, `CAPTURE_REASONS` or `CAPTURE_TEXT_OMISSIONS`.
- Alternate data streams are not captured. Git does not track them either.

## 2. Proposed solution

### Overview

The reader gets a platform-neutral interface with two backends. The POSIX backend is the current code, moved with no behavior change. The NT backend calls `ntdll` through `ctypes`. It opens one name at a time relative to a verified directory handle. It lists entries on the open directory handle. It checks each handle before it reads or descends. The capture code calls only the neutral interface. Private Git storage, child processes and the helper call sites get Windows paths. In git mode on Windows, the reader also checks each path of the baseline index, because Git for Windows follows junctions.

```mermaid
flowchart TD
  P["Workspace path"] --> S{"Static check: drive-absolute path, safe names"}
  S -- "fails" --> U["unsafe_platform"]
  S --> R["Open root by NT path, reparse point not followed"]
  R --> RC{"Root probe: directory, no reparse, NTFS, local, case flag clear, all handle-fact classes answer"}
  RC -- "fails" --> U
  RC --> RH["Root handle: volume serial and file ID"]
  RH --> M{"Mode"}
  M -- "files" --> L["List the directory handle"]
  L --> LR["Listing record: name, file ID, attributes, reparse tag"]
  M -- "git" --> G["Git proposes a path"]
  G --> A["Attribute-only open of one name"]
  LR --> N{"Name rules and exclusions"}
  A --> N
  N -- "refused" --> X["changed_during_capture"]
  N --> K{"Kind from the facts"}
  K -- "symlink or other" --> E0["Entry with no bytes"]
  K -- "directory" --> D["Directory open of one name; check ID, volume, kind, case flag"]
  D --> L
  K -- "file" --> F["Data open of one name, write sharing denied; check ID, volume, kind"]
  F --> RD["Read with the POSIX budgets"]
  RD --> C{"Marker unchanged and byte count equals EndOfFile"}
  C -- "no" --> X
  C -- "yes" --> E1["Entry with hash and content"]
```

In git mode, each parent directory of the proposed path also goes through the attribute-only open and the directory open, one name at a time, from the root handle.

### Components

- `src/airedale/nt_files.py` (add). It has all `ctypes`, `ntdll` and `msvcrt` use: structures, prototypes, status classes, relative opens, listings, queries, security descriptors and deletion. The pure Python parts (record layouts, listing parser, name rules, status table, security descriptor builder and policy) import on every platform, so Linux unit tests can run them. Windows-only names are behind `sys.platform == "win32"`.
- `src/airedale/workspace_reader.py` (change). It gets the neutral interface, the POSIX backend (current code) and the NT backend adapter. The shared code keeps the hooks, the identity comparison, the read loop and the budgets.
- `src/airedale/workspace_capture.py` (change). See "Capture call sites".
- `src/airedale/agent_env.py` (reuse, no change). `WINDOWS_REQUIRED_NAMES` gives the patch worker environment on Windows.
- `src/airedale/windows_job.py` (reuse, small change). It gets an optional `role` keyword for its warning texts, so that a capture child is not called "the agent process". The default text does not change.
- `src/airedale/private_report.py` (reuse, no change).
- `.github/workflows/ci.yml` (change). The `checks` job gets one more step: `uv run pyright --pythonplatform Windows src/airedale/nt_files.py`. Reason: `pyright` on Linux does not check code behind `sys.platform == "win32"`. The `test-windows` job does not change.
- `README.md` and `AGENTS.md` (change). See "Documentation".
- `tests/test_workspace_reader.py`, `tests/test_workspace_capture.py` (change) and `tests/test_nt_files.py` (add).

The neutral interface. The plan can rename these methods; their meaning is fixed here:

```python
@dataclass(frozen=True)
class Meta:  # facts of one entry, bound to one object
    kind: str  # "file" | "directory" | "symlink" | "other"
    identity: tuple[int, int]  # POSIX (st_dev, st_ino); NT (volume serial, file ID)
    size: int
    mtime_ns: int
    marker: tuple[int, ...]  # compared before and after a read


class WorkspaceReader:
    root: Directory  # an open directory; Directory.close() releases it

    def check_root(self) -> None: ...
    def lookup(self, parent: Directory, name: str) -> Meta | None: ...  # None: no such name
    def stat_at(self, parent: Directory, name: str) -> Meta: ...  # lookup, or refuse
    def listing(self, directory: Directory) -> list[Listed]: ...
    def stat_listed(self, directory: Directory, listed: Listed) -> Meta: ...
    def open_directory_at(self, parent: Directory, name: str, before: Meta) -> Directory: ...
    def open_file_at(self, parent: Directory, name: str, before: Meta) -> File: ...
    def open_directory(self, parts: tuple[str, ...]) -> Directory: ...
    def read_stat(self, parent: Directory, name: str, before: Meta, *, hash_limit: int | None = None) -> Entry: ...
    def read(self, parts: tuple[str, ...], *, hash_limit: int | None = None) -> Entry: ...
    def git_blob_id(self, parts: tuple[str, ...], algorithm: str) -> str: ...  # Git blob ID of the bytes read
    def close(self) -> None: ...
```

On POSIX, `stat_listed` is the current `_stat` by name (`workspace_reader.py:110-118`). On NT, it returns the facts of the listing record. `Entry` does not change.

### Root handle anchor

Decision: open the root by an absolute NT path with `NtCreateFile` and `FILE_OPEN_REPARSE_POINT`, then probe the handle.

1. Static check. First, on the given path and before any normalization: it must be a drive letter, a colon and a separator (`ntpath.splitdrive` gives a two-character drive such as `C:`, and the rest starts with `\` or `/`). A drive-relative path such as `C:workspace`, a rooted path with no drive such as `\workspace`, a relative path, a UNC path, and a `\\?\` or `\\.\` path give `unsafe_platform`. Reason: `os.path.abspath` resolves a drive-relative path against the current directory of that drive, so the form must be checked before it. Then `os.path.abspath(root)` removes `.` and `..` names and must keep at least one name after the drive. Each name passes the rules in "Unsafe Windows names". 8.3 short names such as `RUNNER~1` are allowed. Reason: an NT path does not get Win32 normalization. When no name has a final dot or space, a reserved name or stream syntax, the NT path names the same object that Git and the agent see.
2. Open. The object name is `\??\` and the checked path, with `OBJ_CASE_INSENSITIVE` and no `RootDirectory`. Access, share and options are in "Handle-relative traversal". The names before the last name are trusted, as on POSIX, where `O_NOFOLLOW` protects only the last name (`workspace_reader.py:81`). Reason: these names are the operator's temporary and cache directories, not workspace content. A failed open gives `baseline_failed`, as on POSIX (`workspace_reader.py:80-88`).
3. Probe. On the open root handle, the reader runs each query of "Handle facts", then `FileCaseSensitiveInformation`, `FileFsAttributeInformation` and `FileFsDeviceInformation`. It requires: a directory with no reparse attribute, no delete pending, the case flag clear, the file system name `NTFS`, the device type disk, and the remote flag clear. A failed query gives `unsafe_platform`, whatever its status, also `STATUS_ACCESS_DENIED`. Reason: the open already granted `FILE_READ_ATTRIBUTES`, so a query that fails on that handle means that the platform does not give the facts that the reader needs. Both `baseline` methods already record the reason of a `ReaderError` (`workspace_capture.py:752-753`, `:1422-1423`).
4. `check_root()` opens the same NT path again. It compares the volume serial and the file ID with the stored values, as on POSIX (`:94-104`).

Long paths: NT paths and relative opens have no `MAX_PATH` limit (Microsoft "Maximum path length limitation"). Only Git needs a setting. See "Exclusions, Git mode and files mode".

### First-release filesystem scope

Decision: local NTFS only, Windows build 17763 or later, and the root directory must be case-insensitive.

- NTFS. Reason: Microsoft's structure pages describe the `FileId` of a listing record and the `IndexNumber` of `FileInternalInformation` both as the 8-byte file reference number. So, on NTFS, the listing can bind the open (CI checks it, see "Assumptions and risks"). ReFS needs 128-bit IDs and another listing class, and CI has no ReFS volume.
- Local. Reason: a network redirector gives listing and handle facts from another machine. Its reparse and identity rules are not tested.
- Build 17763. Reason: per-directory case sensitivity exists on NTFS from build 17134 (Microsoft WSL "Case sensitivity" page). `FileDispositionInformationEx` with POSIX semantics needs build 16299 (Microsoft `FILE_INFORMATION_CLASS` page), and the ignore-read-only flag needs build 17763 (the Microsoft page gives no version; the Go standard library uses 17763). `sys.getwindowsversion().platform_version` gives the real build.
- `capture_supported()` checks the static part: Windows, `ntdll` and `msvcrt` load, and the build. The root probe checks the part that depends on the volume.

### Handle-relative traversal

Each child open has `RootDirectory` set to a verified directory handle and `ObjectName` set to one checked name. Each open uses `OBJ_CASE_INSENSITIVE`, `FILE_OPEN`, `FILE_OPEN_REPARSE_POINT` and `FILE_SYNCHRONOUS_IO_NONALERT`. No open uses `OBJ_INHERIT` or `FILE_OPEN_FOR_BACKUP_INTENT`.

| Open | Used for | Access | Share | More options |
|---|---|---|---|---|
| Root | root anchor, `check_root` | `FILE_LIST_DIRECTORY`, `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_DIRECTORY_FILE` |
| Attribute | `stat_at`, `lookup` (the counterpart of `lstat`) | `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_OPEN_NO_RECALL`, no type flag |
| Directory | descend, list | `FILE_LIST_DIRECTORY`, `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_DIRECTORY_FILE` |
| Data | read the bytes of a file | `FILE_READ_DATA`, `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, delete | `FILE_NON_DIRECTORY_FILE`, `FILE_SEQUENTIAL_ONLY`, `FILE_OPEN_NO_RECALL` |

Reasons:

- `FILE_OPEN_REPARSE_POINT` opens a reparse point as itself (Microsoft `NtCreateFile` page). It does not protect earlier names of a path with more than one name. With one name in each open, there is no earlier name, so the reader never follows a reparse point.
- `OBJ_CASE_INSENSITIVE` gives the same lookup as Win32 programs, such as Git and the agent's tools. In the directories that the reader enters (case flag clear), NTFS matches names without case in any case.
- Root, attribute and directory handles share read, write and delete. So the reader does not block a rename, a delete or a create by the agent or by `WorkspaceManager`. Inferred from the `IoCheckShareAccess` rules: an open that asks only for attribute access does not take part in share-access checks.
- The data handle denies write sharing. See "Concurrent-change marker".
- `FILE_OPEN_NO_RECALL` and the offline attribute check stop the reader from starting the recall of a cloud or offline file.
- Inferred from the object manager: a relative open needs no specific access on the `RootDirectory` handle. NTFS checks the caller's access to the parent directory itself. CI checks it with each relative open.
- The data handle becomes a C runtime descriptor with `msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)`. Then the shared read loop uses `os.read`, as on POSIX. The descriptor owns the handle, and `os.close` closes it. If the conversion fails, `NtClose` closes the handle.
- No handle is inheritable. So the Git and patch worker children cannot get a workspace handle.

### Handle facts

Decision: the reader gets the facts of a handle from five long-standing query classes. It does not use `FileStatInformation` or `FileIdInformation`.

| Query | Fields used | Used for |
|---|---|---|
| `FileAttributeTagInformation` | `FileAttributes`, `ReparseTag` | kind (directory, reparse point and tag, offline and recall attributes) |
| `FileBasicInformation` | `LastWriteTime`, `ChangeTime` | marker, `mtime_ns` |
| `FileStandardInformation` | `EndOfFile`, `DeletePending`, `Directory` | marker, size, delete-pending refusal |
| `FileInternalInformation` | `IndexNumber` | file ID |
| `FileFsVolumeInformation` (volume query) | `VolumeSerialNumber` | volume serial |

Reasons:

- Microsoft's `NtQueryInformationFile` page lists `FILE_READ_ATTRIBUTES` as the access for `FileBasicInformation`. It lists no access requirement for `FileStatInformation` (both checked through a web search on 2026-12-09). Each handle of the reader has `FILE_READ_ATTRIBUTES` and `SYNCHRONIZE`. Inferred: the other classes in the table need no more access than `FileBasicInformation`. The root probe checks each one.
- `FileInternalInformation` gives the same 8-byte file reference number as the listing record, so the listing comparison has the same width.
- `FileFsVolumeInformation` gives the volume serial. The reader compares it only with the root value, so 32 bits are enough.
- The root probe runs each query in the table. So a missing class or a refused access shows at the root as `unsafe_platform`, before any entry is read.
- Separate queries are not one snapshot. That does not weaken the marker: a change between two queries before the read makes at least one field differ from the facts after the read. Write-sharing denial is the main guarantee (see "Concurrent-change marker").
- A data or directory handle with `DeletePending` set gives `changed_during_capture`. Reason: the name is going away during the capture.

### Directory listing

Decision: call `NtQueryDirectoryFile` on the open directory handle with `FileIdBothDirectoryInformation`.

- First call: `RestartScan` true, `FileName` null, `ReturnSingleEntry` false. Next calls: `RestartScan` false. Reason: a null name pattern lists all entries, and the first call fixes the pattern (Microsoft `NtQueryDirectoryFile` page).
- Buffer: 64 KiB, made once for each listing, alive for each call. Reason: one NTFS record is at most 104 header bytes and 510 name bytes, so each page holds at least one record.
- Status of each call: success with `Information` larger than 0 → parse the page. `STATUS_NO_MORE_FILES` → end. `STATUS_NO_SUCH_FILE` on the first call → end with no entries. Success with `Information` equal to 0, `STATUS_BUFFER_OVERFLOW` or another status → refuse the directory (see "NTSTATUS classification"). Reason: an empty success page or an overflow page has no defined parse. To end the listing there can hide entries.
- Parse bounds. `IO_STATUS_BLOCK.Information` is the byte limit. For each record: the 104-byte header is inside the limit. `FileNameLength` is even, and the name is inside the limit and inside the record. `NextEntryOffset` is 0 (last record of the page), or it is a multiple of 8, it is at least the header and name length, and the next record starts inside the limit. A violation refuses the directory.
- Names. Decode exactly `FileNameLength` bytes as `UTF-16LE` with `surrogatepass`. Skip `.` and `..`. Ignore `ShortName`. Reason: `surrogatepass` keeps unpaired surrogates, so the same name opens again. Such a name fails `UTF-8` encoding later and is not listed, as a name that is not valid `UTF-8` is not listed on POSIX (`README.md`, workspace capture section).
- Each record gives the listing facts: name, `FileId`, `FileAttributes`, reparse tag (`EaSize` when the reparse attribute is set, Microsoft `MS-FSCC` record definition), `EndOfFile`, `LastWriteTime` and `ChangeTime`.

### Identity binding

The identity is the volume serial (`FileFsVolumeInformation`) and the 64-bit file ID (`FileInternalInformation`). The reader stores the root identity and the root volume at the root anchor.

- Files mode. The "before" facts come from the listing record of the parent handle, with no attribute open. The directory or data handle must have the same file ID, the root volume and the same kind. Reason: this binds the open to the listed entry. It closes the window between the listing and the open.
- Difference from POSIX in files mode: when a name is replaced after the listing, POSIX reports the new object (for example the `symlink` entry that `TestCaptureSwap` expects for the `before_stat` stage). The NT backend gives `changed_during_capture`. Reason: the capture reports the listed object, and a replacement during the capture is a change during the capture.
- Git mode and helper lookups (no listing). The "before" facts come from an attribute-only open, which is closed after the queries. The directory or data handle must have the same file ID, the root volume and the same kind. This is the POSIX `_stat` then `_open` sequence (`workspace_reader.py:110-140`). The hook points `before_stat`, `before_open` and `after_open` stay at the same places.
- A mismatch gives `changed_during_capture`. Reason: a POSIX identity mismatch gives the same reason (`:130-135`).
- A file ID proves the object, not its bytes. The change marker proves the bytes.

### Reparse points and entry kinds

The kind comes from the facts of a listing record or of `FileAttributeTagInformation` on a handle, in this order:

1. The reparse attribute is set. A tag with the name-surrogate bit (`0x20000000`) gives `symlink`. Another tag gives `other`. Reason: the name-surrogate bit marks tags that name another object: symbolic links, junctions, volume mount points and WSL links. That is the meaning of `symlink` on POSIX. Other tags (for example deduplication, cloud placeholders, compression) can start a recall or a filter, so the reader does not read them.
2. The offline, recall-on-open or recall-on-data-access attribute is set. This gives `other`.
3. The directory attribute is set. This gives `directory`.
4. Else, the kind is `file`.

A `symlink` or `other` entry gets its kind, its modification time and its file ID. It never gets bytes, it is never opened for data and it is never entered, as on POSIX (`workspace_reader.py:172-175`). The reader checks each directory or data handle again after the open. A reparse attribute on such a handle gives `changed_during_capture`.

### Per-directory case sensitivity

- The reader queries `FileCaseSensitiveInformation` on the root and on each directory handle before it lists the directory or opens a name in it.
- Only a successful query with the flag clear lets the reader go on. A failed query is never read as "flag clear", whatever its status, also `STATUS_NOT_SUPPORTED`. Reason: Microsoft's WSL "Case sensitivity" page separates "the request is not supported" from "the attribute is disabled"; a failed query does not prove that the directory matches names without case.
- On the root, a flag or a failed query gives `unsafe_platform`. Reason: Airedale makes the root, so a flag there, or a platform that cannot answer, is out of scope.
- On a subdirectory, a flag or a failed query refuses that directory with `changed_during_capture`. No name in it is opened. Reason: the agent can set the flag. To refuse only that subtree keeps the rest of the capture, as for a POSIX mount point (`workspace_reader.py:132-133`).
- Reason for the refusal: on Windows, Git sets `core.ignorecase=true` at clone time, and Win32 tools match names without case. In a flagged directory, NTFS matches the exact case. Two name rules in one capture can make Git, the exclusions and the reader name different objects.

### Unsafe Windows names

The NT backend checks each name before any system call, as the POSIX backend does (`test_part_with_slash_refused` in `tests/test_workspace_reader.py`). It refuses:

- the POSIX set: an empty name, `.`, `..`, `/` and NUL;
- `\`, `:` (stream and drive syntax), `*`, `?`, `"`, `<`, `>`, `|` and the code points `U+0001` to `U+001F`;
- a final `.` or space. Reason: Win32 removes them, so Git and the agent open another name;
- a reserved device name, without case, as the whole name or before the first `.`, with trailing spaces removed: `CON`, `PRN`, `AUX`, `NUL`, `COM0` to `COM9`, `LPT0` to `LPT9`, `COM¹`, `COM²`, `COM³`, `LPT¹`, `LPT²`, `LPT³`, `CONIN$`, `CONOUT$` (Microsoft "Naming files, paths, and namespaces");
- a name of more than 255 `UTF-16` code units. Reason: this is the NTFS name limit, and it keeps the `UNICODE_STRING` length in range.

The reason is `changed_during_capture`, as for the POSIX set (`workspace_reader.py:69-72`). Reason: no new output reason is necessary, and the schema stays the same.

8.3 short-name forms are not refused.

- Files mode opens only long names from a listing, and the listing identity check catches a mismatch.
- Git mode can get a short name. Git's own listings give long names, but a path of the Git tree, and of the private index that comes from it, can be any string. On a volume with 8.3 names, such a path can be the short name of another entry, for example `SENSIT~1` for `sensitive_data`. The reader then opens that entry and reports it under the short-name path, which an exclusion of `sensitive_data` does not match. A process with the restore privilege can also give an entry any free 8.3 name with `SetFileShortName`.
- Reason that the decision stays: such a path needs a crafted repository tree (the README requires trusted repositories) or the restore privilege. A process that can do either can also copy the bytes of an excluded path to a captured path, on each platform. Exclusions choose what the capture reports. They are not a boundary against the evaluated repository or the agent. The README will state this (see "Documentation").
- Inferred: NTFS keeps long and short names unique in one directory, so one name opens at most one object. A `test-windows` test checks it (see "Assumptions and risks").

### Concurrent-change marker

Decision: three checks replace POSIX `st_ctime_ns` (`workspace_reader.py:207-215`).

1. Write sharing is denied. The data handle shares read and delete only. While it is open, no other handle can get write access. An existing write handle makes the open fail with `STATUS_SHARING_VIOLATION`, which gives `changed_during_capture`. Reason: this is a guarantee from the file system. It does not depend on time stamps that a caller can set.
2. A marker before and after the read, on the same handle: volume serial, file ID, `EndOfFile`, `LastWriteTime` and `ChangeTime` (see "Handle facts"). A difference gives `changed_during_capture`. Reason: `ChangeTime` is the NTFS counterpart of POSIX ctime, because data and metadata writes change it. `LastWriteTime` is the counterpart of `st_mtime_ns`. A caller with `FILE_WRITE_ATTRIBUTES` can set both, so they are the second check, not the first.
3. The byte count equals `EndOfFile`, with the same rules as POSIX (`:216-235`).

`CreationTime` is not used, because writes do not change it. Delete sharing stays allowed, so a rename or a delete during the read works as on POSIX. The bytes still come from the opened object.

Writable mapped views: a mapped view can stay after its file and section handles are closed. Microsoft's FastFAT sample refuses an open that denies write sharing while a writable user mapping exists (`MmDoesFileHaveUserWritableReferences`). Inferred: NTFS does the same. A `test-windows` test checks it. If NTFS accepts the open, the work stops and returns to design (see "Assumptions and risks").

### NTSTATUS classification

A status is a signed 32-bit value. Only `STATUS_SUCCESS` (`0`) is success for an open, a query or a set call. In the table, each status name drops the `STATUS_` prefix. The "Root open" column is for the open of the root path only. Each failed query on the open root handle gives `unsafe_platform` (see "Root handle anchor").

| Class | Statuses | Entry | Root open | Private storage |
|---|---|---|---|---|
| missing | `OBJECT_NAME_NOT_FOUND` `0xC0000034`, `OBJECT_PATH_NOT_FOUND` `0xC000003A`, `NO_SUCH_FILE` `0xC000000F`, `DELETE_PENDING` `0xC0000056`, `FILE_DELETED` `0xC0000123` | `lookup` returns `None`; else `changed_during_capture` | `baseline_failed` | `unsafe_storage`; a missing `capture.index` before the copy is not an error |
| denied | `ACCESS_DENIED` `0xC0000022`, `PRIVILEGE_NOT_HELD` `0xC0000061` | `unreadable` | `baseline_failed` | `unsafe_storage` |
| in use | `SHARING_VIOLATION` `0xC0000043` | `changed_during_capture` | `baseline_failed` | `unsafe_storage` |
| wrong kind | `NOT_A_DIRECTORY` `0xC0000103`, `FILE_IS_A_DIRECTORY` `0xC00000BA` | `changed_during_capture` | `baseline_failed` | `unsafe_storage` |
| link or recall | `STOPPED_ON_SYMLINK` `0x8000002D`, `REPARSE_POINT_ENCOUNTERED` `0xC000050B`, `IO_REPARSE_TAG_NOT_HANDLED` `0xC0000279`, `FILE_IS_OFFLINE` `0xC0000267` | `changed_during_capture` | `baseline_failed` | `unsafe_storage` |
| not supported | `INVALID_INFO_CLASS` `0xC0000003`, `NOT_IMPLEMENTED` `0xC0000002`, `NOT_SUPPORTED` `0xC00000BB`, `INVALID_DEVICE_REQUEST` `0xC0000010`, `INVALID_PARAMETER` `0xC000000D` | `changed_during_capture` | `unsafe_platform` | `unsafe_storage` |
| size | `BUFFER_OVERFLOW` `0x80000005`, `BUFFER_TOO_SMALL` `0xC0000023`, `INFO_LENGTH_MISMATCH` `0xC0000004` | `changed_during_capture` | `unsafe_platform` | `unsafe_storage` |
| end of listing | `NO_MORE_FILES` `0x80000006` on any call; `NO_SUCH_FILE` on the first call | end | not used | end |
| name taken | `OBJECT_NAME_COLLISION` `0xC0000035` | not used | not used | a new random name (10 tries), then `unsafe_storage` |
| pending | `PENDING` `0x00000103` | `changed_during_capture` | `baseline_failed` | `unsafe_storage` |
| other | each other status, also each other success code | `changed_during_capture` | `baseline_failed` | `unsafe_storage` |

Rules:

- A status never goes to an output, a log line or a span. The reason is always a fixed word, as the raw-value rule in `AGENTS.md` requires. `RtlNtStatusToDosError` is not used. Reason: the reasons are fixed, so a Win32 code adds nothing.
- `STATUS_PENDING` must not occur, because each handle is synchronous. If it occurs, the buffers and the `IO_STATUS_BLOCK` of that call stay referenced for the life of the process (they are never freed). Then the handle is closed and the entry is refused. Reason: the kernel can still write to those buffers.
- When a check after a successful open fails, the reader closes the handle before it raises.
- One exception to the size class: `NtQuerySecurityObject` and `NtQueryInformationToken` can return `BUFFER_TOO_SMALL` with the needed length. Then the call is made once more with that length, if it is at most 64 KiB.
- Variable-length volume records (`FileFsVolumeInformation`, `FileFsAttributeInformation`) use a 1 KiB buffer, so the label or the name always fits and `BUFFER_OVERFLOW` does not occur on NTFS.

### ctypes ABI

- Library: a private `ctypes.WinDLL("ntdll")` object, loaded once, with `argtypes` and `restype` set for each function. Reason: a private object does not change the shared `ctypes.windll.ntdll` functions. `windows_job.load_kernel32` uses the same pattern (`src/airedale/windows_job.py:85-104`). `WinDLL` gives the correct calling convention on 32-bit x86 and the platform convention on x64 and `ARM64`.
- Scalar types: `NTSTATUS` is `c_int32`. `HANDLE` and `PVOID` are `c_void_p`. `ULONG` and `ACCESS_MASK` are `c_uint32`. `ULONG_PTR` is `c_size_t`. `LARGE_INTEGER` is `c_int64`. `BOOLEAN` is `c_ubyte`. Information class arguments are `c_int`.
- `UNICODE_STRING`: `Length` (`c_uint16`, in bytes, never in characters), `MaximumLength` (`c_uint16`), `Buffer` (`c_void_p`). `Buffer` points to a `ctypes.create_string_buffer` of the `UTF-16LE` bytes. Reason: `c_wchar_p` converts a NUL-terminated string and can cut or change the name.
- `OBJECT_ATTRIBUTES`: `Length` (set to its `sizeof`), `RootDirectory`, a pointer to `UNICODE_STRING`, `Attributes`, `SecurityDescriptor`, `SecurityQualityOfService`, with native alignment.
- `IO_STATUS_BLOCK`: a union of `Status` (`c_int32`) and `Pointer` (`c_void_p`), then `Information` (`c_size_t`).
- Functions. Each returns `NTSTATUS`.
  - `NtCreateFile(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES, PIO_STATUS_BLOCK, PLARGE_INTEGER, ULONG, ULONG, ULONG, ULONG, PVOID, ULONG)`
  - `NtQueryDirectoryFile(HANDLE, HANDLE, PVOID, PVOID, PIO_STATUS_BLOCK, PVOID, ULONG, c_int, BOOLEAN, PUNICODE_STRING, BOOLEAN)`
  - `NtQueryInformationFile(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG, c_int)`, and `NtSetInformationFile` with the same arguments
  - `NtQueryVolumeInformationFile(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG, c_int)`
  - `NtQuerySecurityObject(HANDLE, ULONG, PVOID, ULONG, PULONG)`
  - `NtOpenProcessTokenEx(HANDLE, ACCESS_MASK, ULONG, PHANDLE)` and `NtQueryInformationToken(HANDLE, c_int, PVOID, ULONG, PULONG)`
  - `NtClose(HANDLE)`
- File information classes and record sizes: `FileBasicInformation` (4, 40 bytes; query, and set for the index copy times), `FileStandardInformation` (5, 24 bytes), `FileInternalInformation` (6, 8 bytes), `FileAttributeTagInformation` (35, 8 bytes), `FileIdBothDirectoryInformation` (37), `FileDispositionInformationEx` (64, 4 bytes), `FileCaseSensitiveInformation` (71, 4 bytes).
- Volume information classes: `FileFsVolumeInformation` (1, `VolumeSerialNumber` at offset 8), `FileFsDeviceInformation` (4, 8 bytes), `FileFsAttributeInformation` (5, name at offset 12).
- Token: `NtOpenProcessTokenEx` on the current-process handle (`-1`) with `TOKEN_QUERY`, then `NtQueryInformationToken` with `TokenUser`. The SID pointer in the result must point inside the returned buffer, and the SID length must fit in it; else `unsafe_storage`.
- Parsing: fixed records are `ctypes.Structure` types that the reader reads after the call. The listing page is parsed with `struct.unpack_from`, at offsets taken from a `ctypes.Structure` layout (`FileId` at 96, `FileName` at 104). A unit test checks each size and offset on Linux and on Windows.
- Lifetime: each buffer, structure and name buffer is a local object that stays alive until the call returns. No call gets a pointer into a Python `bytes` object.

### Capture call sites

| Call site | Today | Windows |
|---|---|---|
| `capture_supported` (`workspace_capture.py:86-87`) | refuses `nt` | returns `reader_supported(os_name)`: POSIX capabilities, or the NT static check; the root probe checks the volume |
| `FilesCapture._walk` (`:662-736`) | `os.scandir(fd)`, `reader._stat`, `reader._open`, `os.close` | `listing`, `stat_listed`, `open_directory_at`, `read_stat`, `Directory.close` |
| `GitCapture._read_record` (`:1600-1635`) | `_stat`, `_open`, `os.close` | `stat_at`, `open_directory_at`, `read_stat`, `Directory.close` |
| `GitCapture.baseline` (`:1374-1427`) | `git add -A`, then the count pass | the same, then, on Windows, the blob proof of "Git baseline provenance on Windows" |
| `codex_fingerprint` (`:219-246`) | `os.stat(..., dir_fd=...)` to find a missing name | `lookup` returns `None` for a missing name; other failures stay `guard_incomplete` |
| `CopyGuard.remember_write_target` (`:285-337`) | `os.lstat` and `S_ISLNK`; `dir_fd` walk; `str(target)` in `self.matches(...)` and `self.write_targets.add(...)` | a reparse attribute in `st_file_attributes` also counts as a link; the walk uses `lookup`, `open_directory_at`, `open_file_at`; both `self.matches(...)` and `self.write_targets.add(...)` get `target.as_posix()` (POSIX result unchanged) |
| `operator_fingerprint` (`:189-216`) | `os.open` with no `O_BINARY`; ctime marker | see "Operator files on Windows" |
| `PatchWorker._start` (`:529-544`) | `env={}` | on Windows, an environment with only the names of `WINDOWS_REQUIRED_NAMES` that `os.environ` has, with their values; POSIX keeps `env={}` |
| `PrivateGitDirectory._checked_command` (`:1226-1230`) | `S_ISDIR` of `os.lstat` | also refuses a reparse attribute in `st_file_attributes` |
| `_inside` (`:134-161`) | `os.path.commonpath` | two paths on different drives are "not inside" |
| `refused_storage_roots` (`:127-131`) | `/tmp`, `/var/tmp`, `TMPDIR` | `tempfile.gettempdir()`, `TEMP`, `TMP`, `TMPDIR`, `%SystemRoot%\Temp` |
| `prepare_private_storage`, `PrivateStorage` (`:860-924`) | `getuid`, mode `0700`, `dir_fd` | see "Private storage on Windows" |
| `_private_write`, `_make_layout`, `_copy_private_index` (`:1014-1017`, `:1125-1157`, `:1273-1294`) | `dir_fd` | NT relative creation; the copy sets the times with `FileBasicInformation` |
| `stop_child`, `run_git_process` (`:488-509`, `:927-996`) | `os.killpg` with `SIGKILL` | see "Child processes on Windows" |

### Operator files on Windows

`operator_fingerprint` reads the operator's Codex and pi `auth.json` files, outside the workspace. On Windows:

- Static path check: the rules of the root static check. A path that fails (for example a home directory on a network share) gives `guard_incomplete`. Reason: the first release supports local disks only.
- Open by NT path: access `FILE_READ_DATA`, `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE`; share read and delete; `FILE_OPEN`; options `FILE_NON_DIRECTORY_FILE`, `FILE_OPEN_NO_RECALL`, `FILE_SYNCHRONOUS_IO_NONALERT`, `FILE_SEQUENTIAL_ONLY`. There is no `FILE_OPEN_REPARSE_POINT`, so a link is followed, as `os.open` follows it on POSIX (`workspace_capture.py:191`).
- Checks on the handle, the counterpart of `O_NONBLOCK` and `S_ISREG` (`:191-194`): `FileFsDeviceInformation` gives the device type disk and the `FILE_REMOTE_DEVICE` flag clear, the same test as the root probe; `FileAttributeTagInformation` gives no directory, no reparse, no offline or recall attribute; `EndOfFile` is at most `FINGERPRINT_LIMIT`. A failed check gives `guard_incomplete`. Reasons: a link to a directory, a device or a pipe fails closed, as a FIFO fails on POSIX (`TestCopyGuardRules.test_operator_fifo_refused_without_blocking`). The static path check sees only the given path, and a followed link can reach a network share, so the handle must show a local disk.
- Read: a C runtime descriptor in binary mode, then the marker of "Concurrent-change marker" before and after the read. A difference gives `guard_incomplete`.
- A missing file and a dangling link keep their POSIX results: `None`, and `guard_incomplete` (`:204-211`).

### Private storage on Windows

- Location: an absolute `XDG_CACHE_HOME` when it is set, else an absolute `LOCALAPPDATA`, else `~\AppData\Local`. Then `airedale\capture-<random>`, as on POSIX (`workspace_capture.py:877-885`). Reason: `LOCALAPPDATA` is the Windows place for per-user caches that do not roam. `XDG_CACHE_HOME` keeps one rule for the tests and the operators.
- Refused roots: see the call site table. `_inside` uses `os.path.realpath` and `os.path.normcase` as today. The base is created with `os.makedirs` when it is missing, as on POSIX (`:894`).
- Each storage open uses `OBJ_CASE_INSENSITIVE` and `FILE_SYNCHRONOUS_IO_NONALERT`. Each open by name uses `FILE_OPEN_REPARSE_POINT`. No open uses `OBJ_INHERIT`. Each open shares read, write and delete, except the file writes and the index source read. The opens:

| Open | Relative to | Access | Share | Disposition | Options | Security descriptor |
|---|---|---|---|---|---|---|
| Base | NT path of the base | `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_OPEN` | `FILE_DIRECTORY_FILE` | none |
| `airedale` | base handle | `FILE_READ_ATTRIBUTES`, `READ_CONTROL`, `SYNCHRONIZE` | read, write, delete | `FILE_OPEN_IF` | `FILE_DIRECTORY_FILE` | private (applied only when the directory is new) |
| `airedale` identity check | NT path of `airedale` | `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_OPEN` | `FILE_DIRECTORY_FILE` | none |
| `capture-<random>` | `airedale` handle | `FILE_LIST_DIRECTORY`, `FILE_READ_ATTRIBUTES`, `FILE_WRITE_ATTRIBUTES`, `READ_CONTROL`, `DELETE`, `SYNCHRONIZE` | read, write, delete | `FILE_CREATE` | `FILE_DIRECTORY_FILE` | private |
| Layout directory (`git`, `hooks`, `git\objects`, `git\refs`, `git\info`) | its parent storage handle | `FILE_LIST_DIRECTORY`, `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_CREATE` | `FILE_DIRECTORY_FILE` | none (inherited) |
| File write (`git\config`, `git\HEAD`, `git\info\attributes`, `global.gitconfig`, `excludes`, `attributes`, `pathspecs`, `capture.index`) | its parent storage handle | `FILE_WRITE_DATA`, `FILE_READ_ATTRIBUTES`, `FILE_WRITE_ATTRIBUTES`, `SYNCHRONIZE` | read | `FILE_CREATE` | `FILE_NON_DIRECTORY_FILE`, `FILE_SEQUENTIAL_ONLY` | none (inherited) |
| Index source (`baseline.index`) | `capture-<random>` handle | `FILE_READ_DATA`, `FILE_READ_ATTRIBUTES`, `SYNCHRONIZE` | read, delete | `FILE_OPEN` | `FILE_NON_DIRECTORY_FILE`, `FILE_SEQUENTIAL_ONLY` | none |
| Delete, directory | its parent storage handle | `DELETE`, `FILE_LIST_DIRECTORY`, `FILE_READ_ATTRIBUTES`, `FILE_WRITE_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_OPEN` | `FILE_DIRECTORY_FILE` | none |
| Delete, other entry (file, reparse point, old `capture.index`) | its parent storage handle | `DELETE`, `FILE_READ_ATTRIBUTES`, `FILE_WRITE_ATTRIBUTES`, `SYNCHRONIZE` | read, write, delete | `FILE_OPEN` | no type flag | none |

- Reasons for the masks:
  - `FILE_READ_ATTRIBUTES` on each handle covers the "Handle facts" queries. `READ_CONTROL` on `airedale` and `capture-<random>` covers `NtQuerySecurityObject`.
  - `FILE_LIST_DIRECTORY` is on each handle that the removal lists.
  - `DELETE` is on each handle that gets `FileDispositionInformationEx`, and `FILE_WRITE_ATTRIBUTES` with it, because the ignore-read-only flag needs it for a read-only file (Microsoft `FILE_DISPOSITION_INFORMATION_EX` page). `capture-<random>` keeps `DELETE` so that `close()` deletes it through its own handle.
  - A file write denies write and delete sharing while Airedale writes it, so that no other handle changes it before it is complete. The index source denies write sharing, as a data read does.
  - The creation of a child needs no extra access on the parent handle (see "Handle-relative traversal").
- Creation steps, relative to handles, as the POSIX descriptor contract requires (`:894-917`):
  1. Open the base. Check: a directory, no reparse attribute.
  2. Create or open `airedale`. Check: a directory, no reparse attribute, the security policy below. Check that `os.path.realpath(parent)` equals `parent`, and that the identity check open has the same identity (parity with `:898-903`).
  3. Create `capture-<random>`, with 10 tries on a name collision. Check it in the same way, and with `_inside` as on POSIX (parity with `:904-916`).
- Private security descriptor. The owner is the token user SID. The DACL is protected and has three allow entries, each with full access and with object and container inheritance: the token user, `SYSTEM` (`S-1-5-18`) and `Administrators` (`S-1-5-32-544`). Python builds it as self-relative bytes (Microsoft `MS-DTYP` layouts) and passes it in `OBJECT_ATTRIBUTES.SecurityDescriptor`. Reasons: the explicit owner avoids the default owner of an elevated process, which is the Administrators group. Python's own `os.mkdir(path, 0o700)` on Windows grants access through `OWNER RIGHTS` (CPython `posixmodule.c`, seen through a web search on 2026-12-09), so it depends on that default owner. `SYSTEM` and `Administrators` have the same power as root on POSIX, which mode `0700` does not stop either.
- Security policy. This is a pure function with unit tests. It reads the owner and the DACL with `NtQuerySecurityObject`. It accepts the descriptor only when: the owner is the token user SID; the DACL is present and not null; each entry is an allow entry or a deny entry; each allow entry names the token user, `SYSTEM`, `Administrators`, `OWNER RIGHTS` (`S-1-3-4`) or `CREATOR OWNER` (`S-1-3-0`). A parse error refuses it. The result is `unsafe_storage`. Reason: this has the meaning of "owned by the user, mode `0700`" on POSIX (`:898-900`). Deny entries can only remove access.
- `FILE_CREATE` is the counterpart of `O_CREAT | O_EXCL | O_NOFOLLOW`: an existing name or link makes it fail. Children get the protected DACL by inheritance. A file write becomes a C runtime descriptor with `os.O_WRONLY | os.O_BINARY`.
- The index copy deletes an old `capture.index`, opens the index source, checks it (no reparse attribute), creates `capture.index`, copies the bytes, and sets `LastWriteTime` and `LastAccessTime` from the source with `NtSetInformationFile(FileBasicInformation)` on the write handle. This is the counterpart of `os.utime(..., ns=...)` (`:1287-1289`), which keeps the Git racy-timestamp rule.
- Removal (`close()`): list each directory, open each entry with the matching delete open, enter only a directory with no reparse attribute, and set `FileDispositionInformationEx` with the flags delete, POSIX semantics and ignore read-only (`0x13`). Each delete handle is closed before its parent is deleted. Reasons: POSIX semantics remove the name when the deleting handle closes, also when another program, such as a scanner, still has the file open (Microsoft `FILE_DISPOSITION_INFORMATION_EX` page); Git writes object files as read-only. A removal error is raised after all handles are closed, as on POSIX (`test_close_releases_descriptors_when_private_removal_fails`).
- Git still gets paths for `GIT_DIR`, `GIT_INDEX_FILE` and the hooks path, as on POSIX. `_checked_command` still checks the private configuration before each command (`:1215-1252`).

### Child processes on Windows

- `PatchWorker._start` passes, on Windows, only the names of `WINDOWS_REQUIRED_NAMES` (`SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`, `COMSPEC`, `PATHEXT`) that `os.environ` has, with their values. POSIX keeps `env={}`. Reasons: a Windows program can need `SYSTEMROOT` to start (Python `subprocess` documentation, see "Current behavior"); these names hold no secrets, so the worker stays isolated; the repository already uses this set for agent processes (`src/airedale/agent_env.py:45`, `src/airedale/harness/claude.py:299`).
- `run_git_process` keeps the environment that its caller gives. `PrivateGitDirectory` gives the operator environment without `GIT_*` names (`workspace_capture.py:1047`), which has these names.
- `run_git_process` and `PatchWorker._start` put the child in a `WindowsJob` (`KILL_ON_JOB_CLOSE`) directly after the spawn. Reason: Git for Windows `cmd\git.exe` and a virtual environment `python.exe` can start the real program as a child. `TerminateProcess` on the first process does not stop that child.
- `stop_child` on Windows, while the child still runs, uses the sequence of `_stop_process_tree_windows` (`src/airedale/harness/pi.py:1331-1373`):
  1. With a job: `job.terminate()`.
  2. With no job, or when `job.terminate()` fails: `taskkill /PID <pid> /T /F`, started from `%SystemRoot%\System32\taskkill.exe` with no standard input or output. The wait is at most `CHILD_STOP_LIMIT_SECONDS`, and a `taskkill` that does not end in that time is killed. Without `SYSTEMROOT`, this step is skipped.
  3. When the child still runs: `transport.kill()`.
- Then the same drain and exit wait as on POSIX, with `CHILD_STOP_LIMIT_SECONDS`, then `job.close()`. The normal end of `run_git_process` and `PatchWorker.close` also call `job.close()`. The POSIX path does not change (`workspace_capture.py:488-509`).
- Reasons: without the job, `transport.kill()` stops only the launcher (`cmd\git.exe`, a virtual environment `python.exe`). The real program can keep running and write objects into the private storage while `close()` removes it. `taskkill /T` stops the tree through the launcher, which waits for its child (inferred). An absolute path does not depend on the executable search order. Capture does not change `harness/pi.py`, because that helper works on `asyncio.subprocess.Process` and capture uses `asyncio.SubprocessTransport`.
- `start_new_session=True` stays. The Python `subprocess` documentation lists it as POSIX only. Inferred from the CPython Windows code: it is not used there. The Windows child tests show it.
- Not covered: a grandchild that starts before the job assignment is not in the job. The `windows_job.py` docstring states the same window for pi. With no job, `taskkill /T` finds children through their parent, so it does not find a child whose launcher has already exited (the `_stop_process_tree_windows` docstring states the same limit).

### Exclusions, Git mode and files mode

- Exclusions keep their rules: `excluded` with ASCII case folding (`workspace_capture.py:114-118`) and Git pathspecs `:(exclude,icase,literal)` (`:121-124`). Files mode never opens an excluded name. Non-ASCII case variants are not matched, as on macOS today (`TestExclusionRules.test_non_ascii_variant_not_matched`). Only `codex_fingerprint` reads the Codex home, through the reader.
- Files mode. Names come from the listing. `.git` parts are skipped with ASCII case folding. A `.git.` or `.git ` name fails the name rules and is refused. The 8.3 form of `.git` never comes from a listing.
- Git mode. Git proposes candidates. The reader confirms each one from the root handle, so Git is not proof of safety (`git-worktree` and `git-config` documentation: Git settings do not replace handle checks). A tracked path can be an 8.3 alias of an excluded entry (see "Unsafe Windows names").
- Git settings. `_preflight` reads the `_SNAPSHOT_KEYS` values (`:1002-1011`) with the operator environment, which does not set `GIT_CONFIG_NOSYSTEM` (`:1114-1123`, `:1047`). So a Git for Windows system value such as `core.autocrlf=true` goes into the snapshot and into the private `git/config`. `core.ignorecase`, `core.symlinks` and `core.filemode` come in the same way. End-of-line conversion still stays off: the private `info/attributes` unsets `text`, `eol`, `crlf`, `working-tree-encoding`, `ident` and `filter` (`:1136`), and `_check_attributes` checks that before the baseline (`:1159-1169`). `GIT_CONFIG_NOSYSTEM=1` is set only in the private environment (`:1189`). There it keeps system-scope entries out of the private commands, so that the `git config --list --show-scope -z` check of `_checked_command` sees only the local snapshot entries (`:1231-1246`).
- On Windows, the private configuration also sets `core.longpaths=true`, and the snapshot check expects it. Reason: without it, Git for Windows cannot open paths longer than 260 characters and can skip them with no error code, while the reader has no length limit.
- A linked worktree's `.git` file is read by Git in `_preflight`, with the operator environment, and never by the reader. Git does not list it.
- A symbolic link that Git proposes is reported as `symlink` and never entered. Git for Windows does not propose a junction or a volume mount point itself: it lists the paths below them (see "Current behavior"). Such a path fails at the junction with `changed_during_capture`, so the capture is `partial` and no byte below the junction is read.
- On Windows, a file that Git stages through a junction or a mount point at the baseline refuses the baseline, because the reader cannot read it again from the root handle (see "Git baseline provenance on Windows").
- Submodules and nested repositories stay `other`, as today.

### Git baseline provenance on Windows

Decision: on Windows, after the baseline `git add -A` and the count pass (`workspace_capture.py:1411-1421`), the capture proves the bytes of each index blob that Git took from the disk. The NT reader reads the file again from the root handle, and the Git blob ID of the bytes that it reads must equal the ID in the index. Otherwise the baseline gives `git_unsafe`.

- The check:
  1. List the index entries that differ from the HEAD tree: `git diff-index --cached -z --no-renames --ignore-submodules=all <tree> --`, in the private environment. The raw records have the same form as the `diff-files` records that `_list_changes` already parses (`workspace_capture.py:1466-1495`), and status `A` is also possible.
  2. For each record with status `A`, `M` or `T` and a new mode `100644` or `100755`: read the path with the NT reader from the root handle, with the opens and checks of a capture read (name rules, reparse attribute, identity, volume, case flag, write sharing denied, unchanged marker, byte count equal to `EndOfFile`). Compute the Git blob ID of those bytes, `blob <size>` and a NUL byte, then the bytes, with `sha256` for a 64-character ID and `sha1` for a 40-character ID, as `_old_blobs` does (`:1567`). The read has no size limit and keeps no bytes.
  3. The ID must equal the new ID of the record. A missing path, a refused path, a file that changes during the read, or another ID refuses the baseline.
- On a refusal: `GitCapture.baseline` records `git_unsafe`, and closes and removes the private storage at once, because its object store can hold bytes from outside the workspace. The capture then returns `error` / `git_unsafe` with no entries, as for other Git refusals.
- Reasons:
  - The deletion patch and the old side of a changed file come from the private index, not from the reader. Only the baseline puts disk bytes into that index (`add --refresh` at capture writes no object), so a proof of the baseline blobs closes the leak for every later record.
  - The check proves content, not the state of a path, so a change between `git add -A` and the check cannot defeat it. A blob from outside the workspace stays in the index only if, at check time, a file that the reader reaches from the root handle has the same bytes; those bytes are then in the workspace, as a copy by any process would put them. If a process removes the junction after `git add -A`, the path is missing and the baseline is refused. If it puts a normal directory and a file with other bytes in its place, the ID differs and the baseline is refused. A check of paths and kinds alone accepted both cases.
  - An entry that is equal to the HEAD tree needs no read. Its ID is the ID of a repository object, and Git writes an object only when the object store does not have it, so its bytes are repository bytes, whatever Git read from the disk.
  - An entry with mode `120000` or `160000` needs no read: the capture never shows the bytes of a link or a gitlink (`_old_blobs` reads only entries of kind `file`, `:1511`; `_old_kind`, `:1593-1598`). So a tracked link that `core.symlinks=false` checks out as a plain file passes.
  - The reader's refusals apply to each blob that the baseline took from the disk: a junction, a mount point, a case-sensitive directory, an offline or other reparse file, and an unsafe name all refuse the baseline.
  - `git_unsafe` is the reason for a Git behavior that the capture cannot accept (README, workspace capture section). No new reason is necessary.
- The neutral reader interface gets one more method, `git_blob_id(parts, algorithm)`, which uses the shared read loop with no retention. The POSIX backend has it too, so Linux tests can compare it with `git hash-object`.
- Cost: one more read of each file that the setup added or changed against the HEAD tree, usually a few files. A large file costs one more full read, which is the same order of time that `git add -A` spent on it.
- POSIX does not change. Git does not follow symbolic links there, and the issue keeps the POSIX contract.
- At capture, no check of this kind is necessary. Git can read names and bytes below a junction that the agent makes (to list untracked paths, to read `.gitignore` files and to refresh the copied index), but none of them goes to the output: the new side of each record comes from the reader, which refuses a path through a junction, and the old side comes from the checked baseline index. The agent works after the baseline, so it cannot put bytes into the baseline index.

### Documentation

- `README.md`, workspace capture section: capture runs on Linux, macOS and Windows (local NTFS, build 17763 or later). It lists the Windows refusals and their reasons, the storage location and its access rules, the deny-write read, the refusal of unsafe names and case-sensitive subdirectories, that alternate data streams are not captured, and that an exclusion matches names, so a tracked 8.3 alias path of an excluded entry is not excluded. It also states that, on Windows, git mode refuses a baseline (`git_unsafe`) when Git staged a file that differs from the HEAD tree and that the reader cannot read with the same bytes (for example through a junction, a mount point or a case-sensitive directory, or an offline file), and that paths below a junction that appears later are refused (`partial`, `changed_during_capture`); a junction to a large tree can make the capture reach its 60-second limit.
- `README.md`, private reports: on Windows, a failed run with capture entries reports `not_written`.
- `README.md`, Windows support: capture uses the real Windows API and `test-windows` tests it.
- `AGENTS.md`, capture bullet: the same facts in short form.

### Delivery

One issue and one PR. Reason: files mode and git mode share the reader and the call sites, so a part cannot be merged and verified alone. The plan orders the commits so that the reviewer can read the POSIX refactor separately from the NT code.

## 3. Edge cases and invariants

Invariants:

1. The reader never follows or reads a reparse point. Each relative open has one name and `FILE_OPEN_REPARSE_POINT`. Each directory or data handle is checked for the reparse attribute.
2. Each open after the root anchor is relative to a verified directory handle. No path string is resolved again, except the root path in `check_root`.
3. Each directory or data handle has the root volume and the identity of its "before" facts.
4. The reader reads bytes only from a handle whose own facts give the kind `file`.
5. A read result is accepted only with write sharing denied, an unchanged marker and a byte count equal to `EndOfFile`.
6. Each directory that the reader lists or opens a name in has a successful case-flag query with the flag clear.
7. No unsafe Windows name reaches a system call.
8. No handle is inheritable. Each handle is closed on each path, also on errors.
9. The POSIX behavior, the output schema and the reason lists do not change.
10. No raw path, status or system text goes to an output, a log line or a span.
11. The budgets (`HASH_LIMIT`, `DIFF_INPUT_LIMIT`, `_READ_SIZE`, the 8000-byte binary prefix), the configured limits and the time limits are the same as on POSIX.
12. No child process gets an environment name outside its POSIX set, except the Windows names that a Windows program needs to start.
13. On Windows, each blob that the baseline took from the disk has the Git blob ID of bytes that the NT reader read from the root handle after `git add -A` (baseline provenance check).

Edge cases:

- A file that a leftover process holds open for write gives `changed_during_capture` at capture (status `partial`) and `baseline_failed` at baseline.
- A byte-range lock makes `os.read` fail with a permission error, which gives `unreadable` (shared read loop, `workspace_reader.py:236-239`).
- A name that is deleted between the listing and the open gives `changed_during_capture`, as on POSIX. A handle with `DeletePending` gives the same reason.
- An oplock break or a slow disk can block a call. The 60-second limit can then be exceeded, as the README already states for POSIX.
- A file with more than one hard link is read, as on POSIX. The copy guard still hides copies of credentials.
- Alternate data streams are not listed and not opened.
- A file with the offline or a recall attribute is `other`, with no bytes.
- A directory with very many entries uses memory as on POSIX. There is no new limit.
- A workspace on a `subst` drive resolves to the real volume. It is accepted if that volume is local NTFS.
- An operator home directory on a network share gives `guard_incomplete` (see "Operator files on Windows").
- Git mode on Windows: a file that Git stages at the baseline through a junction, a mount point or a case-sensitive directory, or an offline or other reparse file that Git stages, gives `git_unsafe` when it differs from the HEAD tree. A file equal to the HEAD tree is not read again. A junction that the agent makes later gives `partial` with `changed_during_capture` for each path below it, and a junction to a large tree can make the capture reach `timeout`.
- Python 3.11 to 3.14 on Windows: the NT code uses only `ctypes`, `msvcrt` and `struct`, and no `os` feature of one Python version. CI runs only Python 3.13 on Windows.

## 4. Alternatives considered

- Keep the refusal on Windows. Rejected: Windows capture is the goal of the issue.
- Win32 path calls (`os.scandir`, `os.stat`, `CreateFileW` with `FILE_FLAG_OPEN_REPARSE_POINT` on each path). Rejected: each call resolves the full path again, so a junction put into an earlier name is followed. Win32 has no relative open.
- Path opens with a `GetFinalPathNameByHandle` check after the open. Rejected: the check comes after the open, so a recall or an oplock break on the wrong object has already happened, and the check can race.
- Paths with more than one name and `OBJ_DONT_REPARSE`. Rejected: the Win32 `NtCreateFile` page does not document the flag, and its coverage is not known. One name in each open makes it unnecessary.
- `GetFileInformationByHandleEx` for listings and queries. Rejected: it adds a second error domain (`GetLastError`) on top of the same kernel call.
- `FileStatInformation` and `FileIdInformation` for the handle facts. Rejected: Microsoft does not document the access that `FileStatInformation` needs, so a handle with only `FILE_READ_ATTRIBUTES` can fail on some systems. `FileIdInformation` adds a 64-bit serial and a 128-bit ID that the NTFS-only scope does not need. Fewer calls do not make the marker stronger (see "Handle facts").
- `FileIdExtdDirectoryInformation` and 128-bit IDs, for ReFS. Deferred: ReFS is out of scope for the first release.
- A marker with `CreationTime` (`st_ctime` on Windows). Rejected: writes do not change it.
- A marker with no write-sharing denial. Rejected: a caller with `FILE_WRITE_ATTRIBUTES` can set `LastWriteTime` and `ChangeTime` back.
- No sharing at all for the data handle. Rejected: it also blocks other readers, renames and deletes, which changes what the agent's processes see more than necessary.
- The USN change journal as the marker. Rejected: the journal must be active on the volume, it needs another control code interface, and write-sharing denial gives a stronger guarantee.
- Read a failed case-flag query as "flag clear" on local NTFS. Rejected: a failure does not prove case-insensitive matching (see "Per-directory case sensitivity").
- Accept case-sensitive directories. Rejected for the first release: see "Per-directory case sensitivity".
- A new output reason such as `unsafe_name`. Rejected: it changes the schema. POSIX already uses `changed_during_capture` for unsafe names.
- Two PRs, files mode first. Rejected: see "Delivery".
- Private storage with path writes in an ACL-protected directory. Rejected: it is weaker than the POSIX descriptor contract (`workspace_capture.py:1014-1017`), and the NT primitives exist for the reader in any case.
- Python's `os.mkdir(path, 0o700)` for the storage ACL. Rejected: it depends on the default owner (see "Private storage on Windows"), and it does not check a directory that already exists.
- `advapi32` SDDL calls for the security descriptor. Rejected: a second error domain and string parsing of SDDL short names. Byte layouts let Linux unit tests check the policy.
- Pin the private storage with a handle that denies delete sharing. Rejected: it is stronger than POSIX and depends on the share mode that Windows uses when Git renames its lock files. If that assumption is wrong, each git-mode capture fails.
- The full parent environment for the patch worker on Windows. Rejected: the worker gets workspace bytes, and the POSIX design keeps it without an environment. Only the names that Windows needs to start a program are added.
- `transport.kill()` alone when there is no job. Rejected: it stops only the launcher (see "Child processes on Windows").
- Refuse capture when the job cannot be made. Rejected: `taskkill /T` stops the tree in that case, and a rare Windows policy would then make each capture fail.
- A Git setting that makes Git for Windows stage junctions as links. Rejected: there is none (see "Current behavior").
- Before `git add -A`, walk the workspace and refuse any directory reparse point. Rejected: it also refuses a directory symbolic link that Git stages as a link, it checks the disk and not what Git indexed, and it needs a second full walk.
- Exclude each junction from Git with a pathspec found by a walk. Rejected: it needs the same walk, and it changes which paths Git tracks, while a refusal keeps one rule.
- Remove the paths below a junction from the private index and go on. Rejected: the object store still holds their bytes, and the baseline would then not match the workspace.
- Check paths and kinds after `git add -A`, and accept a missing path. Rejected: a process that removes the junction, or puts a normal directory in its place, between `git add -A` and the check leaves the staged bytes in the index (Implementer finding on the earlier check).
- Build the baseline index from reader bytes (`git hash-object -w --stdin` and `git update-index --index-info`). Rejected: it replaces Git's own staging rules (ignore rules, untracked files, modes, exclusions) with new code. The blob proof gives the same guarantee and keeps Git's rules.
- Refuse git mode on Windows. Rejected: the provenance check makes it safe, and git mode is the mode of repository workspaces.
- Refuse 8.3 alias names in git mode, or check the long name of each opened entry. Rejected for the first release: a name rule cannot see a short name set with `SetFileShortName`, a long-name check adds a query to each open, and neither one stops a process that copies excluded bytes (see "Unsafe Windows names").

## 5. Assumptions and risks

- Verified on `windows-latest` by the probe run of 2026-12-09 (`DataDog/airedale#92`, CI run 48347088640): the build is 17763 or later and the volume is local NTFS; the five "Handle facts" queries and `FileCaseSensitiveInformation` succeed on handles with `FILE_READ_ATTRIBUTES` and `SYNCHRONIZE`; a listing `FileId` equals the `IndexNumber` of the handle, and `EaSize` holds the reparse tag; a relative open needs no access on the `RootDirectory` handle; a deny-write open fails with `STATUS_SHARING_VIOLATION` with a write handle and with a writable mapped view whose handles are closed; the private security descriptor create, the POSIX delete of a read-only file, the worker start with the required names, and the creation of symbolic links, junctions and mount points all work. The assumptions below about these facts keep their checks, because the `test-windows` criteria run them again on each head.
- Assumption: on the NTFS volume of `windows-latest`, the five "Handle facts" queries succeed on handles with `FILE_READ_ATTRIBUTES` and `SYNCHRONIZE`. Source: these are base classes of NTFS, Microsoft documents `FILE_READ_ATTRIBUTES` for `FileBasicInformation`, and the probe run passed. Check: the root probe in each `test-windows` capture test, and the probe criterion below. If false: each capture gives `unsafe_platform` on CI, whatever the status (also `STATUS_ACCESS_DENIED`), and the `test-windows` criteria fail. There is no further fallback class. The Implementer stops and sends the class, the status and the build to the Delivery Lead.
- Assumption: on `windows-latest`, `FileCaseSensitiveInformation` succeeds on a local NTFS directory and gives the flag clear. Source: the feature exists on NTFS from build 17134 (Microsoft WSL "Case sensitivity" page). Check: the root probe, and the case-flag criterion below. If false (for example `STATUS_NOT_SUPPORTED`): capture stays `unsafe_platform` on that runner, because a failed query is never read as "flag clear". The `test-windows` criteria fail. The Implementer stops and sends the status and the build to the Delivery Lead. A rule that accepts a failed query needs a new design decision.
- Assumption: NTFS refuses an open that denies write sharing while a writable user mapping exists. Source: Microsoft's FastFAT sample and the `MmDoesFileHaveUserWritableReferences` page; NTFS is inferred. Check: a `test-windows` test maps a file for write, closes the file and section handles, keeps the view, and captures. If false: a process of the same user that writes through a mapped view during the read and does not change the time stamps can give a torn read, and the mapped-view criterion cannot pass. The work stops and returns to design for another consistency check. Delivery waits for that decision.
- Assumption: the `FileId` of a listing record equals the `IndexNumber` of `FileInternalInformation` on NTFS. Check: each positive read test. If false: each read fails closed, and CI shows it.
- Assumption: `EaSize` of a listing record has the reparse tag when the reparse attribute is set. Check: the kind tests for junctions and symbolic links. If false: only the kind label changes (`other` in place of `symlink`). No bytes are read in either case.
- Assumption: NTFS refuses a long name that equals the short name of another entry in the same directory. The probe passed, but its log does not show whether the runner volume made an 8.3 name, so the check may not have run. Check: the name-uniqueness criterion below. If false: one name can open two objects, and the work stops and returns to design.
- Assumption: Git for Windows stages a directory symbolic link as one `120000` entry and does not enter it (its "Symbolic Links" page; not probed). Check: the baseline provenance criterion below. If false: Git stages files below such a link, the blob proof cannot read them through it, and the baseline is refused with `git_unsafe`, which is safe, but repositories with directory symbolic links lose git-mode capture on Windows; the work stops and returns to design.
- Assumption: a relative open needs no specific access on the `RootDirectory` handle. Check: each relative open in `test-windows`. If false: the relative opens fail closed (`changed_during_capture`, `unsafe_storage`), and the plan adds `FILE_TRAVERSE` to the directory handles.
- Assumption: the `windows-latest` runner can make symbolic links, junctions and volume mount points (the runner user is an administrator). Check: these tests fail, and do not skip, when `GITHUB_ACTIONS` is `true`.
- Risk: a wrong `argtypes` value or structure layout can crash the process (access violation) in place of an exception. Mitigation: each function has `argtypes` and `restype`, a unit test checks each layout, the PR review has a checklist for the ABI, and `test-windows` runs each call.
- Risk: a grandchild of a Git or patch worker launcher can start before the job assignment and stay alive after a stop. With no job, a child of a launcher that has already exited is not found by `taskkill`. The stop still ends within its time limits and logs the fixed warning. These are the limits that pi already accepts.
- Risk: a process of the same user can change the private storage during the run, as on POSIX. The check of the private configuration before each Git command stays the guard. This is not a regression.
- Risk: a blocking call (oplock break, slow disk) can make capture exceed 60 seconds, as on POSIX.
- Risk: in git mode, a junction that the agent makes to a large tree makes Git list that tree at capture, which can end in `timeout`. No byte below the junction is read.
- Risk: on Windows, a failed run loses its capture entries, because the private report is not written (`private_report.py:46-48`). The metadata says `not_written`.
- Risk: 32-bit x86 and `ARM64` Windows are not tested. CI runs only x64.
- Escalation: none. No decision in this design needs an authority that the squad does not have.

## 6. Success criteria and review requirements

Each criterion has a tag for its check type: `[unit]` runs in the Linux `test` job and in `test-windows`; `[posix]` runs in the Linux `test` job (Python 3.11 to 3.14); `[test-windows]` runs in `test-windows` on `windows-latest`, and the `pytest -rs` summary shows it passed, not skipped; `[checks]` runs in the `checks` job; `[docs]` and `[review]` are checked by the reviewer.

1. `[unit]` Check the `ctypes` layouts → expect `FILE_ID_BOTH_DIR_INFORMATION` with `FileId` at 96 and `FileName` at 104; `FILE_BASIC_INFORMATION` of 40 bytes; `FILE_STANDARD_INFORMATION` of 24 bytes; `FILE_INTERNAL_INFORMATION` and `FILE_ATTRIBUTE_TAG_INFORMATION` of 8 bytes; `VolumeSerialNumber` at offset 8 of `FILE_FS_VOLUME_INFORMATION`; and `UNICODE_STRING`, `OBJECT_ATTRIBUTES` and `IO_STATUS_BLOCK` sizes that match the pointer size.
2. `[unit]` Parse synthetic listing pages: several records, `.` and `..`, a last record with offset 0, an odd name length, a name past `Information`, a next offset past the end, and a success with `Information` equal to 0 → expect the names for the valid pages and a refusal for each other page.
3. `[unit]` Classify each status in the table, and one status that is not in it → expect the class in the table, and the "other" class for the unknown status.
4. `[unit]` Check the name rules with each refused form (`CON`, `nul.txt`, `COM¹`, `CONIN$`, `a:b`, `a\b`, `x.`, `x `, a 256-unit name) and with names that must pass (`aux_file.c`, ` lead`, an unpaired surrogate) → expect refusal before any backend call for the first set, and success for the second set.
5. `[unit]` Build the private security descriptor and run the policy on it, and on descriptors with an `Everyone` allow entry, a null DACL, another owner, an object entry type and cut bytes → expect acceptance only for the built descriptor.
6. `[unit]` Call `capture_supported("nt")` on Linux → expect `False`. Build the patch worker environment for Windows from a fake `os.environ` with secrets and the required names → expect only the required names that are present.
7. `[posix]` Run all current tests of `tests/test_workspace_reader.py` and `tests/test_workspace_capture.py` → expect a pass, with only mechanical changes for the renamed reader calls, `env == {}` for the patch worker, and unchanged `CAPTURE_REASONS` and `CAPTURE_TEXT_OMISSIONS`.
8. `[test-windows]` Open a reader on a plain temporary directory → expect `capture_supported()` `True`, and a root probe in which each "Handle facts" query and `FileCaseSensitiveInformation` succeed, with the flag clear.
9. `[test-windows]` Run the reader tests with Windows links (link before the stat, link between the stat and the open, directory between the stat and the open, swap after the open, moved-in directory, swap under load, root replaced and removed, name with a separator refused with no system call, final link refused, hash and diff limits, one read for each file, binary prefix), and an unreadable file made with a deny entry for the user → expect the same results as on POSIX, and `unreadable` for the unreadable file.
10. `[test-windows]` After the baseline, put a junction, a directory symbolic link, a file symbolic link and a volume mount point of the system volume in the workspace, with a marker file behind each, and capture in both modes → expect no marker bytes in the output in each case. In files mode, expect kind `symlink`, no bytes and no entry below the link. In git mode, expect a `symlink` entry for each symbolic link, and for the junction and the mount point no entry below them, with status `partial` and reason `changed_during_capture`.
11. `[test-windows]` Replace a listed file and a listed directory with another object (rename, then create) between the listing and the open → expect `changed_during_capture` and no bytes of the new object.
12. `[test-windows]` Change a file during its read in three ways: a writer that opens it during the read, a writer that holds a write handle before the read, and a writable mapped view with its handles closed → expect for the first a sharing violation for the writer and the original bytes in the entry, and for the other two `changed_during_capture`.
13. `[test-windows]` Create `CON`, `nul.txt`, `COM¹`, `trail.` and `trail ` with `\\?\` paths and capture in files mode → expect status `partial` with `changed_during_capture`, and a spy that shows no open of these names.
14. `[test-windows]` Set the case flag on a subdirectory with `fsutil file setCaseSensitiveInfo` (this test skips with a reason only when `fsutil` fails), and force, through the query helper, a set flag and a `STATUS_NOT_SUPPORTED` result, each on a subdirectory and on the root → expect the subdirectory refused with no name in it opened, and `unsafe_platform` for the root, in each case.
15. `[test-windows]` Force a failed "Handle facts" query on the root (`STATUS_ACCESS_DENIED` and `STATUS_INVALID_INFO_CLASS`), a file system name other than `NTFS`, the remote device flag, and a build below 17763, and give a drive-relative root (`C:workspace`) and a rooted root with no drive (`\workspace`) → expect `unsafe_platform` and no listing.
16. `[test-windows]` Run the files-mode capture classes (`TestFilesMode`, `TestExclusions`, `TestCopyGuard`, `TestCaptureSwap`, `TestSwapUnderLoad`, `TestRootIdentity`, `TestCaptureTime`, `TestLimits`, `TestCopyGuardRules`), with the FIFO tests replaced by an offline-attribute file and by an operator `auth.json` that is a link to a directory → expect a pass, kind `other` with no bytes for the offline file, `guard_incomplete` for the linked operator file, and `changed_during_capture` for the `before_stat` swap case (see "Identity binding").
17. `[test-windows]` Run the git-mode capture classes (`TestPrivateGitDirectory`, `TestGitBaseline`, `TestAgentView`, `TestGitCapture`, `TestChangesAndTexts`, `TestGitExclusions`, `TestGitCaptureSwap`, `TestGitCaptureTime`, `TestVerifiedBytes`, `TestConfigurationCheck`), and capture a changed file whose path is longer than 260 characters → expect a pass, and the long-path file in the output.
18. `[test-windows]` Write a setup file with `remember_write_target` under a subdirectory, with bytes equal to a fingerprint → expect the `/` form of its path in `write_targets` and the entry hidden as `credential_copy`.
19. `[test-windows]` Create the private storage, then try an existing `airedale` with an `Everyone` allow entry, a junction at `airedale`, and storage inside the temporary directory → expect owner equal to the user SID and a protected DACL with only the user, `SYSTEM` and `Administrators` for the first, and `unsafe_storage` with no Git command for the other three. `close()` removes the tree, also read-only object files and a junction planted inside it (as a link, with its target kept), and releases the handles when the removal fails.
20. `[test-windows]` Time out a fake Git (a Python script started with the required Windows names, which starts a grandchild and sleeps), and run the patch worker tests (start, stop, cancel, frame limit, isolation) → expect both processes of the fake Git to end within the stop limit, and an isolation test that sees only required Windows names, with `SYSTEMROOT` among them.
21. `[test-windows]` Count the process handles before and after 20 files-mode captures of a tree with files, directories, links, refused names and a held write handle → expect the same count. Reason for files mode only: child processes and the event loop make their own handles.
22. `[test-windows]` Fingerprint an operator file with CRLF line ends → expect the same fingerprint as for the same bytes on POSIX.
23. `[test-windows]` Force `WindowsJob.attach` to return `None`, then time out a fake Git (a Python script started with the required Windows names, which starts a grandchild and sleeps) → expect `taskkill` from `%SystemRoot%\System32` to run, both processes to end within the stop limits, and no "did not stop" warning.
24. `[test-windows]` Make a directory `sensitive_data` in the temporary directory, read its short name with `GetShortPathNameW`, then create a long name equal to that short name in the same directory → expect `STATUS_OBJECT_NAME_COLLISION`. If the volume makes no 8.3 names, `GetShortPathNameW` gives the long name, the test records that fact, and no alias can exist there.
25. `[test-windows]` In git mode, check the baseline blob proof in each of these cases. A refused case must also give the capture `error` / `git_unsafe` with no entries, no marker bytes in the output, and no private storage directory left after the baseline.
   - A junction and a volume mount point in the workspace before the baseline, each with a marker file behind it → expect `git_unsafe`.
   - The same junction, removed by a Git command hook after `git add -A` and before the check (the hook runs at the `diff-index` command) → expect `git_unsafe`.
   - The same junction, replaced at the same point by a normal directory with a `marker` file that has other bytes → expect `git_unsafe`.
   - The same junction, replaced at the same point by a normal directory with a `marker` file that has the same bytes → expect the baseline to pass, because the bytes are then in the workspace.
   - A new file in a case-sensitive subdirectory (flag forced through the query helper), and a new file with the offline attribute → expect `git_unsafe` in each case.
   - A tracked symbolic link in a repository with `core.symlinks=false`, so that the worktree has a plain file for it → expect the baseline to pass.
   - A directory symbolic link before the baseline, deleted before the capture → expect one deleted `symlink` entry and no marker bytes.
26. `[checks]` Run `ruff`, `pyright`, and `pyright --pythonplatform Windows src/airedale/nt_files.py` → expect no error.
27. `[docs]` Read `README.md` and `AGENTS.md` → expect the facts listed in "Documentation".
28. `[review]` The Adversarial Reviewer challenges this design, and Romain approves it, before the plan step.
29. `[review]` The PR review checks: `argtypes` and `restype` for each function; each buffer alive across its call; each handle closed on each path; no `OBJ_INHERIT`; `FILE_OPEN_REPARSE_POINT` and one name on each relative open; the access, share and option values of each open equal to this design; the status table equal to this design; no raw status or path in outputs and logs; a POSIX diff that is only mechanical.
30. `[review]` The Reviewer's PR readiness report uses a `test-windows` run on the PR head commit in which each `[test-windows]` criterion passed and did not skip. The only allowed skip is the `fsutil` case of the case-flag criterion.
