# Capture the workspace changes of each run before cleanup

## Problem statement

### Current behavior

- Each run gets a new workspace. `WorkspaceManager.workspace()` applies the setup steps (`restore`, `remove`, `write`), yields the path, and deletes the directory in a `finally` block. This occurs on success, on error and on timeout (observed: `src/airedale/workdir.py:107-140`).
- `_task_body` runs the agent inside that block. It returns `result.to_output_data()` only after the block ends (observed: `src/airedale/experiment.py:355-386`). Thus the directory is deleted before ddtrace stores the output and before the evaluators run.
- The output has exactly four keys: `answer`, `usage`, `tool_calls` and `harness` (observed: `src/airedale/types.py:259-266`). The rubric judge reads only `answer` (observed: `src/airedale/scoring/rubric.py:248-253`).
- When the task raises, ddtrace records `output = None` for the row (observed: `ddtrace/llmobs/_experiment.py:2781-2809` at [ddtrace v4.17.2](https://github.com/DataDog/dd-trace-py/blob/v4.17.2/ddtrace/llmobs/_experiment.py)).
- Airedale writes two harness-managed items into the workspace during a run: the Codex home `.dd-ai-devx-codex-home/` with a copy of the operator `auth.json` (observed: `src/airedale/harness/codex.py:381-390`), and staged scenario skills in `.claude/skills/<name>/` or `.codex/skills/<name>/` (observed: `src/airedale/skills.py:418-449`). Git `info/exclude` hides them only in a git workspace (observed: `src/airedale/skills.py:84-130`). Pi writes its private agent directory outside the workspace (observed: `src/airedale/harness/pi.py:1174-1197`).

### Impact

The file changes of a coding or remediation run are lost. Only the text that the agent writes about its changes is stored and scored. Benchmarks that must inspect or score real file changes cannot run. Two planned features need this evidence: the judge input of [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38) and the local export of [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36).

### Goals

1. Record bounded evidence of the file changes of each run before the workspace is deleted.
2. In a git worktree, record status, diff and untracked files relative to the state after the setup steps, not relative to `ref`.
3. In a workspace without a repo, record a file listing with sizes, hashes and small text contents, relative to the state after the setup steps.
4. Never record a harness-managed path or a credential, in both kinds of workspace.
5. Let each scenario turn the capture on and set limits that fit LLM Observability.
6. Also capture failed and timed-out runs, with no change to the failure behavior.

### Non-goals

- Judge input from the capture ([DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38)).
- A command evaluator in the live workspace ([DataDog/airedale#37](https://github.com/DataDog/airedale/issues/37)).
- Local JSONL export and `--keep-workdirs` ([DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36)).
- Sandbox policy and writable Codex modes ([DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41), [DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87)).
- A scan for secrets in content that the agent writes.
- Files that git ignores in a git workspace, the git commit history, and changes outside the workspace.

### Constraints

- **Isolation.** The capture must not change what the agent sees: `HEAD`, the real index, the files of the workspace and `info/exclude` stay as they are today. The capture must never write in the user checkout. `repo = "self"` is already an independent `--no-hardlinks` clone in a cache (observed: `src/airedale/workdir.py:15-24`, `tests/test_workdir.py:184`).
- **Compatibility.** A scenario without capture configuration keeps the same output, spans, logs and exit codes. Unknown TOML keys stay a `ConfigError`. The design must work on Python 3.11 to 3.14, on Linux, macOS and Windows (CI matrix: `.github/workflows/ci.yml:50-107`), with no new dependency (`CONTRIBUTING.md:60-71`).
- **Security.**
  - No credential goes to an output, a span, a log or a report.
  - The raw text of a failed run stays out of LLM Observability and goes only to a private local file. This rule exists today for pi and Claude (observed: `AGENTS.md:763-765`, `README.md:67-99`). This design applies it to the workspace content of a failed run (inference: that content is raw text that the model wrote about the run).
  - No raw git stderr and no raw exception text goes to an output, a span or a log.
  - No command from the repository or agent git configuration runs during the capture.
  - The capture never follows a link or a junction, and never reads through a path part that was replaced between its check and its open. Thus no byte and no name reaches the output from outside the workspace directory, also when an agent process swaps directories during the capture. This holds on Linux, macOS and Windows. Content that is in the workspace directory when the reader gets to it is workspace content, also when a process copied, moved or hard-linked it there from outside. Such content is the same as files that the agent writes (see "Boundary of the reader").
  - The trust model does not change: model commands already run as the operator OS user (observed: `AGENTS.md:394-399`, "So trust covers the model's commands too").

## Proposed solution

### Flow

The capture runs in `_task_body`, inside the `workspace()` block. It is the only place that knows the run outcome and the scenario. The baseline is recorded after the setup steps and before the runner is created. The changes are captured after the runner stops and before the block deletes the directory.

```mermaid
flowchart TD
    A["workspace(): setup steps applied, path yielded"] --> B{"capture on for this scenario?"}
    B -- no --> R["create_runner + runner.run (same as today)"]
    B -- yes --> C["record baseline: git temporary index tree, or file map"]
    C --> D["create_runner + runner.run under the run deadline"]
    D -- success --> E["capture changes"]
    D -- "runner error" --> F["capture changes"]
    D -- timeout --> F
    D -- cancellation --> X["no capture; the cancellation continues"]
    E --> G["output.workspace = capture object; span metadata = summary"]
    F --> H["private report file (mode 0600); span metadata = summary; fixed log line"]
    H --> I["raise the original error (same object, same text)"]
    G --> J["workspace() ends: directory deleted"]
    I --> J
    X --> J
```

### Components

- **Add** `src/airedale/workspace_capture.py`. It holds the capture settings, the exclusion rules, the baseline recorder, the capture of changes, the output schema and the private report writer. A recorder is an async context manager: it records the baseline when it starts, gives `capture()`, and deletes its temporary files when it ends. The temporary files are in a new temporary directory outside the workspace.
- **Add** `src/airedale/workspace_reader.py`. It is the safe reader of the workspace (see "Safe reads in the workspace"), with a POSIX part and a Windows part. The Windows part calls the Windows API through `ctypes` and a small API object, as `src/airedale/harness/windows_job.py` does.
- **Change** `src/airedale/config/experiment.py`. `WorkdirConfig` gets a `capture` field (`None` when off). The parser reads the `capture` key, with a new check for `exclude` entries. The `write` path check does not change. The module also holds `capture_envelope(...)`, which returns the object without `files`. The parser uses it for the size check of the configuration, and the capture module builds each result from it, so the fields of the object have one source. The config module never imports the capture module.
- **Change** `src/airedale/experiment.py`. `_task_body` opens the recorder when capture is on, and routes the result by run outcome.
- **Change** `src/airedale/types.py`. `HarnessResult` gets an optional `workspace` field (default `None`). `to_output_data()` adds the `workspace` key only when the field is set, so the four-key output stays the same without capture.
- **Reuse with no change:** `src/airedale/workdir.py` (`workspace()` keeps its `Path` yield), `airedale.private_report.open_private_report`, `airedale.skills.STAGED_MARKER` and `_derive_skill_name`, `airedale.harness.codex.ISOLATED_CODEX_HOME_DIRNAME` and `CodexRunner._operator_codex_home`, `airedale.harness.pi._operator_agent_dir`, `airedale.harness.runner_engine`, `airedale.safe_log.exception_summary`.
- **Change** the docs: `README.md` (Working directories, Private report of a failed run) and `AGENTS.md` (workdir contract, `HarnessResult` contract, LLM Observability reporting contract).

The recorder is not in `WorkspaceManager`, because `workspace()` does not know the run outcome or the engine. This keeps the `workspace()` API and its tests unchanged.

### Configuration

The capture is part of the `workdir` table. A scenario without a repo can also use it: `[scenarios.<name>.workdir]` with only `capture` gives an empty directory, the same as no `workdir` (observed: `src/airedale/workdir.py:112-118`).

```toml
[scenarios.fix-bug.workdir]
repo = "self"
capture = true            # on, with the default limits

# Or, to set limits (all keys optional):
[scenarios.fix-bug.workdir.capture]
max_bytes = 262144        # size of the whole workspace object (default 256 KiB)
max_files = 200           # number of listed changed entries (default 200)
max_file_bytes = 65536    # size of one patch or one content text (default 64 KiB)
exclude = ["node_modules", "dist"]   # extra workspace-relative paths that are never captured
```

- `capture` is `true`, `false` or a table. `true` and a table turn the capture on. Another type, an unknown key or a value out of range is a `ConfigError` (exit code `2`, also with `--dry-run`). One line covers the common case, and the table is only for limits.
- **Default: off.** Reasons: an existing scenario keeps its output shape; the content of the repository goes to LLM Observability only when the config owner asks for it; and a run without capture does no extra git work.
- Ranges: `max_bytes` from 4,096 to 2,000,000; `max_files` from 1 to 10,000; `max_file_bytes` from 1 to `max_bytes`. The parser also refuses a configuration when the object without entries does not fit `max_bytes`. It measures that object with the longest value of each field (`mode`, `status`, `reason`, 20-digit counts) and the configured `limits`, including `exclude`. Reason: the `exclude` list has no length limit, so the 4,096 minimum alone cannot make sure that the object without entries fits. The 2,000,000 maximum keeps at least 3,000,000 of the 5,000,000 event limit for the answer, the tool calls and the input (see the limits section below).
- `exclude` entries are literal paths. An entry excludes that path and all paths below it. Wildcards are not supported, because git pathspec globs and Python globs have different rules, and the two kinds of workspace must exclude the same paths.
- `exclude` validation is new, and it is stricter than the `write` path check, because that check accepts `.`, `./x` and backslashes (observed on 2026-12-07: `_validate_workspace_relative_path`, `src/airedale/config/experiment.py:321-331`, accepts `.`, `./x`, `foo\bar` and `a//b`, because `PurePosixPath` gives `.` no parts and keeps `\` as a normal character). The parser removes one leading `./` and one trailing `/`. Then the entry must be a non-empty relative path with `/` as separator, with no empty, `.` or `..` part, and with no backslash and no NUL character. Otherwise it is a `ConfigError`. For example, `./node_modules/` becomes `node_modules`, and `.`, `./`, `a//b`, `a/./b`, `foo\bar` and `/abs` are refused. Thus git pathspecs and the Python prefix match see the same path on Linux, macOS and Windows.
- `[defaults.workdir]` can hold `capture`. A scenario that sets its own `workdir` replaces the default entirely, as today (observed: `src/airedale/config/experiment.py:546-548`).

### Baseline after setup

The kind of workspace comes from the config, not from the disk: **git mode** when `workdir.repo` is set, **files mode** when it is not. The agent can run `git init` in an empty directory, so a check of the disk is not reliable.

**Git mode.** The recorder:

1. records the absolute git directory of the worktree (`git rev-parse --absolute-git-dir`) and the object directory of the clone (`git rev-parse --git-path objects`), with the clean environment of "Git hardening". It takes the configuration snapshot and creates the private git directory. Later git commands use the private directory and the recorded object directory, so an agent that changes the `.git` file of the worktree cannot redirect the capture;
2. copies the real index of the worktree to a temporary file outside the workspace. The copy keeps the file stat data of the checkout, so git hashes only the files that changed;
3. runs `git add -A -- . <exclusions>` on the copy, then `git write-tree`, with the rules of "Git hardening". The result is the baseline tree id.

The real index, `HEAD` and the files do not change. `git status` shows the setup changes to the agent as uncommitted changes, as today. The new blob and tree objects go into the object store of the cached clone, which is deleted at the end of the matrix (observed: `src/airedale/workdir.py:88-102`). This was observed in a local experiment with git 2.54 on 2026-12-07: after the baseline, `git status --porcelain` still showed ` M a.txt` and `?? setup.txt` from the setup steps, and the later diff did not show them.

**Both modes.** The recorder records the identity of the workspace root (see "Safe reads in the workspace") and runs the baseline part of the copy guard on the `write` targets.

**Files mode.** The recorder walks the directory after the setup steps, with the safe reader. It records, for each path: the kind (file, symbolic link, other), the size and the `sha256` of each regular file. The map stays in memory. The directory holds only the files of the `write` steps, so the map is small.

### Exclusions

The same exclusion set applies in both modes, at the baseline and at the capture. All entries are workspace-relative path prefixes, compared with no difference between upper and lower case. The default file systems of macOS and Windows ignore letter case, so a rule that depends on case is not safe.

1. `.dd-ai-devx-codex-home` and all below it, always. It holds the copy of `auth.json`.
2. `<root>/<name>` for each staged scenario skill, where `<root>` is `.claude/skills` for the Claude engine and `.codex/skills` for the Codex engine. The engine comes from `runner_engine`. The name comes from the same `_derive_skill_name` that staging uses. Pi stages nothing (observed: `AGENTS.md:648`).
3. Each direct child directory of `.claude/skills` or `.codex/skills` that holds the staged marker `.dd-ai-devx-staged` (observed: `src/airedale/skills.py:21-24, 447`). This covers a staged skill that the name rule does not find.
4. The `exclude` entries of the scenario.
5. In files mode only, each directory named `.git` at any depth. In git mode, git never adds `.git`.

The whole `.claude/skills/` and `.codex/skills/` trees are **not** excluded. A cloned repository can ship its own skills there, and an agent change to them is a real change. Staged skill names cannot be the same as repo skill names, because staging raises on a collision (observed: `src/airedale/skills.py:435-443`). The Claude runner already excludes only the staged names from git (observed: `src/airedale/harness/claude.py:269-273`).

Mechanism:

- **Git mode:** each exclusion is a pathspec `:(exclude,icase,literal)<path>` on `git add`. Thus git never reads an excluded file. The listing is also filtered in Python with the same rule. This was observed in the local experiment of 2026-12-07: `:(exclude,icase,literal).DD-ai-devx-codex-home` kept `.dd-ai-devx-codex-home/auth.json` out, and `:(exclude,icase,literal)we[ir]d` kept out only the directory `we[ir]d`, not `wei` or `wer`.
- **Files mode:** the walk does not go into an excluded directory and does not open an excluded file.
- **Copy guard:** a file outside the excluded paths can be a byte-identical copy of a credential, for example `cp $CODEX_HOME/auth.json leak.json` or a hard link. The capture computes the `sha256` of these known credential files, when they exist: `.dd-ai-devx-codex-home/auth.json` in the workspace (read through the safe reader), `<operator CODEX_HOME>/auth.json`, and `<operator pi agent dir>/auth.json`. An entry is a credential copy in each of these cases:
  - its new raw bytes have the same size and the same `sha256` as a credential file;
  - in git mode, its old blob (from the baseline tree) has the same size and `sha256`;
  - its path is the target of a `write` step whose raw bytes matched an operator credential file at the baseline. At the baseline, the recorder checks each `write` target through the safe reader, before `git add`. Reason: git can change line ends when it stores a file (`core.autocrlf`), so a check on the old blob alone can miss a copy that a `write` step with `source` placed. The Codex home copy does not exist yet at the baseline, so only the operator files are used there.

  A credential copy is listed with `text_omitted: "credential_copy"`. It has no patch or content, and its `size`, `sha256` and `binary` are `null` (see the schema notes). The hashes of the credential files are never written to an output, a span, a log or a report. This guard finds only exact copies. It is not a secret scanner.

### Safe reads in the workspace

A process of the agent can still run during the capture (see "Agent processes that continue after the run"). It can replace a directory with a symbolic link, a Windows junction or another directory, between two system calls of the capture. A check of a path followed by an open of the same path does not protect against this. This was reproduced on macOS on 2026-12-07: a parent directory was replaced between `lstat` and `os.open(..., O_NOFOLLOW)`, and the open read a file outside the workspace. `O_NOFOLLOW` protects only the last part of a path. Also, native Windows Python has no `O_NOFOLLOW` ([Python `os` documentation](https://docs.python.org/3/library/os.html): the flag exists only where the platform has it). Thus each read that Airedale makes in the workspace goes through one reader with these rules:

- **Scope.** The files-mode walks (baseline and capture) and each direct read in git mode (size, `sha256`, the binary rule, the copy guard and the blob check below) use the reader. Git reads the workspace itself during `git add`. The blob check (below) makes sure that no patch shows bytes that the reader did not read in the workspace.
- **Root identity.** At the baseline, before the agent starts, the reader opens the workspace root and records its identity:
  - On POSIX: `st_dev` and `st_ino` of the root descriptor.
  - On Windows: the final path of the root handle (see "Place" below) **and** the file identity of the handle, `VolumeSerialNumber` and the 128-bit `FileId` from `GetFileInformationByHandleEx` with `FileIdInfo` ([FILE_ID_INFO](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_info)). The final path alone is not enough: a root that is moved and replaced by a new directory at the same place has the same final path. The 128-bit identity is used, not the 64-bit `nFileIndexHigh` and `nFileIndexLow` of `GetFileInformationByHandle`, because Microsoft documents that the 64-bit index is not unique on ReFS ([BY_HANDLE_FILE_INFORMATION](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/ns-fileapi-by_handle_file_information)).
  - The reader keeps the root descriptor or handle open from the baseline to the end of the capture. Thus the file system cannot give the identity of the root to a new directory during the run (Microsoft documents that file systems can reuse identities). On Windows, the handle uses the full share mode (see "Open" below), so it locks nothing.

  At the capture, the reader opens the root again by its path and compares the new open with the recorded identity: `(st_dev, st_ino)` on POSIX, and both the final path and `(VolumeSerialNumber, FileId)` on Windows. When one value is different, the capture is `status: "error"`, `reason: "changed_during_capture"`, and it reads nothing.

**POSIX (Linux and macOS).** The reader opens one path part at a time, from the root descriptor. It never opens a full path:

- **Directories.** A directory is opened with `os.open(name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC, dir_fd=<parent>)` and listed with `os.scandir(<descriptor>)`.
- **Files.** A file is opened with `os.open(name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, dir_fd=<parent>)`. `O_NONBLOCK` makes the open of a FIFO return at once.
- **Identity of each opened part.** Before each open, the reader calls `os.stat(name, dir_fd=<parent>, follow_symlinks=False)`. After the open, it calls `os.fstat` on the new descriptor. The kind and the pair `(st_dev, st_ino)` must be the same in both results, and a file must be a regular file. Otherwise the part is refused.
- **One file system.** The walk does not go into a directory whose `st_dev` is not the `st_dev` of the root, as `find -xdev` does. A mount in the workspace (for example a FUSE mount that the agent makes) can show files that are not in the workspace directory.
- **Why this is safe.** Each case has one result:
  - **A link at the `stat`.** The `stat` (with `follow_symlinks=False`) gives a link. The reader lists it as `kind: "symlink"` and never opens or enters it.
  - **A link put in between the `stat` and the open.** `O_NOFOLLOW` makes the open fail (`ENOTDIR` for a directory, `ELOOP` for a file).
  - **Another real directory put in between the `stat` and the open.** The `(st_dev, st_ino)` of the `fstat` is not the one of the `stat`, so the part is refused.
  - **Any replacement after the open.** A descriptor stays bound to the directory that it opened. A later rename or replacement of that directory, or of its parents, does not change what the reader reads through it.
- **Platform check.** The reader needs `os.open in os.supports_dir_fd`, `os.stat in os.supports_dir_fd`, `os.scandir in os.supports_fd`, `os.O_DIRECTORY` and `os.O_NOFOLLOW`. `open_private_report` checks the same `dir_fd` support (observed: `src/airedale/private_report.py`, `_OPEN_TAKES_DIR_FD`). When one of them is missing, the capture is `status: "error"`, `reason: "unsafe_platform"`, and it reads nothing. The reader never replaces a missing flag with `0`.
- **Observed.** This was observed with Python 3.14 on macOS on 2026-12-07:
  - All 5 capabilities above are present.
  - A directory replaced by a symbolic link before its open is refused (`ENOTDIR`).
  - A directory replaced after its open is still read through the descriptor, with the inside content.
  - A directory replaced by another real directory between `stat` and open is found by the identity check.
  - A file replaced by a link is refused (`ELOOP`).
  - A FIFO opens without blocking and is not a regular file.
- **Boundary of the reader.** The reader does not decide where a directory came from. A real directory that a process moves into the workspace before the `stat` of its name is a directory of the workspace at that time. Its `stat` and its `fstat` give the same identity, and the reader reads it as workspace content. This was observed on macOS on 2026-12-07: an outside directory renamed into the workspace before the `stat` was read with its marker file. This is not an escape through a link. It is the same as a process that copies or moves files into the workspace, and the agent can do that with its own tools. The design already treats such files as agent content (see "Hard link to a file outside the workspace"). To move a directory in, the process must already be allowed to rename that directory.

**Windows.** The reader uses `ctypes` and documented Windows API functions. It opens each path that it needs by full path, and then it checks the handle, not the path:

- **Open.** Each `CreateFileW` call of the reader uses the flags `FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS`, for every kind of entry, with the access `GENERIC_READ` and the share mode `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE` ([CreateFileW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew)). Reason for both flags on every open: a directory, a directory junction and a directory symbolic link open only with `FILE_FLAG_BACKUP_SEMANTICS`, and an entry can change kind between the listing and the open. The flag also works for regular files. Airedale never enables `SeBackupPrivilege`, so the flag does not bypass access checks. Paths use the `\\?\` prefix, so that long paths work. The share mode does not lock anything, so the agent processes are not changed.
- **Kind.** `GetFileInformationByHandleEx` with `FileAttributeTagInfo` gives the attributes. A handle with `FILE_ATTRIBUTE_REPARSE_POINT` (a symbolic link, a junction or another reparse point) is never read and never entered. It is listed as `kind: "symlink"` for the tags `IO_REPARSE_TAG_SYMLINK` and `IO_REPARSE_TAG_MOUNT_POINT`, and as `kind: "other"` for any other tag.
- **Place.** `GetFinalPathNameByHandleW` with `FILE_NAME_NORMALIZED | VOLUME_NAME_DOS` gives the real path of the object that the handle opened, after all links and junctions on the way ([GetFinalPathNameByHandleW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getfinalpathnamebyhandlew)). It must be equal to the final path of the root, plus `\`, plus the relative path. The comparison ignores letter case, as NTFS does. Any other result refuses the handle, and a refused handle is never read. The check is necessary, because `FILE_FLAG_OPEN_REPARSE_POINT` applies only to the last part of a path: a junction in a parent directory is still followed ([Creating symbolic links](https://learn.microsoft.com/en-us/windows/win32/fileio/creating-symbolic-links)). Thus a parent replaced by a junction makes the final path point outside the workspace, and the handle is refused.
- **Read.** The bytes are read through the checked handle (`msvcrt.open_osfhandle`), never through a second open.
- **Listing.** A directory is listed with `os.scandir(<path>)`. Each entry is opened and checked as above before it is listed. The attributes that the listing gives for an entry play the part of the POSIX `stat`: when the opened handle has another kind (for example a directory that is a junction at the open), the entry is refused, with `changed_during_capture`. An entry that is already a junction or a link in the listing is listed as `kind: "symlink"` and never entered. Thus a name that comes from a directory swapped in during the listing never reaches the output. The boundary is the same as on POSIX: a junction or a link is never followed, and a real directory that is in the workspace when its handle is opened is workspace content, also when a process moved it there.
- **Platform check.** When a Windows function is missing, when `FileIdInfo` is not supported by the file system of the workspace, or when a call fails in a way the reader does not know, the capture is `status: "error"`, `reason: "unsafe_platform"`.
- **Tests on all platforms.** The calls go through a small Windows API object. Tests on every platform replace it with a fake, as `tests/test_windows_job.py` does for `src/airedale/harness/windows_job.py` (observed: `FakeKernel32`, `tests/test_windows_job.py:29`). The real behavior is tested on the `test-windows (py3.13)` job.

**Results of a refused part.**

- **Files mode.** A refused entry is not listed and is counted in `omitted_files`. The capture is `status: "partial"`, `reason: "changed_during_capture"`.
- **Git mode, parent part refused.** When a parent part of a listed path cannot be opened as a safe directory, the entry is not listed, because git may have read its name through a link. It is counted in `omitted_files`, with `status: "partial"`, `reason: "changed_during_capture"`.
- **Git mode, last part does not match.** When the last part opens safely but its kind is not the kind that git reports, the entry is listed with `text_omitted: "changed_during_capture"`, and `size`, `sha256` and `binary` are `null`.

**Blob check (git mode).** Before each patch call for a new side (`added`, `modified`, `type_changed`), the capture reads the whole file through the reader. It computes its blob id with `git hash-object --stdin --path=<path>` on those bytes, with the rules of "Git hardening". `--path` applies the line-end rules of the path, and the private configuration defines no filter. This was observed with git 2.54 on 2026-12-07: with `core.autocrlf=true` and a CRLF file, `git hash-object --stdin --path=<path>` gave the blob id that `git add` stored, and the same call without `--path` gave another id. The patch call runs only when this id is equal to the new blob id of the `--raw` record. Otherwise the entry gets `text_omitted: "changed_during_capture"`, and the capture is `status: "partial"`, `reason: "changed_during_capture"`. Thus each new side of a patch shows bytes that the reader read in the workspace. The old side of a patch comes from the baseline tree, which was recorded before the agent started.

### Git hardening

The capture runs git in a workspace where an agent process can still write. The repository configuration of the clone (`.git/config`), its hooks and `.gitattributes` can define commands that `git add`, `git write-tree` and `git hash-object` run: filter drivers (`clean`, `process`), `core.fsmonitor` and hooks such as `post-index-change`. A rule that lists the filter drivers, overrides them and checks the overrides has a race: a process can add a new driver and a matching `.gitattributes` line after the check and before the command (a review thread on [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88) found it). So the capture commands never read the repository configuration. Each git command of the baseline and of the capture runs with these rules:

- **Private git directory.** At the baseline, before the agent starts, the recorder creates a private git directory for the capture: `HEAD`, empty `refs/`, `objects/` and `hooks/` directories, a `config` file and an empty global configuration file. It does not run `git init`, because `git init` copies the template directory of the user configuration, which can hold hooks. The directory is in a new directory with mode `0700` under the user cache directory of Airedale: `$XDG_CACHE_HOME/airedale` or `~/.cache/airedale` on Linux, `~/Library/Caches/airedale` on macOS, `%LOCALAPPDATA%\airedale` on Windows. It is not in the system temporary directory. Reason: the clone and the workspace are in the system temporary directory, and a writable Codex sandbox lets the agent write there and in the workspace, but not in the user cache directory (inference from the README text of [DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87) at `204343e`). The recorder deletes the private directory when it ends. When it cannot create it, the capture is `status: "error"`, `reason: "baseline_failed"`.
- **Configuration snapshot.** At the baseline, before the agent starts, the recorder reads the effective values of a fixed list of keys from the worktree, with the clean environment. The keys are `core.autocrlf`, `core.eol`, `core.safecrlf`, `core.filemode`, `core.symlinks`, `core.ignorecase`, `core.precomposeunicode`, `core.excludesFile`, `core.repositoryformatversion` and `extensions.objectFormat`. It writes only these keys into the private `config`, plus four fixed keys: `core.fsmonitor=false`, `core.hooksPath=<the empty private hooks directory>`, `gc.auto=0` and `advice.addEmbeddedRepo=false`. Thus the line-end and file-system rules of the checkout stay the same, and no filter driver, diff driver, hook, `fsmonitor` command or `include` can be defined. The agent did not run yet when the snapshot is taken.
- **Clean environment.** The capture removes every inherited variable whose name starts with `GIT_` (for example `GIT_DIR`, `GIT_INDEX_FILE`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, `GIT_EXTERNAL_DIFF`, `GIT_OBJECT_DIRECTORY`). Then it sets only its own:
  - `GIT_DIR=<private git directory>` and `GIT_WORK_TREE=<workspace root>`;
  - `GIT_INDEX_FILE=<index copy>`;
  - `GIT_OBJECT_DIRECTORY=<object directory of the clone>`, recorded at the baseline with `git rev-parse --git-path objects`, so that the baseline tree and the new blobs stay in the clone, which the cache cleanup deletes;
  - `GIT_CONFIG_GLOBAL=<empty private global file>` and `GIT_CONFIG_NOSYSTEM=1`, so that the user and system files are not read at the capture (their line-end values are in the snapshot);
  - `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0`.

  Each command also gets `--no-pager`. Thus the repository configuration, the hooks and the `info/` directory of the clone are never read by a capture command. An agent can change them, and nothing runs.
- **Check of the configuration (fail closed).** Before each `git add`, `git write-tree` and `git hash-object`, the capture runs `git config --list --show-scope -z` with the same environment. It continues only when the result is exactly the snapshot: the same keys and values, all in the `local` scope. Otherwise it runs no command, and the capture is `status: "error"`, `reason: "git_unsafe"`. Reason: a wrapper around git can drop or add environment variables. This was observed on 2026-12-07: the sandbox shim of `git` on the planner machine dropped all `GIT_CONFIG_*` variables. A git older than 2.32 does not know `GIT_CONFIG_GLOBAL` ([2.32.0 release notes](https://github.com/git/git/blob/master/Documentation/RelNotes/2.32.0.adoc)), so it reads the user file, and the check fails too.
- **Observed.** This was observed with the git 2.54 binary of the Apple command line tools on 2026-12-07:
  - **Agent changes.** After the baseline, the test set a `filter.evil.clean` and a `filter.evil.process` command in the configuration of the clone, a `post-index-change` hook in its hooks directory, and `* filter=evil` in `.gitattributes`.
  - **Result with the private directory.** None of the three commands ran during `git add`, `git write-tree` and `git hash-object`. The listing, the patch and the `hash-object --stdin --path` id were correct, and `git config --list --show-scope` showed only the snapshot.
  - **Control.** A normal `git add` in the same worktree ran the planted `process` filter.
- **Diff options.** `--no-ext-diff`, `--no-textconv` and `--no-renames` on each diff command.
- **Pathspecs.** `git add -A -- . <exclusions>`: the positive pathspec `.` always comes first, then each exclusion as `:(exclude,icase,literal)<path>`. The command runs in the workspace root. A per-file patch call uses `:(literal)<path>`, so no character of a path is read as a glob. The `info/exclude` file of the clone is not read, so the harness entries that the runners add there do not apply. The exclusion pathspecs cover them (see "Exclusions").

### Capture and output schema

**Git mode.** The capture runs these steps:

1. It copies the baseline index to a second temporary file, and runs `git add -A --ignore-errors` on it (see "Git hardening").
2. **Listing.** It runs `git diff-index --cached --raw -z <baseline tree>` and reads the output as a stream. Each record gives the status, the old and new modes and the path. The status gives `change`. The mode gives `kind` (`120000` is a symbolic link, `160000` is a git link). The Python exclusion filter and the path check run on each record. The capture keeps the first `max_files` entries in path order and only counts the rest. Thus a large listing cannot use memory or fail the capture.
3. **Facts for each kept regular file.** `size` and `sha256` come from the file in the workspace, read through the safe reader (see "Safe reads in the workspace"). The binary rule (see "Limits, binary files and truncation") reads the first 8,000 bytes of the new file, or of the old blob for a deleted file (`git cat-file blob`, which applies filters only with `--filters` or `--textconv`, per the git documentation). The copy guard runs here on both sides, before any patch request.
4. **Texts.** In path order, for each kept regular file that is not binary, not a credential copy and not stopped by a read bound, the capture first runs the blob check for a new side (see "Safe reads in the workspace"), then **one patch call for that path only** (`git diff-index --cached -p <baseline tree> -- ':(literal)<path>'`). Without the tree, `git diff-index` prints its usage text (observed with git 2.54). It reads at most `max_file_bytes + 1` bytes. When the output is longer, it stops that call, and only that file gets `text_omitted: "too_large"`. All output of a call belongs to its one path, so a type change, which git writes as two `diff --git` blocks for one path, is one patch (observed on 2026-12-07 with git 2.54: a symbolic link replaced by a file gave `deleted file mode 120000`, then `new file mode 100644`, in one call). When git writes `Binary files ... differ`, the entry gets `binary: true` and `text_omitted: "binary"`.

Thus the git status of a path is its `change`, its diff is its `patch`, and untracked files that git does not ignore are `added` entries with a full patch.

**Files mode.** The capture walks the directory again with the safe reader (see "Safe reads in the workspace"). It does not follow links or junctions, and it reads only regular files. It compares the result with the baseline map. A file is `modified` when its kind, size or `sha256` is different. For a file above the hash limit (see the schema notes), the size and the modification time are compared instead. Each added or modified text file that fits the limits gets its full `content`. A deleted file has no content.

**Output.** On success, `output["workspace"]` holds this object. The same object goes into the private report of a failed run.

```json
{
  "schema_version": 1,
  "mode": "git",
  "status": "ok",
  "reason": null,
  "truncated": false,
  "total_files": 4,
  "omitted_files": 0,
  "limits": {"max_bytes": 262144, "max_files": 200, "max_file_bytes": 65536, "exclude": []},
  "files": [
    {"path": "assets/logo.png", "change": "added", "kind": "file", "size": 5120, "sha256": "…", "binary": true,
     "text_omitted": "binary"},
    {"path": "leak.json", "change": "added", "kind": "file", "size": null, "sha256": null, "binary": null,
     "text_omitted": "credential_copy"},
    {"path": "old.txt", "change": "deleted", "kind": "file", "size": null, "sha256": null, "binary": false,
     "patch": "diff --git a/old.txt b/old.txt\ndeleted file mode 100644\n…"},
    {"path": "src/app.py", "change": "modified", "kind": "file", "size": 1234, "sha256": "…", "binary": false,
     "patch": "diff --git a/src/app.py b/src/app.py\n…"}
  ]
}
```

- `mode`: `git` or `files`. In files mode, an entry has `content` (the full text) instead of `patch`.
- `status`: `ok`; `partial`; or `error` (no `files`). `reason` is `null` for `ok`. For `partial` it is `unreadable_paths` (git reported an error for some paths with `--ignore-errors`, or the walk could not read a path), `changed_during_capture` (the safe reader refused a part, or the blob check failed) or `timeout` (the time limit came during the text step). For `error` it is `baseline_failed`, `git_unsafe`, `git_failed`, `unsafe_platform`, `changed_during_capture` (the root identity changed), `timeout` or `internal_error`. When there is more than one cause, the first one found is used. The reasons are fixed codes. Raw git stderr and raw exception text are never used.
- `change`: `added`, `modified`, `deleted` or `type_changed`. `kind`: `file`, `symlink`, `submodule` (git link) or `other`.
- `size` and `sha256` are set only for a regular file that exists after the run and is not a credential copy. Otherwise they are `null`. `sha256` is also `null` for a file above a fixed 64 MiB hash limit, so that one large file cannot use the capture time.
- `binary` is set for a regular file: from the new content, or from the old content for a deleted file in git mode. It is `null` for a credential copy, for another kind, and for a deleted file in files mode.
- **Credential copy.** An entry with `text_omitted: "credential_copy"` has values only in `path`, `change`, `kind` and `text_omitted`. Its `size`, `sha256` and `binary` are `null`, and no patch call runs for it. Thus no value that comes from the credential goes to the output or the report.
- `text_omitted` is set when an entry has no text. The values are `binary`, `not_utf8`, `too_large`, `budget`, `timeout`, `credential_copy`, `changed_during_capture`, `deleted` (files mode) and `not_a_file`. Symbolic links never get text, in both modes. Thus a link target is not followed, and git mode does not differ from files mode.
- `total_files` counts the changed entries after exclusions. `omitted_files` counts the entries that are not in `files`.
- A path that is not valid UTF-8 (Unicode text encoding) is not listed, and is counted in `omitted_files`. A changed text that is not valid `UTF-8` gets `text_omitted: "not_utf8"`. JSON cannot hold raw bytes, and a lossy name can mislead.

**Span metadata.** When capture is on and LLM Observability is enabled, `_task_body` annotates the active experiment span with `metadata.workspace_capture`. On success and on failure, it holds only fixed codes and numbers: `mode`, `status`, `reason`, `truncated`, `total_files`, `omitted_files`, `run_failed`, and, after a failure, `report` (`written`, `not_written` when the file could not be written, or `none` when the capture has no entries). ddtrace adds metadata to the metadata that is already on the span, and does not replace it (observed: `ddtrace/llmobs/_utils.py:801-805` at v4.17.2). This gives one field to filter runs by capture status, whether the run failed or not.

### Limits, binary files and truncation

- **Measure.** `max_bytes` and `max_file_bytes` count the characters of `json.dumps(value, ensure_ascii=True)`. ddtrace measures the event size the same way (`len(safe_json(event))`, with `ensure_ascii=True`; observed: `ddtrace/llmobs/_writer.py:1204-1218`, `ddtrace/llmobs/_utils.py:331-343` at v4.17.2). Experiment spans store the output as a structured value, not as a second JSON string (observed: `ddtrace/llmobs/_llmobs.py:3401-3402, 3536-3546`).
- **Why the limits are small.** ddtrace replaces both input and output of a span event with a "dropped" text when the event reaches 5,000,000 bytes (observed: `ddtrace/internal/evp_proxy/constants.py`, `DEFAULT_EVP_EVENT_SIZE_LIMIT = 5_000_000`; `_truncate_span_event` in `ddtrace/llmobs/_writer.py:1235-1240`). The answer and the tool calls share that event, and tool call results have no limit today (observed: `src/airedale/harness/base.py:108-116`). The default of 262,144 is about 5% of the limit. The evaluators get the output in process, so a dropped span output does not change the score.
- **Binary rule.** A file is binary when its first 8,000 bytes hold a NUL byte. This is the default rule of git (observed: `buffer_is_binary`, `xdiff-interface.c:194-200` in [git v2.43.0](https://github.com/git/git/blob/v2.43.0/xdiff-interface.c)). Both modes use it. In git mode, a file is also binary when its patch call gives `Binary files ... differ` (for example from a `-diff` attribute). A binary file is listed with `size`, `sha256` and `binary: true`, and never gets text.
- **Read bounds.** The encoded length of a text is never smaller than its byte length (JSON escapes only add characters), so these bounds never skip a text that fits:
  - Files mode reads a file for text only when its byte size is at or below `max_file_bytes`.
  - Git mode skips the patch call of an `added` file whose new size is above `max_file_bytes`, and of a `deleted` file whose old blob size is above it, with `text_omitted: "too_large"`. The patch of an added or deleted file holds the whole file, so its size is a lower bound of the patch size.
  - Git mode does not skip a `modified` or `type_changed` file because of `max_file_bytes`. Its patch can be small even when the file is large: a one-line fix in a 100 KiB file gives a patch of a few hundred bytes. The read cap of `max_file_bytes + 1` bytes on its patch call bounds the patch.
  - The blob check reads the whole new file. So a `modified` or `type_changed` file above the 64 MiB hash limit gets `text_omitted: "too_large"` with no patch call. Its new bytes cannot be checked within the capture time.
- **Fill order.** The capture sorts entries by path (byte order of the `UTF-8` path). Then:
  1. it adds the object without entries. While it fills, it measures the object as if `status`, `reason` and each `text_omitted` had their longest possible values, and as if the counts had 20 digits. Thus a later change, for example a time limit that turns `ok` into `partial` and `budget` into `timeout`, can never make the object longer than `max_bytes`. The real values are written at the end;
  2. it adds listing entries without text, up to `max_files`, while the total stays at or below `max_bytes`. The remaining entries go into `omitted_files`;
  3. in path order, it gets each eligible text and adds it when its encoded length is at or below `max_file_bytes` and it fits the remaining budget. A text that does not fit gets `text_omitted: "too_large"` or `"budget"`, and the capture continues with the next file. When the remaining budget cannot hold even an empty text field, the capture stops the text step, and each remaining file gets `text_omitted: "budget"` with no git call.

  Names come before texts, so each listed change has at least its name. Texts are complete or absent, never cut: a cut patch cannot be applied and can mislead a judge about the end of a file. `truncated` is `true` when a limit removed an entry or a text. A large total of patches fills the budget and sets `truncated`; it never makes the capture fail.
- **Capture time.** The whole capture (baseline excluded) has a fixed 60-second limit. When the limit comes during the listing, Airedale stops its git processes and the walk, and the capture is `status: "error"`, `reason: "timeout"`. When the limit comes during the text step, the listing stays, each file without text gets `text_omitted: "timeout"`, and the capture is `status: "partial"`, `reason: "timeout"`. The text step makes up to two git calls for each file (the blob check and the patch), at most `2 × max_files` calls, so it is the step that can be slow on a repository with a large index. The limit is fixed and not a setting: with the file limits, a capture that needs more time is far beyond what the output can hold. The capture time is not part of the run limit (`timeout_seconds`, `--run-timeout`). That limit is for the agent run.

### Success, error, timeout and cancellation paths

| Run outcome | Capture | Where the capture goes | Run result |
|---|---|---|---|
| Success | Yes | `output["workspace"]` and the metadata summary | Same answer, usage and tool calls. A capture failure gives `status: "error"` and never fails the run. |
| Runner error (`Exception`) | Yes | Private report and metadata summary | The same error object is raised again. `experiment_task` makes it safe as today. Row output stays `None`. |
| Timeout (`RunTimeoutError`) | Yes, after the runner has stopped | Private report and metadata summary | The same `RunTimeoutError`, with the same text. `elapsed` is measured before the capture. |
| Cancellation, `KeyboardInterrupt`, `SystemExit` | No | Nothing | The same exception continues. |

- **Why not in the output for a failed run.** To return an output for a failed run, the task must not raise. Then the row has no error, and the summary, the score gate and `--fail-fast` change (observed: `AGENTS.md:692-694`). The span metadata of a failed run must not hold raw text (see Constraints).
- **Private report.** The report is `workspace-run-<time>-<id>.json` (mode `0600`). It is written only when the capture has at least one entry, as the pi report is written only when it has something to say (observed: `AGENTS.md:763`). It is created through `open_private_report`, with the same directory rules as the pi and Claude reports (`$AIREDALE_OUTPUT_DIR`, else `airedale-<uid>` in the system temporary directory). Airedale logs one fixed line with the file path. On Windows, or when the directory is refused, no file is written, and Airedale logs a fixed warning. The capture is then discarded.
- **Why no capture on cancellation.** The matrix discards partial results after an interrupt (observed: `src/airedale/experiment.py:316-318`). A capture would also delay the shutdown by up to 60 seconds, and the cell cleanup grace is 30 seconds (observed: `src/airedale/experiment.py:97`). A cancellation during the capture stops the git processes and continues.
- **Error object.** The capture runs outside any `except` block. Thus no capture exception becomes the `__context__` of the run error, in the same way as in `experiment_task` (observed: `src/airedale/experiment.py:388-399`).
- **Baseline failure.** The run continues, and the capture is `status: "error"`, `reason: "baseline_failed"`. The capture is evidence about the run, and a fault in the evidence collector must not cost a full agent run.

### Workspace retention

Retention of whole workspaces (`--keep-workdirs` or a config key) is **not in scope**. [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36) already proposes `--keep-workdirs` together with `--out DIR`. Retention changes the cleanup contract of `WorkspaceManager`: `aclose()` deletes the whole cache root (observed: `src/airedale/workdir.py:88-102`), so a kept worktree must move out of the cache or stop the cleanup. The bounded capture covers the inspection need of this issue.

## Edge cases and invariants

### Invariants

- No path under an exclusion is listed, read for content, or put into a patch, in both modes. The only exception is the copy guard, which hashes the known `auth.json` files and never writes the hash.
- No value that comes from a credential copy (content, patch, size, `sha256` or binary flag) goes to the output or the report.
- The baseline and the capture do not change `HEAD`, the real index, `info/exclude` or the files of the workspace.
- The capture does not change the run outcome. A success stays a success. A failure raises the same error object with the same text.
- Without capture configuration, the output has the same four keys, and the spans and logs do not change.
- The `json.dumps(workspace, ensure_ascii=True)` length is never above `max_bytes`.
- The size of the patches never makes the capture fail. It only sets `truncated` and `text_omitted`.
- No command from the repository or agent git configuration runs during the capture: the capture commands read only the private configuration snapshot, which defines no filter, diff driver, hook or `fsmonitor` command. No `git add`, `git write-tree` or `git hash-object` runs when the check of the configuration fails.
- Each read that Airedale makes in the workspace goes through the safe reader. No link or junction is followed, and no path part that was replaced between its check and its open is read, on POSIX and on Windows. Thus no byte and no name from outside the workspace directory reaches the output or the report through a swap. Content that is in the workspace when the reader gets to it is workspace content (see "Boundary of the reader").
- The new side of each patch has the blob id of bytes that the safe reader read in the workspace. The old side comes from the baseline tree.
- No inherited `GIT_*` variable reaches a git command of the capture.
- No raw git stderr and no raw exception text goes to the output, the metadata or a log. The log lines use fixed text and `exception_summary`.
- The content of a failed run goes only to the private report.

### Edge cases

- **Agent commits, resets or switches branches.** The capture compares the final files with the baseline tree, so committed changes are captured as file changes. The commit history is not captured. A change that the agent puts in `git stash` is not in the files, so it is not captured.
- **Agent changes `.gitignore`.** Git ignore rules are read at the capture. A file that a new rule hides is not captured. The `.gitignore` change itself is captured.
- **Agent breaks the clone** (deletes the object directory of the clone, for example). Git fails, and the capture is `status: "error"`, `reason: "git_failed"`. The run result does not change. A change to the `.git` file or to the git directory of the worktree has no effect, because the capture uses the private git directory and the recorded object directory.
- **Nested repository.** A nested repository with a commit is one `submodule` entry with no text. A nested repository with no commit makes `git add` report an error for that path. With `--ignore-errors`, git adds the other paths, and the capture is `partial`. This was observed in the local experiment of 2026-12-07 (exit code 1, other paths staged).
- **Type change** (for example a symbolic link replaced by a file). The entry is `type_changed`. Its one patch call returns two `diff --git` blocks, and both go into its `patch`.
- **Large file with a small change.** A `modified` file is not skipped because of `max_file_bytes`. A one-line fix in a 100 KiB file gets its patch under the default limits. Above the 64 MiB hash limit, the file gets `too_large`, because its new bytes cannot be checked.
- **Mode change only** (for example `chmod +x`). Git mode lists `modified` with a mode-only patch. Files mode does not compare modes, so it does not list the file.
- **FIFO, socket or device file.** Files mode lists it as `kind: "other"` and never reads it. A FIFO swapped in between `stat` and open does not block the open (`O_NONBLOCK`), and the identity check refuses it. Git mode does not add such files, so it does not list them (observed for a FIFO in the local experiment of 2026-12-07).
- **Repository with a clean filter** (for example Git LFS). The capture turns filters off. A file that the run touches is hashed without its filter, so it can show as `modified` with its raw content. A file that the run does not touch keeps its index entry and does not show.
- **Symbolic link or junction.** It is never followed or entered, on POSIX and on Windows. It is listed as `kind: "symlink"` with no text.
- **Directory replaced during the capture** (a link, a junction or another directory, at any depth, also a parent). The results are these:
  - **A link or a junction that is there when the reader gets to the name.** It is listed as `kind: "symlink"` and never followed.
  - **A link put in between the `stat` and the open (POSIX).** `O_NOFOLLOW` refuses it.
  - **Another real directory put in between the `stat` and the open (POSIX).** The identity check refuses it.
  - **A parent replaced by a junction (Windows).** The final-path check refuses it.
  - **Any replacement after the open (POSIX).** It changes nothing, because the reader reads through the descriptor.

  A refused entry is not listed or gets `changed_during_capture`, and the capture is `partial`. A real directory that was moved into the workspace before the reader got to it is workspace content (see "Boundary of the reader").
- **Workspace root replaced or moved.** The root identity check at the capture gives `status: "error"`, `reason: "changed_during_capture"`. On Windows, a new directory at the same path has the same final path, and the file identity finds it.
- **Agent deletes the workspace root on Windows.** The root handle of the reader is open with `FILE_SHARE_DELETE`, so the delete is allowed. Windows can keep the name until the handle closes at the end of the capture. At the capture, the new open of the root then fails or finds another identity, and both give `status: "error"`, `reason: "changed_during_capture"`.
- **Mount in the workspace** (POSIX). The walk does not enter it, and a git-mode entry below it is refused.
- **Hard link to a file outside the workspace.** The agent made it, so it is a file of the workspace, as a copy is. It is captured as agent content. Only the copy guard checks it. The same limit applies to a copy.
- **Hard link or copy of `auth.json`,** also a copy with other line ends that a `write` step placed. The copy guard removes the text.
- **Large generated trees** (for example `node_modules` in files mode). Entries after `max_files` are counted in `omitted_files`. The `exclude` setting removes such trees.
- **Agent processes that continue after the run** (for example a background command). They can change files during the capture. The result can then mix two states. The safe reader and the blob check keep each read and each patch inside the workspace, and a change seen during the capture gives `partial`. Pi stops its process group (observed: `AGENTS.md:385-386`). Airedale has no process-group code for Claude or Codex (observed: no `killpg`, `start_new_session` or `terminate` in `src/airedale/harness/claude.py` and `codex.py`), so their tool children can continue (inference).
- **Concurrent runs on one clone.** Each run uses its own index copies and only adds objects to the shared object store, which git does safely (inference). The capture does not take the clone lock, so `--jobs` runs do not wait on each other.

## Alternatives considered

- **Temporary commit as git baseline.** Rejected. The agent would see an extra commit in `git log`, and the setup changes would stop showing as uncommitted changes. A commit also runs the commit hooks and the signing configuration of the repository (for example `commit.gpgSign`).
- **`git stash create` as git baseline.** Rejected. It does not include untracked files, so a file from a `write` step would be missing from the baseline.
- **Diff against `ref`.** Rejected. The setup steps would show as agent changes.
- **Python walk in git mode.** Rejected. It would not apply the git ignore rules, so it would walk build and dependency trees. It would also need its own diff code.
- **A private git repository for files mode.** Rejected. Empty-directory runs do not need git today, and this would add that need. Git ignore rules would also apply to a workspace that has no repository.
- **Capture in span metadata only.** Rejected. The evaluators get only `output_data`, so the future judge input of [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38) could not read it.
- **An output for failed runs** (catch the error and return a dictionary). Rejected. It changes failure behavior: the row error, the summary, the score gate and `--fail-fast`.
- **Full capture in span metadata for failed runs.** Rejected. It breaks the rule that keeps the raw text of a failed run out of LLM Observability.
- **A local artifact file for every run instead of the output.** Rejected. Local export belongs to [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36), and LLM Observability readers and evaluators need the capture in the output.
- **Exclude all of `.claude/skills/` and `.codex/skills/`.** Rejected. It hides agent changes to skills that the repository ships. The only harness content there is the staged skills, which are excluded by name and by marker.
- **Exclusion through git `info/exclude` only.** Rejected. It has no effect in files mode, and the harness writes it during the run.
- **Glob patterns in `exclude`.** Rejected. Git pathspec globs and Python globs have different rules, so the two modes would exclude different paths.
- **Capture on by default.** Rejected. It changes the output of all scenarios, sends repository content to LLM Observability without a request, and adds git work to every run.
- **Cut texts that are too large.** Rejected. A cut patch cannot be applied and can mislead a judge.
- **One patch call for all paths.** Rejected. A type change gives two `diff --git` blocks for one path, so a split by header gives patches to the wrong files. One large output would also need a cap that fails the whole capture instead of filling the budget.
- **Skip a modified file when its old and new sizes together are above `max_file_bytes`.** Rejected. With the default limit, it skips a one-line fix in each file above 32 KiB. In Airedale itself, six Python modules are above 32 KiB (observed on `025265f`; for example `src/airedale/harness/pi.py` has 105,547 bytes).
- **`--numstat` for the binary flag.** Rejected. It computes the diff of every changed file, also of large files that get no text. One fixed NUL rule, with the git `Binary files ... differ` answer added, costs at most 8,000 bytes of reading for each listed file.
- **List the filter drivers, override them and check the overrides.** Rejected. A process can add a new driver and a matching `.gitattributes` line between the check and the command, and the new filter then runs.
- **Overrides through `-c`.** Rejected. `-c` splits at the first `=`, and a driver name can hold `=`.
- **The private git directory in the system temporary directory.** Rejected. A writable Codex sandbox lets the agent write there, so it could change the private configuration during the capture.
- **`git init` for the private git directory.** Rejected. It copies the template directory of the user configuration, which can hold hooks.
- **A configuration without a check.** Rejected. A wrapper around git can drop `GIT_CONFIG_GLOBAL` or `GIT_CONFIG_NOSYSTEM` (the shim on the planner machine dropped all `GIT_CONFIG_*` variables), and git would then read the user and system files.
- **The `write` path check for `exclude`.** Rejected. It accepts `.` (the whole workspace), `./x`, `a//b` and backslashes, so git and Python could read the same entry in different ways.
- **`lstat`, then `os.open(<full path>, O_NOFOLLOW)`.** Rejected. A parent replaced between the two calls makes the open read outside the workspace (reproduced on macOS on 2026-12-07).
- **Use `0` for a missing `O_NOFOLLOW` on Windows.** Rejected. It removes the protection without a sign.
- **A `realpath` check of the path before the open.** Rejected. The path can change between the check and the open. The Windows reader checks the handle after the open instead.
- **Lock the parent directories on Windows with a handle without `FILE_SHARE_DELETE`.** Rejected. The rename rules of Windows for directories with open handles are not a documented guarantee, and the lock would also change what the agent processes can do.
- **Relative opens with `NtCreateFile` on Windows.** Rejected. It needs the native NT API (`NtCreateFile`, `OBJECT_ATTRIBUTES`) through `ctypes`, which is more code to keep correct. The final-path check uses Win32 functions and refuses the same cases.
- **No capture on Windows.** Rejected. The design must work on Windows. A refusal (`unsafe_platform`) stays only as the fail-closed result of a missing function.
- **Trust the bytes that git read during `git add`.** Rejected. Git reads the workspace by path, so a replaced directory can make it read outside. The blob check ties each patch to bytes that the safe reader read.
- **Capture time as a setting.** Rejected. It adds a setting with little use, because the file limits already bound the useful result.
- **Capture on cancellation.** Rejected. The results are discarded, and the capture would delay the shutdown.
- **Workspace retention in this change.** Rejected and deferred to [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36), as explained in the retention section.

## Assumptions and risks

### Assumptions

- **The agent CLIs write no other harness files into the workspace.** Observed: the Airedale code writes only the Codex home and the staged skills there (a search for write calls in `src/airedale/harness/*.py` and `src/airedale/skills.py` on `025265f`). Not verified: what Claude Code, the Codex app-server and pi write in `cwd` themselves. Check: one live run for each engine with an empty task and capture on; expect an empty `files` list. If it is false: a new harness path that holds a credential is added to the exclusion list in the same change; any other path stays visible as a change and is documented. This cannot reverse the design.
- **The git of CI and of the users supports `GIT_CONFIG_GLOBAL`** (git 2.32 and later, per the [2.32.0 release notes](https://github.com/git/git/blob/master/Documentation/RelNotes/2.32.0.adoc)). Observed: git 2.54 on the planner machine, and git 2.56.1 on the `ubuntu-latest` and `windows-latest` runner images (actions/runner-images readmes, read on 2026-12-07). For the users, the check of the configuration handles an older git: the capture is `status: "error"`, `reason: "git_unsafe"`, and no unprotected git command runs.
- **The Windows functions behave as documented.** Microsoft documents that `FILE_FLAG_OPEN_REPARSE_POINT` opens the reparse point itself only for the last part of a path, and that `GetFinalPathNameByHandleW` gives the path of the opened object (see the links in "Safe reads in the workspace"). Python itself uses these functions for `os.stat(..., follow_symlinks=False)` and `os.path.realpath` (inference from the CPython documentation). Not verified on a Windows machine by the planner. Check: the Windows tests on the `test-windows (py3.13)` job, with a junction made by `mklink /J`, which needs no administrator right. If a test shows a read through a junction, the Windows part of the reader is replaced by the refusal `reason: "unsafe_platform"` before the merge. Then capture on Windows gives only that error, and the rest of the design does not change.
- **ddtrace keeps the same size rule and output handling.** Observed at the pinned `ddtrace==4.17.2` (`pyproject.toml:22`). A ddtrace upgrade must check the size limit and the output path again.

### Risks

- **Agent-planted git configuration runs a command during the capture.** In a writable Codex sandbox ([DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87)), the agent can write in the system temporary directories (observed: the README text of that pull request at `204343e`). The clone cache is in the system temporary directory (observed: `src/airedale/workdir.py:82`), so the agent can write the clone configuration. A command that runs during the capture runs outside that sandbox. Mitigation: the capture commands read only a private configuration snapshot that was taken before the agent started, in a directory outside the write area of such a sandbox; the check of the configuration before each command; the clean environment; and a time limit that stops the git processes of the capture. Residual risk: an agent process without a sandbox runs as the operator user and can write the private directory in the user cache directory. Such a process can already run any command, so the capture gives it no new power. On `main`, Codex is read-only (observed: `src/airedale/harness/codex.py:323, 333`). The Claude and pi tools already run as the operator user with no OS sandbox, so the capture gives them no new power.
- **The LLM Observability event is too large.** The capture and large tool call results together can reach 5,000,000 bytes. Then ddtrace drops the span input and output. Mitigation: a 2,000,000 maximum and a 262,144 default. The score does not change, because the evaluators get the output in process.
- **Repository content goes to LLM Observability.** Mitigation: the capture is off by default and is turned on per scenario. The README says that `output.workspace` holds file content.
- **The agent writes a secret into a workspace file.** Only exact copies of the known `auth.json` files are blocked. The answer and the tool call results already carry the same risk. The README states this limit.
- **Capture cost on a large repository.** The text step makes up to two git calls for each listed file, and each call reads the index. The blob check also reads each file that gets a patch call in full. Mitigation: the index copy keeps the stat data, so git hashes only changed files; the text step stops when the budget is full; and the 60-second limit keeps the listing and gives `partial`, not a stuck run.
- **Escalation:** none. Each choice stays inside the current trust model and the current opt-in configuration model.

## Success criteria

Each check runs offline in `uv run pytest`, unless the check type says otherwise.

- **Git baseline** [unit test, real git]: a worktree with `write`, `restore` and `remove` steps, then agent edits, additions and deletions. Expect only the agent changes, with patches. Expect no setup change.
- **Agent view** [unit test, real git]: expect the same real index bytes, `HEAD` and `info/exclude` before and after the baseline and the capture. Expect the same `git status --porcelain` after the baseline as without capture.
- **Files mode** [unit test]: an empty workspace with a `write` step, then agent changes. Expect added and modified text files with `content`, `size` and `sha256`; a binary file with `binary: true` and no text; a deleted `write` file as `deleted`.
- **Exclusions** [unit test, both modes]: a Codex home with `auth.json`, staged skill directories (by name and by marker), an `exclude` entry, and a case variant of the Codex home name. Expect none of them in the capture. Expect an agent change to a repository-provided `.claude/skills/<other>` file in the capture.
- **Copy guard** [unit test, both modes]: a copy and a hard link of the Codex home `auth.json` elsewhere. In git mode, also a `write` step with `source` that places a CRLF copy of an operator `auth.json` with `core.autocrlf=true`, which the agent then deletes. Expect each listed with `text_omitted: "credential_copy"` and with `size`, `sha256` and `binary` set to `null`. Expect neither the credential bytes nor the hex `sha256` of `auth.json` anywhere in the serialized capture, in the output and in the private report.
- **Git hardening** [unit test, real git]: a repository with filter drivers (`clean` and `process`, one with a dotted, mixed-case name such as `Ev.il`), a matching `.gitattributes`, a `core.fsmonitor` command, a `diff.external` command, and a `post-index-change` hook in `.git/hooks` and through a planted `core.hooksPath`. Also, a test hook adds a new filter driver to the configuration of the clone and to `.gitattributes` right before each `git add`, `git write-tree` and `git hash-object` of the capture. Expect no marker file from these commands after the baseline and the capture, and correct patches with `core.autocrlf=true` in the snapshot.
- **Clean environment** [unit test, real git]: the test process sets `GIT_DIR`, `GIT_INDEX_FILE`, `GIT_CONFIG_PARAMETERS` (with a filter) and `GIT_EXTERNAL_DIFF` to wrong or hostile values. Expect the same capture as without them, and no marker file.
- **Configuration check** [unit test, POSIX]: a `git` wrapper first on `PATH` that removes the `GIT_CONFIG_*` variables, and a second wrapper that adds `GIT_CONFIG_PARAMETERS` with a filter. Expect `status: "error"`, `reason: "git_unsafe"` in both cases, no marker file, and no `git add`, `git write-tree` or `git hash-object` run (the wrapper logs each subcommand).
- **Patch bounds** [unit test, real git]: a one-line change in a tracked 100 KiB text file under the default limits. Expect its `patch`. A symbolic link replaced by a file, next to a modified file. Expect a `type_changed` entry whose `patch` holds both blocks, and the right patch on the next file. A patch above `max_file_bytes`. Expect only that file with `text_omitted: "too_large"`, and the others with patches.
- **Limits** [unit test]: changes above `max_files`, one text above `max_file_bytes`, and many texts whose total is above `max_bytes` (for example 200 patches of 10 KiB to 64 KiB). Expect `status: "ok"`, correct `omitted_files`, `text_omitted` and `truncated`, whole texts only, and a `json.dumps(..., ensure_ascii=True)` length at or below `max_bytes`, also with non-ASCII text.
- **Capture time** [unit test]: a time limit that comes during the text step. Expect the listing, `status: "partial"`, `reason: "timeout"`, and `text_omitted: "timeout"` on the files without text. Also a capture filled up to `max_bytes` (for example 4,096) and then stopped by the time limit. Expect a length that is still at or below `max_bytes`.
- **POSIX parent swap** [unit test, POSIX]: a test hook in the reader replaces a directory of the workspace at one point of one read. The outside files hold a marker text. Run in both modes, with these cases:
  - **Link before the `stat`.** Expect the name listed as `kind: "symlink"`, never entered, and no marker text or outside name.
  - **Link between the `stat` and the open.** Expect the open refused, the entry absent or with `text_omitted: "changed_during_capture"`, `status: "partial"`, and no marker text or outside name.
  - **Outside real directory between the `stat` and the open.** Expect the identity check to refuse it, with the same results.
  - **Link and outside real directory after the open.** Expect the inside content, read through the descriptor, and no marker text or outside name.
  - **Boundary.** An outside real directory renamed in before the `stat` is read as workspace content, with its marker text. This test pins the boundary, so that a later change cannot hide it.
- **POSIX swap under load** [unit test, POSIX]: a background thread puts, again and again for 2 seconds, the inside directory and a symbolic link to an outside directory at the same name, while captures run in a loop. The outside directory itself never moves. Expect the outside marker text and names in no result. The test asserts only what must always be true, so its timing cannot make it fail.
- **Root identity** [unit test, both platforms]: the workspace root is moved and replaced by a new directory at the same path after the baseline. Expect `status: "error"`, `reason: "changed_during_capture"`, and no file read. On Windows this runs on the `test-windows (py3.13)` job, where the final path stays the same and only the file identity changes.
- **Unsafe platform** [unit test]: the `dir_fd` support is patched to absent on POSIX, and in the fake Windows API a function is patched to absent and `FileIdInfo` is patched to fail. Expect `status: "error"`, `reason: "unsafe_platform"`, and no file read.
- **Windows reader logic** [unit test, all platforms, fake Windows API]: a handle with `FILE_ATTRIBUTE_REPARSE_POINT`, a final path outside the root, a final path with other letter case, a root whose final path is the same but whose `(VolumeSerialNumber, FileId)` is different, and a listing entry that is a directory whose handle is a reparse point. Expect the first two refused and never read, the third accepted, the fourth to give `status: "error"`, `reason: "changed_during_capture"`, and the fifth refused with `changed_during_capture`. Expect each `CreateFileW` call of the fake to get `FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS`.
- **Windows reparse points** [CI, `test-windows (py3.13)`]: a junction (`mklink /J`) in the workspace to an outside directory with a marker file, a file symbolic link where the runner allows it, and ordinary files. A test hook replaces a directory with a junction between the listing and the open. Expect the ordinary files captured with content; the junction and the link listed as `kind: "symlink"` with no text; the marker text and the outside names nowhere in the capture; and the swapped entry absent with `status: "partial"`.
- **Blob check** [unit test, real git]: a test hook changes a file between `git add` and its patch call. Expect `text_omitted: "changed_during_capture"`, no patch for that file, and `status: "partial"`. A test hook replaces a directory with a link to an outside directory after `git add`. Expect its entries absent and no outside text. With `core.autocrlf=true` and CRLF files that did not change during the capture, expect normal patches.
- **Config** [unit test]: `capture = true`, a table, `false` and no key. Expect a `ConfigError` for another type, an unknown key, an out-of-range value, `max_file_bytes` above `max_bytes`, and each of these `exclude` entries: `""`, `.`, `./`, `/abs`, `a/../b`, `a//b`, `a/./b`, `foo\bar` and a NUL character. Expect `./node_modules/` to become `node_modules`. Expect a `ConfigError` for an `exclude` list too long for `max_bytes`. Expect a scenario `workdir` to replace `[defaults.workdir]` with its `capture`.
- **Success path** [integration test, real ddtrace `Experiment.run` through the `run_cell` fixture]: expect `output["workspace"]` in the row. Without capture, expect exactly the four keys of today.
- **Runner error path** [integration test, real ddtrace]: a runner that writes a file and raises. Expect row output `None`, the same error type and text as without capture, a private report with mode `0600` that holds the capture, a metadata summary with numbers and fixed codes only, and a fixed log line.
- **Timeout path** [integration test, real ddtrace]: a runner that writes a file and then blocks. Expect the same `RunTimeoutError` text, a capture after the runner was cancelled, and a private report.
- **Cancellation** [unit test]: an outside cancellation. Expect no capture and the same `CancelledError`.
- **Capture failure** [unit test]: a broken clone (its object directory deleted) on a successful run. Expect a successful row with `status: "error"`, `reason: "git_failed"`, and no git stderr in the output or the logs.
- **Windows** [CI, `test-windows (py3.13)`]: the suite passes, with the Windows reader tests above. Expect no private report and a fixed warning. File symbolic-link tests are skipped where the runner cannot create them. Junction tests are not skipped.
- **Docs** [review]: the README and `AGENTS.md` describe the `capture` setting, the output schema, the metadata summary, the private report name and the limits of the copy guard.
- **Harness files** [manual live run, one per engine]: an empty task with capture on. Expect an empty `files` list, or only paths that the docs list.
