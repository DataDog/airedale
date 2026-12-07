# Capture the workspace changes of each run before cleanup

## Problem statement

### Current behavior

- Each run gets a new workspace. `WorkspaceManager.workspace()` applies the setup steps (`restore`, `remove`, `write`), yields the path, and deletes the directory in a `finally` block. This occurs on success, on error and on timeout (observed: `src/airedale/workdir.py:107-140`).
- `_task_body` runs the agent inside that block. It returns `result.to_output_data()` only after the block ends (observed: `src/airedale/experiment.py:355-386`). Thus the directory is deleted before ddtrace stores the output and before the evaluators run.
- The output has exactly four keys: `answer`, `usage`, `tool_calls` and `harness` (observed: `src/airedale/types.py:259-266`). The rubric judge reads only `answer` (observed: `src/airedale/scoring/rubric.py:248-253`).
- When the task raises, ddtrace records `output = None` for the row (observed: `ddtrace/llmobs/_experiment.py:2781-2809` at [ddtrace v4.17.2](https://github.com/DataDog/dd-trace-py/blob/v4.17.2/ddtrace/llmobs/_experiment.py)).
- Airedale writes two harness-managed items into the workspace during a run: the Codex home `.dd-ai-devx-codex-home/` with a copy of the operator `auth.json` (observed: `src/airedale/harness/codex.py:381-390`), and staged scenario skills in `.claude/skills/<name>/` or `.codex/skills/<name>/` (observed: `src/airedale/skills.py:418-449`). The staged names come from `slugify`, so they are ASCII (observed: `src/airedale/types.py:28-31`). Pi writes its private agent directory outside the workspace (observed: `src/airedale/harness/pi.py:1174-1197`).
- An agent process can still run after `runner.run` returns: Airedale stops the pi process group, but it has no process-group code for Claude or Codex (observed: `AGENTS.md:385-386`; no `killpg`, `start_new_session` or `terminate` in `src/airedale/harness/claude.py` and `codex.py`). Such a process can change files and swap directories while the capture runs.

### Impact

The file changes of a coding or remediation run are lost. Only the text that the agent writes about its changes is stored and scored. Benchmarks that must inspect or score real file changes cannot run. Two planned features need this evidence: the judge input of [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38) and the local export of [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36).

### Goals

1. Record bounded evidence of the file changes of each run before the workspace is deleted.
2. In a git worktree, record the changed, deleted and untracked files and their diffs, relative to the state after the setup steps, not relative to `ref`.
3. In a workspace without a repo, record a file listing with sizes, hashes and small text contents, relative to the state after the setup steps.
4. Never record a harness-managed path or a credential, in both kinds of workspace.
5. Let each scenario turn the capture on and set limits that fit LLM Observability.
6. Also capture failed and timed-out runs, with no change to the failure behavior.

### Non-goals

- Judge input from the capture ([DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38)).
- A command evaluator in the live workspace ([DataDog/airedale#37](https://github.com/DataDog/airedale/issues/37)).
- Local JSONL export and `--keep-workdirs` ([DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36)).
- Sandbox policy and writable Codex modes ([DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41), [DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87)).
- Capture on Windows (see "Platforms").
- A scan for secrets in content that the agent writes.
- Files that git ignores in a git workspace, the git commit history, and changes outside the workspace.
- Protection against an agent process that hides its own changes. Such a process can always undo its changes before the capture.

### Constraints

- **Isolation.** The capture must not change what the agent sees: `HEAD`, the real index, the files of the workspace and `info/exclude` stay as they are today. The capture must never write in the user checkout. `repo = "self"` is already an independent `--no-hardlinks` clone in a cache (observed: `src/airedale/workdir.py:15-24`, `tests/test_workdir.py:184`).
- **Compatibility.** A scenario without capture configuration keeps the same output, spans, logs and exit codes. Unknown TOML keys stay a `ConfigError`. Runs keep working on Python 3.11 to 3.14 on Linux, macOS and Windows (CI matrix: `.github/workflows/ci.yml:50-107`). There is no new dependency (`CONTRIBUTING.md:60-71`).
- **Security.**
  - No credential goes to an output, a span, a log or a report.
  - The raw text of a failed run stays out of LLM Observability and goes only to a private local file. This rule exists today for pi and Claude (observed: `AGENTS.md:763-765`, `README.md:67-99`). This design applies it to the workspace content of a failed run (inference: that content is raw text that the model wrote about the run).
  - No raw git stderr and no raw exception text goes to an output, a span or a log.
  - No command from the repository or agent git configuration runs during the capture.
  - **One source for each output byte.** Each byte of the new side of an entry comes from one read of the safe reader. Each byte of the old side comes from one read of a blob whose id Airedale checks itself. The facts, the copy guard and the text of an entry use the same buffer. Git output gives only names and kinds of changes, never content.
  - **Reader guarantee.** The capture never follows a link, and never reads through a path part that was replaced between its check and its open. Thus no byte and no name reaches the output from outside the workspace directory through a swap. Content that is in the workspace directory when the reader gets to it is workspace content, also when a process copied, moved or hard-linked it there from outside (see "Boundary of the reader").
  - The trust model does not change: model commands already run as the operator OS user (observed: `AGENTS.md:394-399`, "So trust covers the model's commands too"). The protections above matter when the agent runs in an OS sandbox that can write only the workspace and the system temporary directories, as a writable Codex sandbox does ([DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87), README text at `204343e`).

## Proposed solution

### Flow

The capture runs in `_task_body`, inside the `workspace()` block. It is the only place that knows the run outcome and the scenario. The baseline is recorded after the setup steps and before the runner is created. The changes are captured after the runner stops and before the block deletes the directory.

```mermaid
flowchart TD
    A["workspace(): setup steps applied, path yielded"] --> B{"capture on for this scenario?"}
    B -- no --> R["create_runner + runner.run (same as today)"]
    B -- yes --> P{"capture_supported()?"}
    P -- no --> U["capture object = error, unsafe_platform, no entries; no read"]
    P -- yes --> C["baseline: root identity, fingerprints, storage, private git index or file map"]
    U --> D["create_runner + runner.run under the run deadline"]
    C --> D
    D -- success --> E["capture changes, or keep the refusal object"]
    D -- "runner error or timeout" --> F["capture changes, or keep the refusal object"]
    D -- cancellation --> X["no capture; the cancellation continues"]
    E --> G["output.workspace = capture object; metadata summary"]
    F --> H["report file only for a capture with entries; metadata summary with report none, written or not_written; fixed log line"]
    H --> I["raise the original error (same object, same text)"]
    G --> J["workspace() ends: directory deleted"]
    I --> J
    X --> J
```

On a refused platform the capture object has `status: "error"`, `reason: "unsafe_platform"` and no entries. It goes where any capture object goes: into `output["workspace"]` on success, and into the metadata summary on success and on failure. A failed run with this object writes no report, because the object has no entries, so its summary says `report: "none"`.

### Components

- **Add** `src/airedale/workspace_reader.py`. It is the safe reader of the workspace for POSIX (see "Safe reads in the workspace").
- **Add** `src/airedale/workspace_capture.py`. It holds the platform check, the exclusion rules, the copy guard, the private git directory, the baseline recorder, the capture of changes, the text builder, the fill of the output object and the private report writer. A recorder is an async context manager: it records the baseline when it starts, gives `capture()`, and deletes its private files when it ends.
- **Change** `src/airedale/config/experiment.py`. `WorkdirConfig` gets a `capture` field (`None` when off). The parser reads the `capture` key, with a new check for `exclude` entries. The `write` path check does not change. The module also holds the fixed lists of codes and `capture_envelope(...)`, which returns the object without entries. One function, `capture_envelope_bound(config)`, serializes that object with the longest value of each field. Both the parser and the fill use it, so the size rule has one source. The config module never imports the capture module.
- **Change** `src/airedale/experiment.py`. `_task_body` opens the recorder when capture is on, and routes the result by run outcome.
- **Change** `src/airedale/types.py`. `HarnessResult` gets an optional `workspace` field (default `None`). `to_output_data()` adds the `workspace` key only when the field is set, so the four-key output stays the same without capture.
- **Reuse with no change:** `src/airedale/workdir.py` (`workspace()` keeps its `Path` yield), `airedale.private_report.open_private_report`, `airedale.skills._derive_skill_name`, `airedale.harness.codex.ISOLATED_CODEX_HOME_DIRNAME` and `CodexRunner._operator_codex_home`, `airedale.harness.pi._operator_agent_dir`, `airedale.harness.runner_engine`, `airedale.safe_log.exception_summary`.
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
- **Ranges.** `max_bytes` from 4,096 to 2,000,000; `max_files` from 1 to 10,000; `max_file_bytes` from 1 to `max_bytes`. The 2,000,000 maximum keeps at least 3,000,000 of the 5,000,000 event limit for the answer, the tool calls and the input (see "Limits, binary files and truncation").
- **Size of the object without entries.** The parser refuses a configuration when `capture_envelope_bound(config)` is above `max_bytes`. Reason: the `limits` field holds the `exclude` list, so the 4,096 minimum alone cannot make sure that the object without entries fits.
- **`exclude` entries.** They are literal paths, matched by the rule of "Exclusions". The parser removes one leading `./` and one trailing `/`. Then the entry must be a non-empty relative path with `/` as separator, with no empty, `.` or `..` part, and with no backslash and no NUL character. There can be at most 64 entries, each at most 255 bytes in UTF-8 (Unicode text encoding). Otherwise it is a `ConfigError`. For example, `./node_modules/` becomes `node_modules`, and `.`, `./`, `a//b`, `a/./b`, `foo\bar` and `/abs` are refused. The `write` path check is not used, because it accepts `.`, `./x`, `foo\bar` and `a//b` (observed on 2026-12-07: `_validate_workspace_relative_path`, `src/airedale/config/experiment.py:321-331`). The size limits keep the git command line short (see "Exclusions").
- `[defaults.workdir]` can hold `capture`. A scenario that sets its own `workdir` replaces the default entirely, as today (observed: `src/airedale/config/experiment.py:546-548`).

### Platforms

The capture runs on Linux and macOS. On Windows, a scenario with capture runs as usual, and the capture result is `status: "error"`, `reason: "unsafe_platform"`, with no entries and no read of the workspace. A failed run with this result writes no report, and its summary says `report: "none"`. Reasons:

- The safe reader needs opens relative to a directory descriptor (`dir_fd`). Python on Windows has no `dir_fd` and no `O_NOFOLLOW` ([Python `os` documentation](https://docs.python.org/3/library/os.html)).
- The Win32 functions open by full path. A check of the opened handle (`GetFinalPathNameByHandleW`) cannot bind a name to its directory. NTFS can have case-sensitive directories, so a path that only differs in letter case can be another object ([Microsoft: case sensitivity](https://learn.microsoft.com/en-us/windows/wsl/case-sensitivity)). Also, a listing by path is not bound to the directory handle that was checked.
- A correct Windows reader needs the native NT functions (relative `NtCreateFile` and `NtQueryDirectoryFile`) through `ctypes`. That code could be checked only on the Windows CI job. A refusal is simple and provable; Windows capture is a follow-up.

The same refusal applies on a POSIX system that lacks one of the reader functions (see "Safe reads in the workspace"). One function, `capture_supported()`, holds this rule. The README states the rule, and each row with capture says `unsafe_platform` in its summary.

### Safe reads in the workspace

Each read that Airedale makes in the workspace goes through one reader, on Linux and macOS. The reader opens one path part at a time, from a descriptor of its parent, and it never opens a full path.

- **Platform check.** The reader needs `os.open in os.supports_dir_fd`, `os.stat in os.supports_dir_fd`, `os.stat in os.supports_follow_symlinks`, `os.scandir in os.supports_fd`, and the flags `os.O_DIRECTORY`, `os.O_NOFOLLOW`, `os.O_CLOEXEC` and `os.O_NONBLOCK`. When one is missing, the capture is `status: "error"`, `reason: "unsafe_platform"`, and it reads nothing. A missing flag is never replaced with `0`.
- **Root identity.** The first action of the baseline is to open the workspace root with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC` and record `(st_dev, st_ino)`. When the root cannot be opened, the result is `status: "error"`, `reason: "baseline_failed"`. The descriptor stays open until the recorder ends, so the file system cannot give this identity to another directory during the run. The first action of the capture is to open the root again by its path and compare. When the open fails or the identity is different, the capture is `status: "error"`, `reason: "changed_during_capture"`, and it reads nothing else.
- **Directories.** A directory is opened with `os.open(name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC, dir_fd=<parent>)` and listed with `os.scandir(<descriptor>)`.
- **Files.** A file is opened with `os.open(name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC, dir_fd=<parent>)`. `O_NONBLOCK` only keeps the open of a FIFO from blocking. It does not make the read of a regular file nonblocking.
- **Identity of each part.** Before each open, the reader calls `os.stat(name, dir_fd=<parent>, follow_symlinks=False)`. After the open, it calls `os.fstat` on the new descriptor. The kind and `(st_dev, st_ino)` must be the same in both results, and a file must be a regular file. Otherwise the part is refused. Tests check the refusal and its fixed reason, not an `errno` value, because the value is not the same on Linux and macOS.
- **Device boundary.** The reader does not enter a directory whose `st_dev` is not the `st_dev` of the root. This stops at a mount of another file system. It does not find a bind mount of the same file system; to make one, a process needs rights that an agent does not normally have.
- **One read per file.** The reader reads each file once, in one pass of bounded reads. It stops at the 64 MiB hash limit. It hashes the bytes as it reads them, and it keeps only the first bytes up to the diff input limit (see "Limits, binary files and truncation"). The limits are enforced while reading, not taken from `fstat`:
  - When the pass reaches the end of the file within the hash limit, `size` is the number of bytes read and `sha256` is the digest of those bytes. When that number is not the `fstat` size at the open, the file changed during the read: the entry gets `text_omitted: "changed_during_capture"` and `null` facts.
  - When the pass reaches the hash limit before the end of the file, `size` is the `fstat` size, `sha256` is `null`, and the entry gets no text (`too_large`).
  - The copy guard uses the size and the digest of this pass, so it does not need the bytes.
- **Results of each case.**
  - **A link at the `stat`.** The reader lists it as `kind: "symlink"` and never opens or enters it.
  - **A link put in between the `stat` and the open.** `O_NOFOLLOW` makes the open fail, and the part is refused.
  - **Another real directory put in between the `stat` and the open.** The `(st_dev, st_ino)` of the `fstat` is not the one of the `stat`, so the part is refused.
  - **Any replacement after the open.** A descriptor stays bound to the directory that it opened. A later rename or replacement of that directory, or of its parents, does not change what the reader reads through it.
- **Boundary of the reader.** The reader does not decide where a directory came from. A real directory that a process moves into the workspace before the `stat` of its name is a directory of the workspace at that time. Its `stat` and `fstat` give the same identity, and the reader reads it as workspace content. This was observed on macOS on 2026-12-07. It is not an escape through a link. It is the same as a process that copies or moves files into the workspace, and the agent can do that with its own tools. To move a directory in, the process must already be allowed to rename it.
- **Observed.** With Python 3.14 on macOS on 2026-12-07: the capabilities above are present; a link put in before the open of a directory is refused; a directory replaced after its open is still read through the descriptor; another real directory put in between `stat` and open is found by the identity check; a final link is refused; and a FIFO opens without blocking and is not a regular file.

### Private git directory

In git mode, the capture runs git to find which paths changed. Git reads its configuration, hooks and attribute files. In the clone, these files are in the system temporary directory, where a sandboxed agent can write, and they can define commands that git runs (filter drivers, `core.fsmonitor`, hooks such as `post-index-change`). A rule that lists and overrides the filter drivers has a race: a process can add a new driver after the check (a review thread on [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88) found it). So the capture git commands never read the configuration, hooks, attribute files or `info/` files of the clone:

- **Location, checked before anything is made.** The cache base is `$XDG_CACHE_HOME` when it is an absolute path, on Linux and on macOS. Otherwise it is `$HOME/.cache` on Linux and `$HOME/Library/Caches` on macOS. The parent of the private directory is `airedale` in the base. Before it creates anything or runs any git command, the recorder resolves the base once: `<canonical base>` is `os.path.realpath(<base>)`. It checks `<canonical base>`, and the real path of `<canonical base>/airedale`, against the refused places:
  - the workspace root and the clone cache root of `WorkspaceManager`;
  - `tempfile.gettempdir()` and `$TMPDIR`;
  - `/tmp` and `/var/tmp`.

  A canonical base or an `airedale` path whose real path is inside one of them gives `status: "error"`, `reason: "unsafe_storage"`, with nothing made and no git command run. The check uses the real path: a link into a refused place is refused, and a link from a refused place to a safe directory is accepted. After the check, the recorder never uses the original base name again: each creation, open, check and deletion uses `<canonical base>`. Reason: the original name can go through a link in a writable place (for example `XDG_CACHE_HOME=/tmp/link`), and the agent can change that link at any time, also between the check and the creation. A test on the planner machine (Python 3.14, macOS, 2026-12-07) changed such a link after the check: creation through `<canonical base>` made the directories in the checked place, and nothing in the new target of the link.
- **Creation through a checked descriptor.** The recorder creates `<canonical base>` (`os.makedirs(<canonical base>, 0o700, exist_ok=True)`) and `<canonical base>/airedale` (`os.mkdir`, mode `0700`) when they do not exist, only through the canonical path. Then it opens `<canonical base>/airedale` with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`, and checks with `fstat` that it is a directory of the user with no access for the group or others, as `open_private_report` does (observed: `src/airedale/private_report.py:55-60`). A link, another owner or another mode gives `unsafe_storage`, with no git command. Through that descriptor it creates the new directory `capture-<random>` (`os.mkdir(<name>, 0o700, dir_fd=<descriptor>)`), and it checks the real path of the new directory with the same rule. When it ends, it deletes that directory through the same descriptor (`shutil.rmtree(<name>, dir_fd=<descriptor>)`). Thus the recorder creates and deletes files only inside the checked `airedale` directory.
- **Canonical private paths.** The canonical path of the storage is `<canonical base>/airedale`. The recorder uses it only after two more checks: `os.path.realpath` of it is still the same path, and `os.stat` of it shows the directory of the open descriptor (the same `st_dev` and `st_ino`). Otherwise the capture is `unsafe_storage`. Each private path that the recorder gives to git is `<canonical path>/capture-<random>/...`: `GIT_DIR`, `GIT_INDEX_FILE`, `GIT_CONFIG_GLOBAL`, `core.hooksPath`, `core.excludesFile`, `core.attributesFile` and the `pathspecs` file. Python writes, reads and deletes the private files only through the descriptor of `capture-<random>` (`dir_fd`, with `O_NOFOLLOW`), never through a path. Reason: a path through the link of the original base name would let the agent point git to another directory later. The canonical path has no link, and no part of it is inside a refused place, so it cannot change after the check from inside the sandbox. A base given through such a link is accepted, because only the canonical path is used after the check.
- **Scope of the check.** The refused places are the write roots of the sandbox that this design targets: a writable Codex sandbox writes the workspace and the system temporary directories ([DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87), README text at `204343e`). The user home is outside them, so the location cannot change after the check from inside such a sandbox. A sandbox with other write roots is not covered. A process without a sandbox runs as the user and can write the cache directory too, but it can already run any command (see the trust model).
- **Content.** All private files are in that directory, and nowhere else:
  - `git/HEAD` (`ref: refs/heads/capture`) and empty `git/refs/` and `git/objects/` directories. They are made without `git init`, because `git init` copies the template directory of the user configuration, which can hold hooks.
  - `git/config`, the configuration snapshot;
  - `global.gitconfig`, `excludes` and `attributes`, which are empty files;
  - `hooks/`, an empty directory;
  - `pathspecs`, the NUL-separated pathspecs of the `add` commands (see "Exclusions");
  - `baseline.index` and `capture.index`.
- **Preflight commands.** A few git commands must run before the private directory has a snapshot to compare with: `git --version`, `rev-parse --path-format=absolute --git-path objects`, `rev-parse HEAD^{tree}`, and one `config --get` for each snapshot key. They run after the storage check and before the agent starts, in the workspace root, with the **preflight environment**: the inherited environment with every `GIT_*` variable removed, and no private variable. Thus git finds the worktree and reads its effective configuration and checkout options. These commands read configuration and refs. They run no filter, hook or `fsmonitor` command. Each command after the preflight uses the **private environment** below.
- **Version.** The preflight parses `git --version`. A version below 2.32 gives `status: "error"`, `reason: "git_unsafe"`. Reason: 2.32 is the first version with `GIT_CONFIG_GLOBAL` ([2.32.0 release notes](https://github.com/git/git/blob/master/Documentation/RelNotes/2.32.0.adoc)).
- **Configuration snapshot.** The preflight reads the effective values of these keys from the worktree: `core.autocrlf`, `core.eol`, `core.filemode`, `core.symlinks`, `core.ignorecase`, `core.precomposeunicode`, `core.repositoryformatversion` and `extensions.objectFormat`. The recorder writes only these keys into `git/config`, plus fixed keys:
  - `core.fsmonitor=false` and `core.hooksPath=<private hooks/>`;
  - `core.excludesFile=<private excludes>` and `core.attributesFile=<private attributes>`, so that the default user ignore and attribute files are not read;
  - `core.splitIndex=false` and `core.untrackedCache=false`, so that each index is one file;
  - `gc.auto=0` and `advice.addEmbeddedRepo=false`.

  Thus the line-end and file-system rules of the checkout stay the same, and no filter driver, diff driver, hook, `fsmonitor` command or `include` exists for the capture commands.
- **Private environment.** The capture removes every inherited variable whose name starts with `GIT_`. Then it sets only:
  - `GIT_DIR=<private git/>`, `GIT_WORK_TREE=<workspace root>` and `GIT_INDEX_FILE=<private index>`;
  - `GIT_OBJECT_DIRECTORY=<object directory of the clone>`;
  - `GIT_CONFIG_GLOBAL=<private global.gitconfig>`, `GIT_CONFIG_NOSYSTEM=1` and `GIT_ATTR_NOSYSTEM=1`, so that no user or system configuration and no system attribute file is read;
  - `GIT_OPTIONAL_LOCKS=0`, `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0`.

  Each command also gets `--no-pager` and runs in the workspace root. The git executable is resolved once at the baseline (`shutil.which("git")`, as an absolute path), and every command and every check uses that path.
- **Tracked submodules.** A tracked submodule has its own configuration, which git reads when it checks the submodule in a child process. This was observed with git 2.54 on 2026-12-07: `add -A` and `diff-files` ran a `core.fsmonitor` command planted in the configuration of a tracked submodule. The `diff.ignoreSubmodules` setting did not stop it, because plumbing commands ignore it. So the capture gives the path of each git link (mode `160000` in the private index) as an exclusion to the `add` commands, and `--ignore-submodules=all` to `diff-files`. With these, the planted command did not run. A tracked submodule, its commit and its content are not captured.
- **Object store check.** Before each git command after the preflight, the capture first checks that the recorded object directory of the clone is still a directory. When it is gone, the capture is `status: "error"`, `reason: "git_failed"`, and no more git command runs. Reason: without its object directory, git does not see a repository. Then `config --list --show-scope -z` exits with 0 and prints no `local` key, while `diff-files` and `cat-file` exit with 128 (observed with git 2.54 on 2026-12-07). Without this check, a broken clone would give `git_unsafe` from the check of the configuration.
- **Check of the configuration (fail closed).** After the object store check, before each git command, the capture runs `<git> config --list --show-scope -z` with the same executable and the private environment. It continues only when the result is exactly the snapshot: the same keys (git writes section and key names in lower case) and values, all in the `local` scope. Otherwise it runs no more git command, and the capture is `status: "error"`, `reason: "git_unsafe"`.
- **Order of the git reasons.** A missing object directory gives `git_failed` first. A configuration that is not the snapshot then gives `git_unsafe`. A command that fails after both checks gives `git_failed`.
- **Trust contract.** The capture trusts the git executable on `PATH`, and any wrapper around it, to give every subcommand the same environment and the same git. The check finds configuration that reaches git from any scope (user, system, command line). It cannot prove what a wrapper does for another subcommand. On the planner machine, the sandbox shim of `git` drops all `GIT_CONFIG_*` variables (observed on 2026-12-07). Then the check finds the user or system keys and gives `git_unsafe`, and the tests need a real git binary.
- **What git reads, and what Airedale reads.** Git reads the workspace only to find which paths changed. It compares file stats and content with the private index, and it reads repository control files: `.gitignore` files for ignore rules and `.gitattributes` files for line-end rules. It reads them also when they are below an exclusion: an exclusion pathspec only removes records, and an excluded `.gitignore` still hid another file from `ls-files --others` (observed in a review with git 2.54 on 2026-12-07). These reads can change which paths git reports, and so a swap or an excluded control file can hide a change. They never give output bytes: names from git are checked by the safe reader (new side) or come from the private index (deleted entries), and all content comes from the reader or from checked blobs.
- **Observed.** With the git 2.54 binary of the Apple command line tools on 2026-12-07:
  - **Planted commands.** The test planted a `filter.evil.clean` and a `filter.evil.process` command and a `core.fsmonitor` command in the clone configuration, a `post-index-change` hook in the clone hooks directory, and `* filter=evil` in `.gitattributes`. None of them ran during `update-index -q --refresh`, `diff-files`, `ls-files --others` and `cat-file --batch` with the private directory, nor, in an earlier run, during `add -A`. A normal `git status` and `git add` in the same worktree ran the planted `fsmonitor` command and `process` filter.
  - **Commands.** `read-tree` and `add -A` into a private index, `add --refresh` on a copy, `diff-files -z`, `ls-files -z --others --exclude-standard` and `cat-file --batch` worked with the private directory. `add` took its pathspecs from a file (`--pathspec-from-file`, `--pathspec-file-nul`); `ls-files` and `diff-files` do not have that option. With an exclusion on `add --refresh`, a touched excluded file was not refreshed, so git did not read it.
  - **Empty index.** `add --refresh -- .` on an empty index exited with 128 (`pathspec '.' did not match any files`), while `add -A -- .` on an empty worktree, `diff-files` and `ls-files --others` exited with 0.
  - **Objects.** `cat-file --batch` answered `<id> missing` with exit code 0 for an unknown id. A missing object directory made `diff-files` and `cat-file` exit with 128, while `config --list --show-scope -z` exited with 0 and printed nothing. A Python check of `sha1("blob <size>\0" + bytes)` gave the id of the blob.

### Baseline after setup

The kind of workspace comes from the config, not from the disk: **git mode** when `workdir.repo` is set, **files mode** when it is not. The agent can run `git init` in an empty directory, so a check of the disk is not reliable. The baseline runs in this order, before the runner is created:

1. **Platform check** (`capture_supported()`) and **root identity** (see "Safe reads in the workspace").
2. **Copy-guard fingerprints and `write` targets** (see "Copy guard").
3. **Git mode:**
   1. the storage check and the creation of the private directory (see "Private git directory"), before any git command;
   2. the preflight commands, the version check and the configuration snapshot;
   3. the check of the configuration, then `read-tree <HEAD tree>` into `baseline.index`;
   4. a stream of `ls-files -s -z` on `baseline.index`, which gives the paths of the git links (mode `160000`), and the excluded tracked names whose spelling is not in the name form (see "Exclusions"). This inventory pass and the one of step 7 see every name of the private index, also excluded tracked names. They are internal: they keep only these two lists of names and a count, and nothing of them goes to the output;
   5. the `pathspecs` file: `.`, then each exclusion as `:(exclude,icase,literal)<path>`, then each git link path and each excluded tracked name of another spelling as `:(exclude,literal)<path>`, with the bytes of the index;
   6. `add -A --pathspec-from-file=<pathspecs> --pathspec-file-nul` on `baseline.index`. Thus the index holds the state after the setup steps. It is built from the tree, so it never depends on the format of the real index (for example a split index). This hashes each tracked file once, before the agent starts. The baseline is not under the 60-second capture limit;
   7. a second stream of `ls-files -s -z`, which counts the entries that the exclusion rule keeps and that are not git links. The capture keeps only the git link paths and this count, not a listing of the repository.
4. **Files mode:** the reader walks the directory. For each regular file it records the size, the modification time (`st_mtime_ns`) and the `sha256` (up to the 64 MiB hash limit). For other entries it records the kind, `st_ino` and `st_mtime_ns`. The map stays in memory, and it is small: the directory holds only the files of the `write` steps.

The real index, `HEAD` and the files do not change. `git status` shows the setup changes to the agent as uncommitted changes, as today. The new blobs from `add -A` go into the object store of the clone, which the cache cleanup deletes at the end of the matrix (observed: `src/airedale/workdir.py:88-102`).

### Exclusions

The same exclusion set applies in both modes, at the baseline and at the capture:

1. `.dd-ai-devx-codex-home` and all below it, always. It holds the copy of `auth.json`.
2. `<root>/<name>` for each staged scenario skill, where `<root>` is `.claude/skills` for the Claude engine and `.codex/skills` for the Codex engine. The engine comes from `runner_engine`, and the name from the same `_derive_skill_name` that staging uses. Pi stages nothing (observed: `AGENTS.md:648`). Staged skill names cannot be the same as repo skill names, because staging raises on a collision (observed: `src/airedale/skills.py:435-443`).
3. The `exclude` entries of the scenario.
4. In files mode, each entry named `.git` (a directory, a file or a link) at any depth: it is not listed, and a `.git` directory is not entered. In git mode, git never lists `.git`.

The whole `.claude/skills/` and `.codex/skills/` trees are **not** excluded. A cloned repository can ship its own skills there, and an agent change to them is a real change.

- **Name form.** The capture compares and shows names in one form, and it opens files with their native names:
  - **Composed form only on macOS.** The composed form (Unicode NFC) is used only when `sys.platform == "darwin"`: in files mode always, and in git mode when the snapshot also has `core.precomposeunicode=true`. On Linux, names are always used as they are, even when the repository configuration has that key, because only the macOS build of git composes names (`git-compat-util.h:166-181` in [git v2.54.0](https://github.com/git/git/blob/v2.54.0/git-compat-util.h)).
  - **Exclusions in that form.** When the composed form is used, Python puts each exclusion entry in NFC before it matches it, before it writes the `pathspecs` file and before it passes it on the command line. Reason: git composes command-line arguments, but it did not compose a decomposed entry read from `--pathspec-from-file` (observed in a review with git 2.54 on macOS on 2026-12-07).
  - **Opens with native names.** The reader opens each part with the name that the directory listing gave (files mode), or with the name that git gave (git mode). The composed form is only for matching and for the output. On macOS, file systems find a decomposed file through its composed name.

  This was observed on macOS on 2026-12-07: Python listed a decomposed `café`, git with `core.precomposeunicode=true` listed and excluded its composed form, and a composed path opened the decomposed file. On Linux, two names that differ only in their Unicode form are two files, and both sides keep them apart.
- **Match rule.** An exclusion matches a name when the name is equal to it or starts with it plus `/`, after the name form above. The comparison ignores letter case for ASCII letters only. Git uses the same rule for a `:(exclude,icase,literal)<path>` pathspec: it folds only ASCII letters (a review on 2026-12-07 saw git keep `CAFÉ` with an exclusion `café`). The harness exclusions are ASCII, so the rule covers them on case-insensitive file systems too.
- **Git mode.** `add -A` (baseline) and `add --refresh` read their pathspecs from the private `pathspecs` file. `diff-files` and `ls-files` get `.` and the exclusion pathspecs on the command line. Thus git never hashes an excluded file, and it does not put an excluded path into a record of `diff-files` or `ls-files --others`, except for the case of the next bullet. The two internal inventory passes of the baseline (`ls-files -s`) also see excluded tracked names (see "Baseline after setup"). A tracked file below an `exclude` entry stays in the private index, but no command reads its content. The same rule also filters each git record in Python. The command line is short: at most 64 `exclude` entries of 255 bytes, plus one entry for the Codex home and one per scenario skill. The parser refuses a scenario whose exclusion pathspecs together are above 16 KiB. The git link paths go only into the `pathspecs` file, so their number has no bound.
- **Tracked names of another spelling.** On macOS, with the composed form, the tree can hold a tracked name in another spelling, for example a decomposed `café/tracked` that a Linux user committed. A composed exclusion pathspec does not match it. This was observed with git 2.54 on 2026-12-07 (also by the Reviewer): with only the composed exclusion `café`, `add -A` hashed the changed `café/tracked` and stored a new blob, and `diff-files` reported the decomposed path. So the first inventory pass also collects each tracked name that the Python rule excludes but whose bytes are not its name form, and the `pathspecs` file gets `:(exclude,literal)<those bytes>` for each one. With that entry, `add -A` kept the blob of the tree (observed). `diff-files` can still report such a path, because only the composed pathspec is on its command line, and the number of these names has no bound. For these excluded entries only, `diff-files` reads no content: `read-tree` leaves their index entry with no file status, and `add -A` and `add --refresh` do not touch them, because their exact bytes are excluded. So `diff-files` sees a status difference and reports the path without a content check (inferred from the observation above and from `read-cache.c` lines 417 to 440 in [git v2.54.0](https://github.com/git/git/blob/v2.54.0/read-cache.c), cited by the Reviewer). For other entries, git can read file data in its time stamp check, when the status is equal but too close to the time of the index. Python drops the record of an excluded entry with the exclusion rule. Trade-off: git can see that such an excluded tracked file changed, but it does not read its content, and no part of it reaches the output.
- **Control files.** Git still reads `.gitignore` and `.gitattributes` files, also excluded ones, to apply the repository rules. An excluded control file can therefore change which other paths git reports, but it never gives output bytes (see "What git reads, and what Airedale reads").
- **Files mode.** The walk does not enter an excluded directory and does not open an excluded file.
- **Clone ignore files.** The `info/exclude` file of the clone is not read, so the entries that the runners add there do not apply. The exclusion rules above cover the same paths.

### Copy guard

A file outside the excluded paths can be a byte-identical copy of a credential, for example `cp $CODEX_HOME/auth.json leak.json`, or a hard link.

- **Fingerprints.** At the baseline, before the agent starts, the recorder computes the size and `sha256` of each of these files when it exists: `CodexRunner._operator_codex_home() / "auth.json"` and `_operator_agent_dir() / "auth.json"`. It reads at most 1 MiB of each. When such a file exists but cannot be read, or is larger than 1 MiB, the capture is `status: "error"`, `reason: "guard_incomplete"`, with no entries. At the capture, the recorder also fingerprints `.dd-ai-devx-codex-home/auth.json` through the safe reader, with the same 1 MiB bound, because Codex can refresh the token in that copy. When that file exists but the reader refuses it, cannot read it, or finds it larger than 1 MiB, the capture is also `status: "error"`, `reason: "guard_incomplete"`, with no entries. Reason: without that fingerprint, a copy of the refreshed token could pass the guard. The agent can change that copy, but a changed fingerprint can only hide more files, never show one.
- **Versions covered.** The guard covers the operator files at the baseline and the Codex home copy at the capture. A token version that existed only between these two times, and is no longer in the Codex home at the capture, is not covered.
- **`write` targets.** At the baseline, for each `write` step, the recorder computes the real target as `_apply_write` does: `(workspace / path).resolve()`, relative to the resolved workspace root (observed: `src/airedale/workdir.py:220-228`). It reads that target through the safe reader. When its size and digest match a fingerprint, the recorder remembers the target path. Reason: git can change line ends when it stores a file, so the old blob alone can miss a copy that a `write` step with `source` placed.
- **Match.** The guard compares sizes and `sha256` digests, never retained bytes. An entry is a credential copy when its path is a remembered target, when the reader pass of its new side has the size and digest of a fingerprint, or, in git mode, when its checked old blob does. The old blob is read for this check only when its size is the size of a fingerprint, so the read is at most 1 MiB.
- **Order.** The guard decides for an entry before the capture publishes any fact or text of that entry. When the time limit comes before the decision of an entry, the entry is listed with `null` facts and `text_omitted: "timeout"`. When a check that the guard needs cannot finish, because the old blob is `missing` or its digest is not its id, the entry is listed with `null` facts (`size`, `sha256` and `binary`, also when the new side was read) and `text_omitted: "changed_during_capture"`. Thus a budget cut, a time limit or a broken old blob never leaves an unchecked fact in the output.
- **Result.** A credential copy has values only in `path`, `change`, `kind` and `text_omitted: "credential_copy"`. Its `size`, `sha256` and `binary` are `null`, and it has no text. The fingerprints are never written to an output, a span, a log or a report.
- **Limit.** The guard finds only exact copies. It is not a secret scanner.

### Capture

**Files mode.** The capture walks the directory again with the safe reader and compares the result with the baseline map:

- A path that is new is `added`. A path that is gone is `deleted`. A path whose kind changed is `type_changed`.
- A regular file is `modified` when its size or `sha256` changed. Above the 64 MiB hash limit, it is `modified` when its size or modification time changed.
- Another entry of the same kind (for example a link) is `modified` when its `st_ino` or `st_mtime_ns` changed, and it gets no text.
- An added or modified text file gets its full `content` when it fits the limits. A deleted file has no content (`text_omitted: "deleted"`).

**Git mode.** The capture runs these commands, each after the check of the configuration:

1. **Refresh.** It copies `baseline.index` to `capture.index`. When the count of the baseline (step 3.7) is above 0, it runs `add --refresh --pathspec-from-file=<pathspecs> --pathspec-file-nul` on the copy. The refresh only updates file stats in the private copy, and it writes no object, so the next command does not report files that were touched but not changed. When the count is 0, the refresh is skipped, because `add --refresh` fails on a pathspec that matches no entry.
2. **Changed tracked files.** `diff-files -z --no-renames --ignore-submodules=all -- . <exclusions>`, read as a stream. A record gives the old mode and the old blob id from the private index, the status (`M`, `D` or `T`) and the path.
3. **Untracked files.** `ls-files -z --others --exclude-standard -- . <exclusions>`, read as a stream. Each record is `added`. A name with a trailing `/` is an untracked nested repository, listed as `kind: "other"` with no content.
4. **Old blobs.** For the entries that passed the exclusion rule and need an old side (see "Texts" and "Copy guard"), the capture asks `cat-file --batch-check` for the old ids, then `cat-file --batch` for the ids to read. It follows this protocol:
   - **Check.** Each reply line must be `<id> blob <size>` for the requested id, or `<id> missing`. Only an id whose size is at or below the diff input limit, or equal to a fingerprint size, is read.
   - **Read.** Each reply must start with the header `<id> blob <size>`, with the requested id and the size of the check. The capture then reads exactly that many bytes and one line feed.
   - **Id check.** The capture computes `sha1("blob <size>\0" + bytes)`, or `sha256` when `extensions.objectFormat` is `sha256`, and compares it with the old id from the private index.
   - **Results.** `<id> missing` and a digest that is not equal give that entry `null` facts and `text_omitted: "changed_during_capture"`, with `status: "partial"`. Any other answer gives `status: "error"`, `reason: "git_failed"`: a header with another id, type or size, a reply that ends early, a line that is not in the protocol, or a nonzero exit code. Git answers `missing` with exit code 0 (observed with git 2.54), so the exit code alone does not show a missing object.

   Thus a blob that a process changed in the clone object store cannot reach the output.

For each record:

- **Deleted entry.** Its name, its old mode and its old id come from the private index, which was built before the agent started and is in the private directory. It needs no live parent, so the deletion of a whole directory gives one `deleted` entry for each file.
- **New side.** The reader opens the path. When a parent part cannot be opened as a safe directory, the entry is dropped, because git may have read its name through a link. It is counted in `omitted_files`, with `status: "partial"`, `reason: "changed_during_capture"`. When the last part is refused or missing, the entry is listed with `text_omitted: "changed_during_capture"` and `null` facts. A permission error gives `text_omitted: "unreadable"`, with `status: "partial"`, `reason: "unreadable_paths"`.
- **Kind and change.** The kind of the new side comes from the reader. The kind of the old side comes from the old mode: `100644` and `100755` are `file`, `120000` is `symlink`. A `D` record is `deleted`. An `M` or `T` record is `modified` when both kinds are the same, and `type_changed` when they are not. Thus a link changed to another link is `modified`, with no text.
- **File and directory replacements.** Git reports a file replaced by a directory as `D <name>` and one `added` record for each new file below it. It reports a directory replaced by a file as `D` for each old file below it, and `added` for the new file. Each record is its own entry, with its own checks.

**Texts.** The capture builds each text in Python from the buffers of the entry:

- **Eligible entries.** Both sides that exist are regular files; each side is at or below the diff input limit (1 MiB) and at or below 20,000 lines; neither side is binary; both sides are valid UTF-8; and the path has no control character (U+0000 to U+001F, or U+007F). Otherwise the entry gets `binary`, `too_large`, `not_utf8`, `not_a_file` or `control_name`. Reason for `control_name`: a line feed in a path would change the structure of the patch.
- **Lines.** Both sides are split at each `\n`, and one `\r` before it is removed. The empty part after a final `\n` is not a line. Thus a file with CRLF line ends and its LF blob compare by their lines.
- **Git mode** `patch`: `difflib.unified_diff(old, new, "a/<path>", "b/<path>", n=3, lineterm="")`, with `/dev/null` for a missing side, joined with `\n`. `lineterm=""` is required: with the default, the join adds an empty line after each control line (observed with Python 3.14). An added file gives only `+` lines, and a deleted file only `-` lines. When the lines are equal (a mode-only or line-end-only change), the entry gets `text_omitted: "no_text_change"`.
- **Patch use.** The patch is for review and for a judge. It is a diff of lines without their line ends, so it does not show a missing final line feed or a change of line ends, and `git apply` may refuse it. It is not meant to be applied.
- **Files mode** `content`: the full decoded text of the new side.
- **Links.** A symbolic link never gets text, and its target is never read.

### Output schema

On success, `output["workspace"]` holds this object. The same object goes into the private report of a failed run.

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
     "patch": "--- a/old.txt\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-first\n-second"},
    {"path": "src/app.py", "change": "modified", "kind": "file", "size": 1234, "sha256": "…", "binary": false,
     "patch": "--- a/src/app.py\n+++ b/src/app.py\n@@ -10,3 +10,3 @@\n…"}
  ]
}
```

- `mode`: `git` or `files`. In files mode, an entry has `content` instead of `patch`.
- `status`: `ok`, `partial` or `error`. An `error` object has an empty `files` list. `reason` is `null` for `ok`.
  - **`partial` reasons**, in priority order: `changed_during_capture` (the reader refused a part, or a blob id did not match), `unreadable_paths` (a permission error), `timeout` (the time limit came during the text step). When more than one cause applies, the first one in this order is used. Reason: the first two say that entries can be missing, and the operator must see that first.
  - **`error` reasons:** `unsafe_platform`, `unsafe_storage`, `baseline_failed`, `guard_incomplete` (a credential file exists but cannot be fingerprinted), `git_unsafe`, `git_failed`, `changed_during_capture` (the root changed), `timeout` (the time limit came during the listing) and `internal_error`.
  - The reasons are fixed codes. Raw git stderr and raw exception text are never used.
- `change`: `added`, `modified`, `deleted` or `type_changed`. `kind`: `file`, `symlink` or `other`. Tracked submodules are not captured, so no entry has a git link kind.
- `size` and `sha256` come from the reader buffer of the new side. They are `null` for a deleted entry, for another kind, for a credential copy, for a refused or unreadable entry, and for an entry whose old blob could not be checked. `sha256` is also `null` above the 64 MiB hash limit.
- `binary` is set for a regular file, from the new side or, for a deleted file in git mode, from the checked old side. It is `null` when there is no buffer to check. It is also `null` for each entry with `null` facts, also when a new-side buffer exists: a credential copy, an entry whose old blob could not be checked (`missing` or another digest), and an entry with no copy-guard decision at the time limit. Reason: a check that the guard needs did not finish, so no fact of that entry is published.
- `text_omitted` is set when an entry has no text. The values are `binary`, `not_utf8`, `too_large`, `budget`, `timeout`, `credential_copy`, `changed_during_capture`, `unreadable`, `no_text_change`, `control_name`, `deleted` (files mode) and `not_a_file`.
- **Counts.** `total_files` counts the change records after the exclusions: the git records, or the changed entries of files mode. It includes the records that are dropped later. `omitted_files` is `total_files` minus the number of entries in `files`. It covers `max_files`, the budget, names that are not valid UTF-8, and dropped records.
- **Names.** A path that is not valid UTF-8 is not listed. JSON cannot hold raw bytes, and a lossy name can mislead.
- **Span metadata.** When capture is on and LLM Observability is enabled, `_task_body` calls `LLMObs.annotate(metadata={"workspace_capture": …})` while the task of the row runs, on success and on failure. The summary holds only fixed codes, booleans and integers: `mode`, `status`, `reason`, `truncated`, `total_files`, `omitted_files`, `run_failed`, and, after a failure, `report`: `written`; `not_written` when the report of a capture with entries could not be written; or `none` when the capture has no entries (for example on a refused platform), because then no report is attempted. The Airedale tests prove only this call site: the arguments of the call, and that it happens while the task runs. ddtrace then adds the metadata to the active experiment span and merges it with other metadata (observed: `ddtrace/llmobs/_utils.py:801-805` at v4.17.2). The tests do not check the final span, because the test service of the repository replaces `LLMObs` (observed: `tests/conftest.py:351-366`). With ddtrace retries, each attempt annotates the same span, and the last attempt wins for each key. Airedale runs with no retries (observed: `AGENTS.md:765`).

### Limits, binary files and truncation

- **Measure.** `max_bytes` and `max_file_bytes` count the characters of `json.dumps(value, ensure_ascii=True)`. ddtrace measures the event size the same way (`len(safe_json(event))`, with `ensure_ascii=True`; observed: `ddtrace/llmobs/_writer.py:1204-1218`, `ddtrace/llmobs/_utils.py:331-343` at v4.17.2). Experiment spans store the output as a structured value, not as a second JSON string (observed: `ddtrace/llmobs/_llmobs.py:3401-3402, 3536-3546`).
- **Why the limits are small.** ddtrace replaces both input and output of a span event with a "dropped" text when the event reaches 5,000,000 bytes (observed: `ddtrace/internal/evp_proxy/constants.py`, `DEFAULT_EVP_EVENT_SIZE_LIMIT = 5_000_000`; `_truncate_span_event` in `ddtrace/llmobs/_writer.py:1235-1240`). The answer and the tool calls share that event, and tool call results have no limit today (observed: `src/airedale/harness/base.py:108-116`). The default of 262,144 is about 5% of the limit. The evaluators get the output in process, so a dropped span output does not change the score.
- **Fixed limits.**
  - **Hash limit, 64 MiB.** No `sha256` above it, so that one large file cannot use the capture time.
  - **Diff input limit, 1 MiB and 20,000 lines per side.** No text above it. One `difflib` call cannot be stopped by the time limit, so its input is bounded instead. With Python 3.14 on the planner machine on 2026-12-07, 20,000-line inputs took less than 0.1 seconds (21 changed lines, all lines changed, and repeated lines). A one-line fix in a 100 KiB file is well within the limit.
  - **Old-side reads.** An old blob is read only when its size from `cat-file --batch-check` is at or below the diff input limit, or equals the size of a fingerprint.
  - **Fingerprint reads.** At most 1 MiB for each credential file (see "Copy guard").
- **Binary rule.** A side is binary when its first 8,000 bytes hold a NUL byte. This is the default rule of git (observed: `buffer_is_binary`, `xdiff-interface.c:194-200` in [git v2.43.0](https://github.com/git/git/blob/v2.43.0/xdiff-interface.c)). A binary file is listed with its facts and `binary: true`, and never gets text.
- **Bounded output of git.** The listing commands are read as streams. The capture keeps the first `max_files` records in path order (a bounded heap over both streams), after the exclusions and the name check, and it only counts the others. `cat-file --batch` is read for the exact sizes of its check, with the bounds above. The baseline keeps only the git link paths and one count, not a listing of the repository.
- **Fill order.**
  1. The capture sorts entries by path (byte order of the UTF-8 path). While it fills, it measures the object as if `status`, `reason` and each `text_omitted` had their longest code, the counts had 20 digits, and the `files` list held the entries added so far. This is the same serializer as `capture_envelope_bound`. Thus a later change, for example a time limit that turns `ok` into `partial` and `budget` into `timeout`, can never make the object longer than `max_bytes`. The real values are written at the end.
  2. It adds listing entries without text, up to `max_files`, while the measure stays at or below `max_bytes`.
  3. In path order, it adds each eligible text whose encoded length is at or below `max_file_bytes` and fits the remaining budget. A text that does not fit gets `too_large` or `budget`, and the capture goes on with the next file. When the remaining budget cannot hold an empty text field, it stops the text step, and each remaining file gets `budget`.

  Names come before texts, so each listed change has at least its name. Texts are complete or absent, never cut: a cut patch can mislead a judge about the end of a file. `truncated` is `true` when a limit removed an entry or a text.
- **Capture time.** The whole capture (baseline excluded) has a fixed limit of 60 seconds. The capture checks the limit between operations, and it stops its git processes when the limit comes. A single file system call that blocks (for example a read on a hung network file system) cannot be stopped, so the limit is best effort for such a call.
  - A limit during the listing gives `status: "error"`, `reason: "timeout"`.
  - A limit during the text step keeps the listing. Each entry that had no final text result gets `text_omitted: "timeout"`, and the entries with a final result (for example `credential_copy` or `not_a_file`) keep it. An entry with no copy-guard decision yet also gets `null` facts (see "Copy guard"). The status is `partial`, with the priority above.

  The limit does not stop one running `difflib` call (see the diff input limit) or the baseline, which runs before the agent starts. The limit is fixed and not a setting: with the file limits, a capture that needs more time is far beyond what the output can hold. The capture time is not part of the run limit (`timeout_seconds`, `--run-timeout`). That limit is for the agent run.

### Success, error, timeout and cancellation paths

| Run outcome | Capture | Where the capture goes | Run result |
|---|---|---|---|
| Success | Yes | `output["workspace"]` and the metadata summary | Same answer, usage and tool calls. A capture failure gives `status: "error"` and never fails the run. |
| Runner error (`Exception`) | Yes | Private report and metadata summary | The same error object is raised again. `experiment_task` makes it safe as today. Row output stays `None`. |
| Timeout (`RunTimeoutError`) | Yes, after the runner has stopped | Private report and metadata summary | The same `RunTimeoutError`, with the same text. `elapsed` is measured before the capture. |
| Cancellation, `KeyboardInterrupt`, `SystemExit` | No | Nothing | The same exception continues. |

- **Why not in the output for a failed run.** To return an output for a failed run, the task must not raise. Then the row has no error, and the summary, the score gate and `--fail-fast` change (observed: `AGENTS.md:692-694`). The span metadata of a failed run must not hold raw text (see Constraints).
- **Private report.** The report is `workspace-run-<time>-<id>.json` (mode `0600`). It is written only when the capture has at least one entry, as the pi report is written only when it has something to say (observed: `AGENTS.md:763`). It is created through `open_private_report`, with the same directory rules as the pi and Claude reports. Airedale logs one fixed line with the file path. When `open_private_report` raises for a capture with entries, no file is written, Airedale logs a fixed warning, the summary says `report: "not_written"`, and the capture is discarded. On Windows it always raises, because `os.open` has no `dir_fd` there (observed: `src/airedale/private_report.py:28, 48-49`). But on Windows the capture object has no entries (see "Platforms"), so no report is attempted and the summary says `report: "none"`.
- **Why no capture on cancellation.** The matrix discards partial results after an interrupt (observed: `src/airedale/experiment.py:316-318`). A capture would also delay the shutdown by up to 60 seconds, and the cell cleanup grace is 30 seconds (observed: `src/airedale/experiment.py:97`). A cancellation during the capture stops the git processes and goes on.
- **Error object.** The capture runs outside any `except` block. Thus no capture exception becomes the `__context__` of the run error, in the same way as in `experiment_task` (observed: `src/airedale/experiment.py:388-399`).
- **No failure of the capture replaces the run outcome.** A failure of the baseline, of the capture, of the report, of the annotation or of the recorder cleanup is caught. It gives a fixed reason (`baseline_failed`, `internal_error`) or a fixed warning. The run still runs after a baseline failure, and its result or error stays the same.

### Workspace retention

Retention of whole workspaces (`--keep-workdirs` or a config key) is **not in scope**. [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36) already proposes `--keep-workdirs` together with `--out DIR`. Retention changes the cleanup contract of `WorkspaceManager`: `aclose()` deletes the whole cache root (observed: `src/airedale/workdir.py:88-102`), so a kept worktree must move out of the cache or stop the cleanup. The bounded capture covers the inspection need of this issue.

## Edge cases and invariants

### Invariants

- No path under an exclusion is listed, read for content, or put into a text, in both modes. Git never hashes it, because the same rule is a pathspec on each git command, and each excluded tracked name of another spelling is also in the `pathspecs` file. Only the internal inventory passes see excluded names, and `diff-files` can report an excluded tracked name of another spelling from its file status, which Python drops. Git can still read an excluded control file (`.gitignore`, `.gitattributes`), which can change which other paths it reports but never gives output bytes.
- Each output byte of a new side comes from one read of the safe reader, and each output byte of an old side from one blob read whose id Airedale checked. The facts, the copy guard and the text of an entry use the same buffer.
- No value that comes from a credential copy (content, text, size, `sha256` or binary flag) goes to the output or the report. No fact or text of an entry is published before the copy-guard decision of that entry.
- The baseline and the capture do not change `HEAD`, the real index, `info/exclude` or the files of the workspace.
- The capture does not change the run outcome. A success stays a success. A failure raises the same error object with the same text.
- Without capture configuration, the output has the same four keys, and the spans and logs do not change.
- The `json.dumps(workspace, ensure_ascii=True)` length is never above `max_bytes`.
- The capture git commands read only the private configuration snapshot, which defines no filter, diff driver, hook or `fsmonitor` command. No git command runs when the check of the configuration fails.
- No inherited `GIT_*` variable reaches a git command of the capture.
- No link is followed, and no path part that was replaced between its check and its open is read. Thus no byte and no name from outside the workspace directory reaches the output or the report through a swap. Content that is in the workspace when the reader gets to it is workspace content.
- No raw git stderr and no raw exception text goes to the output, the metadata or a log. The log lines use fixed text and `exception_summary`.
- The content of a failed run goes only to the private report.

### Edge cases

- **Agent commits, resets or switches branches.** The capture compares the final files with the baseline index, so committed changes are captured as file changes. The commit history is not captured. A change that the agent puts in `git stash` is not in the files, so it is not captured.
- **Agent changes `.gitignore`.** Git reads ignore rules at the capture. A new file that a new rule hides is not captured. The `.gitignore` change itself is captured.
- **Agent breaks the clone.** When the object directory of the clone is gone, the object store check gives `status: "error"`, `reason: "git_failed"`, before the check of the configuration. When one old blob is gone, `cat-file` answers `missing`, and that entry gets `changed_during_capture`. The run result does not change. A change to the `.git` file or to the git directory of the worktree has no effect, because the capture uses the private git directory and the recorded object directory.
- **Agent changes a blob in the clone object store.** The id check of the old side finds it, and the entry gets `changed_during_capture`.
- **Empty baseline** (an empty tree, or setup steps that remove all tracked files). The refresh is skipped, and new files are still `added` entries.
- **Tracked submodule.** It is not captured: not its commit, not its content. No git command checks it, so its own configuration is never read.
- **Link changed to another link.** The entry is `modified`, with no text.
- **Path with a control character.** The entry is listed, with `text_omitted: "control_name"`.
- **Excluded control file.** An excluded `.gitignore` can still hide another, non-excluded file from the capture. Its own content never goes to the output.
- **Excluded tracked name of another spelling (macOS).** A decomposed tracked name below a composed `exclude` entry is not hashed, because its exact bytes are in the `pathspecs` file. `diff-files` can report it from its file status; Python drops the record.
- **Cache base through a link.** An `XDG_CACHE_HOME` that is a link from a temporary directory to a safe directory is accepted. Git and Python then use only the canonical base, so a change of the link after the check, also before the creation, has no effect.
- **Unicode forms on macOS.** A decomposed name and its composed form are one file on macOS file systems, and the capture shows the composed form (see "Name form"). On Linux they are two files, and the capture shows both.
- **Whole directory deleted.** Each tracked file below it is a `deleted` entry, from the private index.
- **File replaced by a directory, or a directory by a file.** One `deleted` entry for each old file and one `added` entry for each new file, each with its own checks.
- **Untracked nested repository.** It is one `kind: "other"` entry with no content.
- **Type change** (for example a symbolic link replaced by a file). The entry is `type_changed`, with no text.
- **Large file with a small change.** A one-line fix in a 100 KiB file gets its patch. A file above the diff input limit gets `too_large`.
- **Mode change only, or line ends only.** Git reports `M`, and the entry gets `text_omitted: "no_text_change"`.
- **FIFO, socket or device file.** Files mode lists it as `kind: "other"` and never reads it. A FIFO swapped in between `stat` and open does not block the open, and the identity check refuses it. Git does not list such files.
- **Repository with a clean filter** (for example Git LFS). The private configuration defines no filter. A file that the run touches is compared without its filter, so it can show as `modified` with its raw content. A file that the run does not touch does not show.
- **Symbolic link.** It is never followed or entered. It is listed as `kind: "symlink"` with no text.
- **Directory replaced during the capture.** A link at the `stat` is a link entry. A link or another real directory put in between the `stat` and the open is refused. Any swap after the open has no effect. A refused entry is dropped (parent part) or gets `changed_during_capture` (last part), and the capture is `partial`. A real directory moved in before its `stat` is workspace content.
- **Workspace root replaced or moved.** The root identity check at the start of the capture gives `status: "error"`, `reason: "changed_during_capture"`, before any other read.
- **Mount in the workspace.** The reader does not enter a directory on another device. A bind mount of the same file system is not found.
- **Hard link to a file outside the workspace.** The agent made it, so it is a file of the workspace, as a copy is. It is captured as agent content. Only the copy guard checks it.
- **Large generated trees** (for example `node_modules` in files mode). Entries after `max_files` are counted in `omitted_files`. The `exclude` setting removes such trees, and in git mode git does not even list them.
- **Agent processes that continue after the run.** They can change files during the capture. The reader keeps each read inside the workspace. A change that git saw but the reader did not gives the reader's bytes, so the facts and the text stay consistent with each other.
- **Concurrent runs on one clone.** Each run has its own private directory. The capture writes no object, and the baseline only adds objects to the shared store, which git does safely (inference). The capture does not take the clone lock, so `--jobs` runs do not wait on each other.

## Alternatives considered

- **Temporary commit as git baseline.** Rejected. The agent would see an extra commit in `git log`, and the setup changes would stop showing as uncommitted changes. A commit also runs the commit hooks and the signing configuration of the repository.
- **`git stash create` as git baseline.** Rejected. It does not include untracked files, so a file from a `write` step would be missing from the baseline.
- **Diff against `ref`.** Rejected. The setup steps would show as agent changes.
- **`diff.ignoreSubmodules=all` in the private configuration.** Rejected. Plumbing commands ignore it: with it, `add -A` and `diff-files` still checked a tracked submodule and ran a command from its configuration (observed with git 2.54). The capture uses `--ignore-submodules=all` and git link exclusions instead.
- **A listing of the whole baseline in memory.** Rejected. For a large repository it uses much memory. The private index already holds the old mode and id of each tracked path, and `diff-files` gives them for the changed paths only.
- **One `cat-file --batch` call with no check first.** Rejected. Git writes the whole object after the header, so a large object could not be skipped without stopping the process. The check gives each size first.
- **NFC names on every platform.** Rejected. On Linux, git keeps names as they are, so Python and git would match different paths.
- **A copy of the real index as the baseline index.** Rejected. A split index depends on a second file, and the real index format comes from the user configuration. An index built with `read-tree` and `add -A` in the private directory has one known format.
- **Patches from git (`diff-index -p`, one call per path) with a blob check.** Rejected. Git reads the patch sources from the clone object store, which a sandboxed agent can write, and a pathspec can match more than one record (for example a file replaced by a directory gives two patches). Building the text in Python from the two checked buffers removes both problems and the extra git calls.
- **`git add -A` and `diff-index --cached` at the capture.** Rejected. They write blobs of every changed file and need the baseline tree from the shared store. `diff-files` and `ls-files --others` on a private index give the same names with no write to the shared store.
- **Python walk in git mode.** Rejected. It would have to copy the git ignore rules, and it would walk build and dependency trees.
- **A private git repository for files mode.** Rejected. Empty-directory runs do not need git today, and git ignore rules would apply to a workspace that has no repository.
- **List the filter drivers, override them and check the overrides.** Rejected. A process can add a new driver between the check and the command.
- **The private git directory in the system temporary directory.** Rejected. A sandboxed agent can write there.
- **Create the storage through the original base name.** Rejected. The name can go through a link that the agent changes between the check and the creation, so `mkdir` would make a directory in the refused place (seen by the Reviewer in a local test).
- **Open each part of the canonical base from `/` with `O_NOFOLLOW`.** Rejected. It protects only against a writer outside the sandbox, which the trust model already excludes, because no part of the canonical base is in a refused place. And a macOS sandbox on the planner machine refused to open `/Users` as a directory, while it allowed the full path (observed on 2026-12-07), so such a walk would stop the capture in that sandbox.
- **A configuration without a check.** Rejected. A wrapper around git can drop or add configuration variables (the shim on the planner machine dropped all `GIT_CONFIG_*` variables).
- **A safe reader for Windows with `CreateFileW` and `GetFinalPathNameByHandleW`.** Rejected. These functions open by full path and check names, not directory bindings, and NTFS can have case-sensitive directories (see "Platforms").
- **A Windows reader with the native NT functions.** Rejected for this change. It can be correct, but it is a large `ctypes` layer that only the Windows CI job can check. It is a follow-up.
- **Use `0` for a missing `O_NOFOLLOW`.** Rejected. It removes the protection without a sign.
- **`lstat`, then `os.open(<full path>, O_NOFOLLOW)`.** Rejected. A parent replaced between the two calls makes the open read outside the workspace (reproduced on macOS on 2026-12-07).
- **Exclude all of `.claude/skills/` and `.codex/skills/`.** Rejected. It hides agent changes to skills that the repository ships.
- **Exclude directories that hold the staged marker file.** Rejected. An agent can make any number of such directories, so the git command line would have no bound. The staged names come exactly from the configuration, and skills hold no credential.
- **Unicode case folding for exclusions.** Rejected. Git folds only ASCII letters, so Python and git would match different paths.
- **Glob patterns in `exclude`.** Rejected. Git pathspec globs and Python globs have different rules.
- **Capture in span metadata only.** Rejected. The evaluators get only `output_data`, so the future judge input of [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38) could not read it.
- **An output for failed runs** (catch the error and return a dictionary). Rejected. It changes failure behavior: the row error, the summary, the score gate and `--fail-fast`.
- **Full capture in span metadata for failed runs.** Rejected. It breaks the rule that keeps the raw text of a failed run out of LLM Observability.
- **A local artifact file for every run instead of the output.** Rejected. Local export belongs to [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36).
- **Capture on by default.** Rejected. It changes the output of all scenarios, sends repository content to LLM Observability without a request, and adds git work to every run.
- **Cut texts that are too large.** Rejected. A cut patch can mislead a judge.
- **Capture time as a setting.** Rejected. The file limits already bound the useful result.
- **Capture on cancellation.** Rejected. The results are discarded, and the capture would delay the shutdown.
- **Workspace retention in this change.** Rejected and deferred to [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36), as explained in the retention section.

## Assumptions and risks

### Assumptions

- **The agent CLIs write no other harness files into the workspace.** Observed: the Airedale code writes only the Codex home and the staged skills there (a search for write calls in `src/airedale/harness/*.py` and `src/airedale/skills.py` on `025265f`). Not verified: what Claude Code, the Codex app-server and pi write in `cwd` themselves. Check: one live run for each engine with an empty task and capture on; expect no entry. If it is false: a new harness path that holds a credential is added to the exclusion list in the same change; any other path stays visible as a change and is documented. This cannot reverse the design.
- **The git of CI and of the users is 2.32 or later.** Observed: git 2.54 on the planner machine, and git 2.56.1 on the `ubuntu-latest` runner image (actions/runner-images readme, read on 2026-12-07). An older git gives `git_unsafe` from the version check of the preflight, before any capture command. The test jobs print the git version (see the plan).
- **The git executable and any wrapper around it are trusted** to give every subcommand the same environment and the same git (see "Trust contract"). The check of the configuration finds extra configuration from any scope. It cannot prove more about a wrapper.
- **Git composes names on macOS when `core.precomposeunicode=true`.** Observed on macOS with git 2.54 (2026-12-07): `git init` set it in the repository configuration, `ls-files` gave the composed form of a decomposed name, and composed and decomposed exclusion pathspecs both matched. A test pins this, so a git that changes it makes the test fail.
- **Git folds only ASCII letters in an `icase` pathspec.** Observed: ASCII case variants matched (git 2.54, 2026-12-07), and a review saw `CAFÉ` kept with an exclusion `café`. A test pins both results, so a git that folds other letters makes the test fail.
- **ddtrace keeps the same size rule and output handling.** Observed at the pinned `ddtrace==4.17.2` (`pyproject.toml:22`). A ddtrace upgrade must check the size limit, the output path and the metadata merge again.

### Risks

- **Agent-planted git configuration runs a command during the capture.** Mitigation: the capture git commands read only the private snapshot, which is in a checked place outside the write area of a sandbox; the configuration is checked before each command; and the git processes stop at the time limit. Residual risk: an agent process without a sandbox runs as the user and can write the user cache directory. Such a process can already run any command, so the capture gives it no new power.
- **The LLM Observability event is too large.** The capture and large tool call results together can reach 5,000,000 bytes. Then ddtrace drops the span input and output. Mitigation: a 2,000,000 maximum and a 262,144 default. The score does not change, because the evaluators get the output in process.
- **Repository content goes to LLM Observability.** Mitigation: the capture is off by default and is turned on per scenario. The README says that `output.workspace` holds file content.
- **The agent writes a secret into a workspace file.** Only exact copies of the known `auth.json` files are blocked. The answer and the tool call results already carry the same risk. The README states this limit.
- **No capture on Windows.** A user who needs it on Windows gets `unsafe_platform`. Mitigation: the README states it, and the follow-up adds a Windows reader.
- **Baseline cost on a large repository.** The baseline hashes each tracked file once, before the agent starts. Mitigation: it happens once per run, and the capture itself only refreshes stats and reads the changed files.
- **Escalation:** none. Each choice stays inside the current trust model and the current opt-in configuration model.

## Success criteria

Each check runs offline in `uv run pytest`, unless the check type says otherwise.

- **Config** [unit test]: `capture = true`, a table, `false` and no key. Expect a `ConfigError` for another type, an unknown key, an out-of-range value, `max_file_bytes` above `max_bytes`, each of the `exclude` entries `""`, `.`, `./`, `/abs`, `a/../b`, `a//b`, `a/./b`, `foo\bar` and a NUL character, a 65th entry, an entry of 256 bytes, exclusion pathspecs above 16 KiB, and an `exclude` list whose object without entries does not fit `max_bytes` with the longest codes. Expect `./node_modules/` to become `node_modules`, and a scenario `workdir` to replace `[defaults.workdir]` with its `capture`.
- **Git baseline** [unit test, real git]: a worktree with `write`, `restore` and `remove` steps, then agent edits, additions and deletions. Expect only the agent changes, with patches, and no setup change.
- **Agent view** [unit test, real git]: expect the same real index bytes, `HEAD` and `info/exclude` before and after the baseline and the capture, and the same `git status --porcelain` after the baseline as without capture.
- **Files mode** [unit test]: an empty workspace with a `write` step, then agent changes. Expect added and modified text files with `content`, `size` and `sha256`; a binary file with `binary: true` and no text; a deleted `write` file as `deleted`; a change above the hash limit (patched lower for the test) found by size or modification time; a link changed to another link as `modified` with no text; and `.git` entries (directory, file, link) not listed.
- **Exclusions** [unit test, both modes]: a Codex home with `auth.json`, staged skill directories, an `exclude` entry (also one that holds tracked files), and an ASCII case variant of the Codex home name. Expect none of them in the capture. Expect none in a record of `add`, `diff-files` or `ls-files --others`: each git command gets the exclusion pathspecs (a git wrapper logs the arguments). The two internal inventory passes (`ls-files -s`) and the reads of control files are allowed. On macOS, expect a tracked name that the baseline tree holds in decomposed form, below a composed `exclude` entry and changed by a setup step and by the agent, to be absent from the capture; expect its exact bytes in the `pathspecs` file, and its blob in the private index after the baseline to be the blob of the tree (git did not hash it); a `diff-files` record of it is allowed and dropped by Python. Expect a non-ASCII case variant of an `exclude` entry to stay in the capture, in both modes. On macOS, expect a decomposed name below a composed `exclude` entry, and a composed name below a decomposed `exclude` entry, to be excluded in both modes, and other decomposed names to be shown in composed form while the reader opens them by their native name. On Linux, with `core.precomposeunicode=true` in the repository configuration, expect a composed and a decomposed name to be two entries, and an `exclude` entry to match only its own form. Expect an excluded `.gitignore` whose rule hides another file: that file is absent (git applied the rule), and no byte of the `.gitignore` is in the output. Expect an agent change to a repository-provided `.claude/skills/<other>` file in the capture.
- **Copy guard** [unit test, both modes]: a copy and a hard link of an operator `auth.json`, a refreshed copy in the Codex home that the agent copies elsewhere, and a `write` step with a non-canonical `source` path that places a CRLF copy of an operator `auth.json`, which the agent then deletes (git mode, `core.autocrlf=true`). Expect each listed with `text_omitted: "credential_copy"` and `null` facts. Expect neither the credential bytes nor the hex `sha256` in the output or the report. Expect the buffer that the guard checked to be the buffer that the text and the facts use (an instrumented reader). Expect an operator `auth.json` that exists but cannot be read, one above 1 MiB, and a Codex home `auth.json` at the capture that is a link, cannot be read or is above 1 MiB, each to give `status: "error"`, `reason: "guard_incomplete"`, with no entries. Expect a modified file whose old blob is `missing` or has another digest to have `size`, `sha256` and `binary` all `null`, although its new side was read. Expect an exact copy of a fingerprinted file that is larger than the retained bytes to be found by its digest: the diff input limit is patched to 4 KiB in this test, and the fake credential is 16 KiB, below the 1 MiB fingerprint bound. With the default limits, a fingerprinted file is never larger than the retained bytes, so the test needs the lower limit.
- **Private git directory** [unit test, real git]: planted commands in the clone write marker files: filter drivers (`clean` and `process`, one with a dotted, mixed-case name) with a matching `.gitattributes`, `core.fsmonitor`, `diff.external`, and a `post-index-change` hook in the clone hooks and through a planted `core.hooksPath`. A positive control with a normal git command shows that each planted command runs. Also, a test hook adds a new filter driver to the clone configuration and to `.gitattributes` right before each git command of the baseline and of the capture. A default user ignore file, a user ignore file set with `core.excludesFile`, and a default user attributes file under the test home must have no effect, and each command after the preflight must get the private environment with `GIT_ATTR_NOSYSTEM=1`, while each preflight command gets the inherited environment with no `GIT_*` variable. A tracked submodule has a `core.fsmonitor` command in its own configuration, with a positive control that shows a normal `git add -A` runs it. Expect no marker file from the baseline or the capture, and no entry for the submodule.
- **Clean environment** [unit test, real git]: around the recorder calls only, the test sets `GIT_DIR` and `GIT_INDEX_FILE` to another repository, `GIT_CONFIG_PARAMETERS` with a planted filter, and `GIT_EXTERNAL_DIFF` to a marker script. Expect the same capture as without them, and no marker file.
- **Configuration check** [unit test, POSIX]: the test home has a user git configuration with a marker key. A `git` wrapper that drops `GIT_CONFIG_GLOBAL`, a wrapper that drops `GIT_CONFIG_NOSYSTEM` and sets `GIT_CONFIG_SYSTEM` to a file with a marker key, and a wrapper that adds `GIT_CONFIG_PARAMETERS` each give `status: "error"`, `reason: "git_unsafe"`, with no git command after the failed check (the wrapper logs each subcommand). A fake git that reports version 2.31 gives `git_unsafe` from the preflight, before any capture command.
- **Storage location** [unit test, Linux and macOS]: with the real cache selection and the real list of refused places, an `XDG_CACHE_HOME` inside the temporary directory, a `HOME` inside it with no `XDG_CACHE_HOME`, and a cache base that is a link into it, each give `status: "error"`, `reason: "unsafe_storage"`, with no file made in the refused place and no git command. With the refused places patched to a test temporary directory, so that a base outside it can pass: first expect a base with a normal `airedale` directory to work; then, with the same base, expect a `<base>/airedale` that is a link into the refused directory to give `unsafe_storage`, so the refusal comes from the check of the child. An existing `<base>/airedale` with group or other access, or of another owner, also gives `unsafe_storage`. Expect a base given through a link inside the refused directory, whose real path is outside, to work, with each private path in the git environment and in the private configuration starting with the canonical path. Expect a base link that a test hook changes to another target inside the refused directory, after the check and before the creation, to have no effect: the storage is made in the checked place, and nothing is made in the new target. A cache outside these places works.
- **Changes and texts** [unit test, real git]:
  - a one-line change in a tracked 100 KiB text file has its patch;
  - the deletion of a populated directory gives one `deleted` entry with a `-` patch for each file;
  - a file replaced by a directory and a directory replaced by a file give one entry for each record, each with its own text;
  - a symbolic link replaced by a file is `type_changed` with no text;
  - a mode-only change gives `no_text_change`;
  - with `core.autocrlf=true`, a CRLF file that did not change is absent, and a CRLF file that changed gets a patch with only its real line changes;
  - a file above the diff input limit gets `too_large`;
  - an untracked nested repository is one `kind: "other"` entry;
  - with `core.splitIndex=true` in the user configuration before the worktree is made, the capture still works;
  - after an empty baseline (an empty tree), a new file is an `added` entry;
  - a change inside a tracked submodule, and a new commit of it, give no entry;
  - a link changed to another link is `modified`, with no text;
  - a path with a line feed gets `control_name`;
  - the patch of a small known change is exactly the expected text, with no empty line after a control line;
  - a file above 20,000 lines gets `too_large`.
- **Verified bytes** [unit test, real git]:
  - a test hook changes a file between the git listing and the reader read: expect the reader's bytes in both the facts and the text;
  - a test hook makes a file grow, and in a second case shrink, during the reader pass: expect `changed_during_capture` and `null` facts;
  - a loose object of an old side replaced in the clone object store: expect `changed_during_capture`, `null` facts and no text for that entry;
  - one loose object of an old side removed: `cat-file` answers `missing`, and that entry gets `null` facts and `changed_during_capture`;
  - a fake `cat-file` that answers another id, another type, another size, a reply that ends early, or a nonzero exit code: each gives `status: "error"`, `reason: "git_failed"`.
- **Limits** [unit test]: changes above `max_files`, one text above `max_file_bytes`, and texts whose total is above `max_bytes` (for example 200 texts of 10 KiB to 64 KiB). Expect `status: "ok"`, the right `omitted_files`, `text_omitted` and `truncated`, whole texts only, and a length at or below `max_bytes`, also with non-ASCII text, in both modes.
- **Capture time** [unit test]: with a controlled clock, a time limit during the text step keeps the listing, gives `status: "partial"`, `reason: "timeout"`, `text_omitted: "timeout"` on the entries without a final result, and keeps `credential_copy` and `not_a_file`. A capture filled up to `max_bytes = 4096` and then stopped by the time limit stays at or below 4,096 characters. A prior `changed_during_capture` stays the reason when the time limit also comes. A time limit before the copy-guard decision of an entry gives that entry `null` facts and `timeout`. A time limit during the listing gives `status: "error"`, `reason: "timeout"`.
- **POSIX parent swap** [unit test, POSIX]: a test hook in the reader replaces a directory at one point of one read. The outside files hold a marker text. Run through a files-mode capture and through a git-mode capture, with these cases:
  - **Link before the `stat`.** In files mode, expect a link entry, never entered. In git mode, where git listed a file below the directory, expect that entry dropped and counted in `omitted_files`, with `status: "partial"`. In both modes, expect no marker text or outside name.
  - **Link between the `stat` and the open.** Expect the part refused (`changed_during_capture`), `status: "partial"`, and no marker text or outside name.
  - **Outside real directory between the `stat` and the open.** Expect the identity check to refuse it, with the same results.
  - **Link and outside real directory after the open.** Expect the inside content and no marker text or outside name.
  - **Boundary.** An outside real directory renamed in before the `stat` is read as workspace content, with its marker text.
- **POSIX swap under load** [unit test, POSIX]: a background thread puts, again and again for 2 seconds, the inside directory and a link to an outside directory at the same name, while files-mode and git-mode captures run in a loop. The outside directory never moves. Expect the marker text and the outside names in no result.
- **Root identity** [unit test, POSIX]: in the reader and in both capture modes, the workspace root is moved and replaced by a new directory at the same path after the baseline, and in a second case removed. Expect `status: "error"`, `reason: "changed_during_capture"`, and no other read (an instrumented reader).
- **Unsafe platform** [unit test]: each needed `os` function or flag patched to absent, and the Windows rule (`capture_supported()` patched to `False`, because a patch of `os.name` breaks other modules). Expect `status: "error"`, `reason: "unsafe_platform"`, and no read.
- **Success path** [integration test, real ddtrace `Experiment.run` through the `run_cell` fixture]: expect `output["workspace"]` in the row, and the `LLMObs.annotate` call with the summary while the task runs. This proves the call site only (see "Span metadata"). Without capture, expect exactly the four keys of today.
- **Runner error path** [integration test, real ddtrace]: a runner that writes a file and raises. Expect row output `None`; the same error object at the `safe_error` call (a spy) and the same sanitized row error as without capture; a `0600` report that holds the capture; a summary with only fixed codes and numbers; and a fixed log line. With `open_private_report` patched to raise for a capture with entries, expect no file, a fixed warning and `report: "not_written"`.
- **Timeout path** [integration test, real ddtrace]: a runner that writes a file and then blocks. Expect the same `RunTimeoutError` text, a capture after the runner was cancelled, and a report.
- **Cancellation** [unit test]: an outside cancellation. Expect no capture and the same `CancelledError`.
- **Capture failure** [unit test]: with a modified tracked file and the object directory of the clone deleted by the runner, expect a successful row with `status: "error"`, `reason: "git_failed"` from the object store check, no `config --list` call after it, and no git stderr in the output or the logs. A failure injected in the baseline still lets the runner run. Failures injected in the capture, the report, the annotation and the recorder cleanup each leave the run result or error unchanged.
- **Windows** [CI, `test-windows (py3.13)`]: the suite passes. A successful run, a runner error and a timeout, each with capture on, give a capture object with `status: "error"`, `reason: "unsafe_platform"` and no entries, with no call to the reader (a spy) and the run result unchanged. The failed runs write no report file and have `report: "none"`. The log shows the test ids and results of these cases.
- **Docs** [review]: the README and `AGENTS.md` describe the `capture` setting, the output schema, the metadata summary, the private report name, the platform rule, the private git directory, and the limits of the copy guard and of the reader.
- **Harness files** [manual live run, one per engine]: an empty task with capture on. Expect `status: "ok"`, `total_files: 0`, `omitted_files: 0` and `truncated: false`, or only paths that the docs list. A run that was not done does not prove this criterion.
