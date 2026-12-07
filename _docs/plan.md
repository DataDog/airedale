# Plan: capture the workspace changes of each run before cleanup

## Execution brief

- **Goal.** Implement `_docs/design.md` in draft PR [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88), on the branch `romain.marcadier/capture-workspace-changes`. The PR gets six `jj` commits:
  1. configuration (the existing local commit, updated);
  2. safe reader of the workspace;
  3. capture module;
  4. run wiring;
  5. docs;
  6. removal of the review documents.

  The design choices are closed. This plan only orders the work and names the check for each success criterion of the design.
- **Design version.** The plan follows the design file with sha256 `3f545b2f731fe066131b270e77c00dd6620220fb655e8b820d15448490102a84`. Step 1 checks that Romain approved this file before any code is written.
- **Order.** Each group ends with green tests and one commit, so the work can stop safely after each commit:
  1. configuration update;
  2. safe reader (POSIX, then Windows);
  3. capture module (exclusions, files mode, git hardening, git mode, limits, reports);
  4. run wiring;
  5. docs;
  6. full checks, live check, and removal of the review documents.
- **Riskiest steps.** These two steps have the most planted-attack tests:
  - **Step 4 (POSIX reader) and step 5 (Windows reader).** If one of them is wrong, the capture reads bytes or names from outside the workspace.
  - **Step 8 (git hardening).** If it is wrong, a command from the repository or agent git configuration runs during the capture.

  The Windows reader cannot run on the Implementer machine (macOS). Its logic is tested locally with a fake Windows API, and its real behavior only on the `test-windows (py3.13)` job (step 17).
- **Real git for the tests (required).** The capture fails closed when git ignores `GIT_CONFIG_GLOBAL` or `GIT_CONFIG_NOSYSTEM`. On the planner machine, the agent sandbox has a `git` shim that drops all `GIT_CONFIG_*` variables (observed on 2026-12-07). With that shim, every git-mode capture test gives `reason: "git_unsafe"`. Thus the Implementer runs the test suite with a real git binary first on `PATH` (step 2). The tests do not skip on a shim. They fail with a message that names the cause, so CI can never lose these checks without notice.

## Starting conditions

- Verified: `origin/main` is `025265f8546596b416bd9a069516e758535d1898`, and the PR branch head is `851d10b21d3781ce0de47f074259b8add28f4874`. Its files are `_docs/design.md` and `_docs/plan.md` (`gh api repos/DataDog/airedale/branches/...` and `gh pr view 88`, 2026-12-07).
- Verified: the configuration step exists as the local, unpushed commit `a8441dbbcf15793a3e9014a5f802f1032479c135`, on the local bookmark `local/workspace-capture-config`. Its parent is the older PR head `66d87434`. It adds the capture settings, the `exclude` check and the empty-object size check, and the suite passed after it (2,226 tests; Implementer report of 2026-12-07 11:12). Its empty-object check measures `reason: "unreadable_paths"`, but the longest reason is now `changed_during_capture` (22 characters). A Copilot thread on `_docs/plan.md` found this too.
- Verified: [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88) has 12 Copilot review threads, from 10:11, 10:38 and 11:37 (`gh api repos/DataDog/airedale/pulls/88/comments`). The design and this plan handle each of them. Step 16 answers each one.
- Verified: CI runs `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest`, on Python 3.11 to 3.14 on `ubuntu-latest`, and `uv run pytest` on `windows-latest` (`test-windows (py3.13)`; `.github/workflows/ci.yml:39-108`).
- Verified: the runner git is 2.56.1 on `ubuntu-latest` and `windows-latest`, which is above the 2.32 minimum for `GIT_CONFIG_GLOBAL` (actions/runner-images readmes and git 2.32.0 release notes, read 2026-12-07).
- Verified: the private git directory works with git 2.54. A planted filter and a planted hook in the clone did not run during `git add`, `git write-tree` and `git hash-object`. The listing, the patch and the `hash-object --stdin --path` id were correct. A normal `git add` in the same worktree ran the filter (planner experiment, 2026-12-07).
- Verified: the POSIX reader rules work with Python 3.14 on macOS. A link put in before the open of a directory is refused by the open, a swap after the open has no effect, another real directory put in between the `stat` and the open is found by the identity check, and a FIFO opens without blocking (planner prototype, 2026-12-07). An outside real directory renamed in before the `stat` is read as workspace content, because its `stat` and `fstat` match (Implementer test on macOS, 2026-12-07). The design treats it as workspace content ("Boundary of the reader").
- Verified: `tests/test_windows_job.py` tests `src/airedale/harness/windows_job.py` with a fake Windows API (`FakeKernel32`, line 29). The Windows reader tests follow this pattern.
- Verified: `run_cell` runs the real `experiment_task`, `WorkspaceManager` and ddtrace `Experiment.run`, with a fixed `ScenarioConfig(name="s1")` (`tests/conftest.py:372-410`). `ddtrace_experiment` sets `LLMObs.enabled = False` with a no-op `annotate` (`tests/conftest.py:329-369`).
- Verified: the configuration snapshot reads the user git configuration at the baseline. In the agent sandbox, an include in the global configuration of the user could not be read (observed on 2026-12-07). The capture tests therefore set `HOME`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `USERPROFILE` and `LOCALAPPDATA` to a temporary directory.
- Assumed: Romain approved the design file `3f545b2f...`. Step 1 checks this. If he did not approve it, stop: the issue stays at `design` until he does.
- Unknown: whether the Windows functions behave as documented on the runner. The check is step 17. If a test shows a read through a junction, follow the design: replace the Windows part of the reader with the refusal `reason: "unsafe_platform"` in a new commit, and run steps 15 to 17 again.
- Unknown: whether the `git` on the Implementer `PATH` applies `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_NOSYSTEM`. Read-only check in step 2.
- Unknown: which files Claude Code, the Codex app-server and pi write into the workspace by themselves. Step 19 checks this.
- Unknown: whether the Implementer machine has the credentials for step 19. Read-only check: `test -n "$ANTHROPIC_API_KEY"` (or a gateway configuration), `codex login status`, `pi --version`. If it does not, the Implementer reports `Live check: not run (<missing item>)`, and the Delivery Lead asks Romain to run the script of step 19 (about 5 minutes).

## Steps

### Prepare

1. Check the approval and move the local commit onto the PR head:
   - Check that `## Current documents` of the issue lists the design with sha256 `3f545b2f...` as approved, and that `_docs/design.md` on the PR head has this sha256.
   - Run `jj git fetch && jj rebase -s local/workspace-capture-config -d romain.marcadier/capture-workspace-changes@origin && jj new local/workspace-capture-config && uv sync && uv run pytest -q`.

   → expect the approval to be listed, the config commit to be on top of the PR head with no conflict, and all tests to pass.
   Proves: the work starts from the approved design head, with a green suite.
2. Check that the `git` on `PATH` reads the files that the capture gives it:
   - Run `printf '[airedale]\n\tprobe = yes\n' > "$TMPDIR/probe.gitconfig" && GIT_CONFIG_GLOBAL="$TMPDIR/probe.gitconfig" GIT_CONFIG_NOSYSTEM=1 git config --show-scope --get airedale.probe`.
   - If it does not print `global	yes`, use the real binary for all test commands of this plan, for example `export PATH="$(dirname "$(xcrun --find git)"):$PATH"` on macOS, and run the probe again.

   → expect `global	yes`.
   Proves: the git-mode tests run against a git that applies the private configuration, as the CI git does.

### Configuration update (commit `feat(config): parse workdir capture settings`)

3. Update the empty-object check of the local commit:
   - In `src/airedale/config/experiment.py`, keep the fixed lists of `status`, `reason` and `text_omitted` codes next to `capture_envelope(...)`. Measure the longest code of each list (`max(..., key=len)`), not a named code. The longest reason is then `changed_during_capture`, and a new code can never be missed.
   - Add a test to `TestWorkdirCapture`: an `exclude` list whose object fits with `unreadable_paths` but not with `changed_during_capture` raises `ConfigError`.
   - Run `uv run pytest tests/test_config_experiment.py tests/test_cli.py -k "TestWorkdirCapture or capture" -q && uv run pytest -q && uv run ruff check . && uv run pyright`, then `jj squash --into local/workspace-capture-config`.

   → expect all green and one config commit.
   Proves: the **Config** criterion of the design (the commit already has its other cases: `true`, a table, `false`, no key, the type and range errors, the 9 refused `exclude` entries and `./node_modules/`, the `[defaults.workdir]` replacement and exit code `2` with `--dry-run`).

### Safe reader (commit `feat(workdir): add a safe reader of the workspace`)

4. Create `src/airedale/workspace_reader.py` (Apache-2.0 and Datadog header, 2026) with the POSIX part:
   - **Root.** Open the root with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC`, record `(st_dev, st_ino)`, and keep the descriptor open until the reader is closed. `check_root()` opens the root again by path and compares.
   - **Parts.** Open one path part at a time with `dir_fd`:
     - directories with `O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC`;
     - files with `O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC`;
     - an `os.stat(..., dir_fd=..., follow_symlinks=False)` before each open and an `os.fstat` after it, with the same kind and the same `(st_dev, st_ino)`;
     - no entry into a directory whose `st_dev` is not the `st_dev` of the root.
   - **Listing.** `os.scandir(<descriptor>)`.
   - **Platform check.** `os.open in os.supports_dir_fd`, `os.stat in os.supports_dir_fd`, `os.scandir in os.supports_fd`, `os.O_DIRECTORY` and `os.O_NOFOLLOW`. A missing one gives `unsafe_platform`.
   - **Test hooks.** A test can run code at three points of one read: before the `stat`, between the `stat` and the open, and after the open.

   Create `tests/test_workspace_reader.py` with `TestPosixReader`, skipped on Windows → `uv run pytest tests/test_workspace_reader.py -k TestPosixReader -q` → expect these tests to pass:
   - **Parent swap.** The outside files hold a marker text. These cases follow "Boundary of the reader" in the design:
     - **Link before the `stat`.** The `stat` gives a link: expect `kind: "symlink"`, no open of it, and no marker text or outside name.
     - **Link between the `stat` and the open.** Expect the open refused by `O_NOFOLLOW` (`changed_during_capture`), and no marker text or outside name.
     - **Outside real directory between the `stat` and the open.** Expect the identity check to refuse it (`changed_during_capture`), and no marker text or outside name.
     - **Link and outside real directory after the open.** Expect the inside content, read through the descriptor, and no marker text or outside name.
     - **Boundary.** An outside real directory renamed in before the `stat` is read as workspace content, with its marker text. The test pins this result.
   - **Swap under load.** A background thread puts, again and again for 2 seconds, the inside directory and a link to an outside directory at the same name, while reads run in a loop. The outside directory itself never moves. Expect the marker text and the outside names in no result.
   - **Root identity.** The root is moved and replaced by a new directory at the same path. Expect `check_root()` to give `changed_during_capture`.
   - **Kinds.** A final link is refused (`ELOOP`), and a FIFO opens without blocking and is not read.
   - **Other file system.** With `os.stat` and `os.fstat` patched to give the same other `st_dev` for a directory, it is not entered.
   - **Unsafe platform.** With `os.supports_dir_fd` patched to absent, expect `unsafe_platform` and no read.

   Proves: the **POSIX parent swap**, **POSIX swap under load** and **Root identity** criteria on POSIX, and the POSIX part of **Unsafe platform**.
5. Add the Windows part to `src/airedale/workspace_reader.py`:
   - **API object.** A small object for the Windows calls: `CreateFileW`, `GetFileInformationByHandleEx` with `FileAttributeTagInfo` and `FileIdInfo`, `GetFinalPathNameByHandleW` and `CloseHandle`. It uses `ctypes`, as `src/airedale/harness/windows_job.py` does.
   - **Open.** Every `CreateFileW` call uses `GENERIC_READ`, `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`, `OPEN_EXISTING` and `FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS`, with the `\\?\` path prefix.
   - **Checks.** A handle with `FILE_ATTRIBUTE_REPARSE_POINT` is never read or entered, with the kind `symlink` for `IO_REPARSE_TAG_SYMLINK` and `IO_REPARSE_TAG_MOUNT_POINT` and `other` for other tags. The final path (`FILE_NAME_NORMALIZED | VOLUME_NAME_DOS`) must be the root final path plus `\` plus the relative path, compared without case. The bytes are read through `msvcrt.open_osfhandle` on the checked handle.
   - **Root.** The root identity is the final path plus `(VolumeSerialNumber, FileId)` from `FileIdInfo`. The root handle stays open until the reader is closed.
   - **Listing.** `os.scandir(<path>)`, with each entry opened and checked before it is listed. The attributes of the listing entry play the part of the POSIX `stat`: a handle of another kind (for example a directory that is a junction at the open) is refused with `changed_during_capture`. An entry that is already a junction or a link in the listing is listed as `kind: "symlink"`.
   - **Platform check.** A missing function or a failed `FileIdInfo` gives `unsafe_platform`.

   Add `TestWindowsReaderLogic` to `tests/test_workspace_reader.py`. It runs on every platform with a fake API, in the style of `FakeKernel32`. Add `TestWindowsReparsePoints` (real Windows only, skipped elsewhere) → `uv run pytest tests/test_workspace_reader.py -k TestWindowsReaderLogic -q` → expect these fake-API tests to pass:
   - a handle with `FILE_ATTRIBUTE_REPARSE_POINT` and a final path outside the root are refused and never read;
   - a final path with other letter case is accepted;
   - a root with the same final path and another `(VolumeSerialNumber, FileId)` gives `changed_during_capture`;
   - a listing entry that is a directory whose handle is a reparse point is refused with `changed_during_capture`;
   - each `CreateFileW` call of the fake got `FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS`;
   - a missing function and a failed `FileIdInfo` give `unsafe_platform`.

   `TestWindowsReparsePoints` holds these real Windows tests, which step 17 runs:
   - a junction made with `mklink /J` to an outside directory with a marker file, there before the listing: expect `kind: "symlink"`, never entered, and no marker text or outside name;
   - a file symbolic link, skipped when the runner cannot make one: expect `kind: "symlink"` and no text;
   - ordinary files: expect them captured with content;
   - a test hook that replaces a directory with a junction between the listing and the open: expect the entry refused (absent, `changed_during_capture`), `status: "partial"`, and no marker text or outside name;
   - a root moved and replaced by a new directory at the same path: expect `status: "error"`, `reason: "changed_during_capture"`.

   No Windows test moves a real outside directory into the workspace and expects a refusal: such a directory is workspace content (see "Boundary of the reader" in the design).

   Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and run `jj commit -m "feat(workdir): add a safe reader of the workspace"`.
   Proves: the **Windows reader logic** criterion and the Windows part of **Unsafe platform**. Step 17 proves **Windows reparse points** and the Windows part of **Root identity**.

### Capture module (commit `feat(workdir): capture workspace changes before cleanup`)

6. Create `src/airedale/workspace_capture.py` (Apache-2.0 and Datadog header, 2026). It imports `WorkdirCaptureConfig` and `capture_envelope` from `airedale.config.experiment`, and the reader from `airedale.workspace_reader`.
   - **Exclusion rules.** The Codex home (`ISOLATED_CODEX_HOME_DIRNAME`), staged skill names for the engine (`runner_engine`, `_derive_skill_name`), directories that hold `STAGED_MARKER`, the `exclude` entries, and `.git` in files mode. Matching ignores letter case.
   - **Copy guard.** The credential hash set: the Codex home `auth.json` (read through the reader), `CodexRunner._operator_codex_home() / "auth.json"` and `_operator_agent_dir() / "auth.json"`. At the baseline, the recorder checks the raw bytes of each `write` target through the reader against the operator files, and remembers the matches.

   Create `tests/test_workspace_capture.py` with an autouse fixture that sets `HOME`, `XDG_CONFIG_HOME`, `XDG_CACHE_HOME`, `USERPROFILE` and `LOCALAPPDATA` to `tmp_path` → `uv run pytest tests/test_workspace_capture.py -k TestExclusionRules -q` → expect these matches:
   - `.DD-AI-DEVX-CODEX-HOME/auth.json`, `.claude/skills/<staged>/SKILL.md` for a Claude engine, a marker directory under `.codex/skills`, and `node_modules/x` for `exclude = ["node_modules"]` match;
   - `.claude/skills/<repo skill>/SKILL.md` and `node_modules2/x` do not match.

   Proves: the exclusion rules are one function that both modes use, as the design requires.
7. Implement files mode with the reader:
   - **Baseline map.** Kind, size, and `sha256` up to the 64 MiB hash limit.
   - **Capture walk.** The second walk compares with the map. It applies the NUL rule on the first 8,000 bytes, gives full `content` for text files at or below `max_file_bytes`, and applies the copy guard, with the remembered `write` targets.
   - **Refused entries.** An entry that the reader refuses is not listed and is counted in `omitted_files`, with `partial`/`changed_during_capture`.

   Add `TestFilesMode`, plus the files-mode cases of `TestExclusions`, `TestCopyGuard` and of the reader swap (reuse the hooks of step 4) → `uv run pytest tests/test_workspace_capture.py -k "TestFilesMode or (TestExclusions and files) or (TestCopyGuard and files) or (TestCaptureSwap and files)" -q` → expect these tests to pass:
   - added and modified text files have `content`, `size` and `sha256`;
   - a binary file has `binary: true` and `text_omitted: "binary"`;
   - the `write` file is `deleted` with `text_omitted: "deleted"`;
   - a FIFO is `kind: "other"` and is not read (POSIX only);
   - a link to `auth.json` is `kind: "symlink"` with no text;
   - the Codex home, staged skills (by name and by marker), an `exclude` entry and a case variant of the Codex home name are absent, and a change to a repo-provided `.claude/skills/<other>` file is present;
   - a copy and a hard link of the Codex home `auth.json` are credential copies with `size`, `sha256` and `binary` set to `null`, and neither their bytes nor their hex `sha256` are in `json.dumps` of the capture;
   - a directory swapped for a link to an outside directory between the `stat` and the open (the hook of step 4) leaves the marker text and the outside names out of the result, with `status: "partial"`.

   Proves: the **Files mode** criterion, and the files-mode parts of the **Exclusions**, **Copy guard** and **POSIX parent swap** criteria.
8. Implement the git hardening:
   - **Private git directory.** Created under the user cache directory with mode `0700`, with `HEAD`, empty `refs/`, `objects/` and `hooks/`, a `config` file and an empty global file. It is made without `git init`, and deleted when the recorder ends. The test fixture of step 6 puts the cache directory in `tmp_path`.
   - **Configuration snapshot.** The fixed list of keys, read at the baseline with the clean environment, plus `core.fsmonitor=false`, `core.hooksPath=<private hooks>`, `gc.auto=0` and `advice.addEmbeddedRepo=false`.
   - **Clean environment.** All inherited `GIT_*` variables removed. Then `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY` (from `git rev-parse --git-path objects` at the baseline), `GIT_CONFIG_GLOBAL=<empty private file>`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0`, with `--no-pager` on each command.
   - **Check of the configuration.** Before each `git add`, `git write-tree` and `git hash-object`, `git config --list --show-scope -z` must be exactly the snapshot, all in the `local` scope. Otherwise the capture gives `git_unsafe`.
   - **Pathspecs.** `-- .`, then `:(exclude,icase,literal)<path>` for each exclusion.
   - **Diff options.** `--no-ext-diff --no-textconv --no-renames` on each diff command.
   - **Test hook.** A test can run code right before each git command of the capture.
   - **Real-git fixture.** A session fixture runs the probe of step 2 and calls `pytest.fail` with the message `git ignores GIT_CONFIG_GLOBAL or GIT_CONFIG_NOSYSTEM (a git wrapper, or git older than 2.32): put a real git binary first on PATH, for example $(dirname "$(xcrun --find git)") on macOS` when the probe fails.

   Add `TestGitHardening`, `TestCleanEnvironment` and `TestConfigurationCheck` (real git; `TestConfigurationCheck` is skipped on Windows) → `uv run pytest tests/test_workspace_capture.py -k "TestGitHardening or TestCleanEnvironment or TestConfigurationCheck" -q` → expect these tests to pass:
   - **Planted commands.** Each writes a marker file: filter drivers `Ev.il` and `lfs` (`clean` and `process`) in the clone configuration with a matching `.gitattributes`; `core.fsmonitor`; `diff.external`; a `post-index-change` hook in the clone hooks directory and through a planted `core.hooksPath`. Expect no marker file after a baseline and a capture.
   - **Race.** The test hook adds a new filter driver to the clone configuration and `* filter=<new>` to `.gitattributes` right before each `git add`, `git write-tree` and `git hash-object` of the capture. Expect no marker file.
   - **Line ends.** With `core.autocrlf=true` in the user configuration at the baseline, the snapshot holds it, and the CRLF files that did not change get normal patches.
   - **Hostile variables.** The test process sets `GIT_DIR` and `GIT_INDEX_FILE` to another repository, `GIT_CONFIG_PARAMETERS` with a planted filter, and `GIT_EXTERNAL_DIFF` to a marker script. Expect the same capture as without them, and no marker file.
   - **Wrappers.** A `git` wrapper first on `PATH` removes the `GIT_CONFIG_*` variables, and a second wrapper adds `GIT_CONFIG_PARAMETERS` with a filter. Each wrapper logs its subcommands to a file. Expect `status: "error"`, `reason: "git_unsafe"`, no marker file, and no `add`, `write-tree` or `hash-object` in the log.
   - **No private directory.** When the cache directory cannot be created, expect `status: "error"`, `reason: "baseline_failed"`.

   Proves: the **Git hardening**, **Clean environment** and **Configuration check** criteria.
9. Implement git mode:
   - **Baseline.** Record the git directory of the worktree and the object directory of the clone, take the snapshot, create the private directory, copy the real index, run `git add -A -- . <exclusions>` on the copy, then `git write-tree`. Record the root identity with the reader.
   - **Capture.** Run `check_root()`. Run a second index copy with `git add -A --ignore-errors`. Read the stream of `git diff-index --cached --raw -z <baseline tree>`: keep the first `max_files` entries and count the rest.
   - **Facts.** Read them through the reader (size, `sha256`, NUL rule). A deleted file uses its old blob (`git cat-file blob`). A refused parent part removes the entry, counted in `omitted_files`. A last part of another kind gives `changed_during_capture` with `null` facts.
   - **Copy guard on both sides.** Check the new raw bytes, the old blob and the remembered `write` targets, before any patch call.
   - **Blob check.** For a new side, read the whole file through the reader (up to the 64 MiB hash limit, else `too_large`). Run `git hash-object --stdin --path=<path>` on those bytes and compare with the new blob id of the `--raw` record. A different id gives `changed_during_capture`.
   - **Patches.** `git diff-index --cached -p <baseline tree> -- ':(literal)<path>'`, read up to `max_file_bytes + 1` bytes.
   - **Read bounds.** Skip the patch call for an `added` file above `max_file_bytes` and for a `deleted` file whose old blob is above it.

   Add `TestGitBaseline`, `TestAgentView`, `TestPatchBounds`, `TestBlobCheck`, and the git cases of `TestExclusions`, `TestCopyGuard` and `TestCaptureSwap`. The test repositories set `core.autocrlf=false` in their local configuration, except in the CRLF cases → `uv run pytest tests/test_workspace_capture.py -k "TestGitBaseline or TestAgentView or TestPatchBounds or TestBlobCheck or (TestExclusions and git) or (TestCopyGuard and git) or (TestCaptureSwap and git)" -q` → expect these tests to pass:
   - **Setup steps.** After `write`, `restore` and `remove` steps, only the agent changes are listed, each with its patch.
   - **Agent view.** The real index bytes, `HEAD` and `info/exclude` are the same before and after the baseline and the capture, and `git status --porcelain` after the baseline is the same as without capture.
   - **Patch bounds.**
     - A one-line change in a tracked 100 KiB file has its `patch`.
     - A link replaced by a file, next to a modified file, gives one `type_changed` patch with both blocks, and a correct patch on the next file.
     - A patch above `max_file_bytes` gives only that file `too_large`.
     - A modified file above the hash limit (the limit patched to 1 MiB for the test) gets `too_large` with no patch call.
     - A nested repository with no commit gives `partial`/`unreadable_paths`.
   - **Blob check.**
     - A test hook changes a file between `git add` and its patch call: expect `changed_during_capture`, no patch for it, and `partial`.
     - A test hook replaces a directory with a link to an outside directory after `git add`: expect its entries absent and no outside text.
     - CRLF files with `core.autocrlf=true` that did not change get normal patches.
   - **Exclusions.** The cases of step 7 give the same result in git mode.
   - **Parent swap.** The link and real-directory cases of step 4 between the `stat` and the open, and after the open, run through the git-mode reads (facts and blob check). Expect the same results as in step 4. A refused parent part removes the entry and counts it in `omitted_files`, with `status: "partial"`.
   - **Copy guard.** A copy and a hard link of `auth.json`, and a `write` step with `source` that places a CRLF copy of an operator `auth.json` with `core.autocrlf=true`, which the agent then deletes, are each a credential copy with `null` fields and no patch. Neither the bytes nor the hex `sha256` are in the capture.

   Proves: the **Git baseline**, **Agent view**, **Patch bounds** and **Blob check** criteria, and the git-mode parts of the **Exclusions**, **Copy guard** and **POSIX parent swap** criteria.
10. Implement the fill order and the time limit:
    - **Fill order.** Sort by path. While filling, measure the object as if `status`, `reason` and each `text_omitted` had their longest code and the counts had 20 digits. Add names up to `max_files` within `max_bytes`, then whole texts in path order. Give `too_large` or `budget`, and stop the text step when the remaining budget cannot hold an empty text field. Write the real values at the end.
    - **Time limit.** `CAPTURE_TIME_LIMIT_SECONDS = 60.0`. A limit during the listing gives `error`/`timeout`. A limit during the texts gives `partial`/`timeout` and `text_omitted: "timeout"`. Stop the git processes on the limit and on cancellation.

    Add `TestLimits` and `TestCaptureTime` → `uv run pytest tests/test_workspace_capture.py -k "TestLimits or TestCaptureTime" -q` → expect these tests to pass:
    - with `max_files = 3`, ten changes give three entries and `omitted_files: 7`;
    - one text above `max_file_bytes` gets `too_large`;
    - 200 patches of 10 KiB to 64 KiB give `status: "ok"`, `truncated: true`, `budget` on the later files and whole texts only;
    - the length is at or below `max_bytes` in each case, also with non-ASCII text, in both modes;
    - for each `status` and `reason`, the object without entries is not longer than the length that step 3 measures;
    - a capture filled up to `max_bytes = 4096` and then stopped by a time limit patched to 0.5 seconds stays at or below 4,096 characters, with `partial`/`timeout` and `text_omitted: "timeout"` on the files without text;
    - a slow listing gives `error`/`timeout`.

    Proves: the **Limits** and **Capture time** criteria.
11. Implement the private report and the metadata summary:
    - `write_failed_run_report(capture)` writes `workspace-run-<time>-<id>.json` through `open_private_report`, only for a capture with at least one entry. Any `Exception` (an `OSError` on Windows) gives one fixed warning.
    - `metadata_summary(...)` returns only `mode`, `status`, `reason`, `truncated`, `total_files`, `omitted_files`, `run_failed` and `report`.

    Add `TestPrivateReport` (mode check skipped on Windows; a Windows-only case expects no file and the fixed warning) → `uv run pytest tests/test_workspace_capture.py -k TestPrivateReport -q` → expect these results:
    - a `0600` file under `$AIREDALE_OUTPUT_DIR` holds the capture JSON;
    - for a capture with a credential copy, the file holds neither the credential bytes nor their hex `sha256`;
    - an empty capture writes no file;
    - the summary has only fixed codes, booleans and integers.

    Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and run `jj commit -m "feat(workdir): capture workspace changes before cleanup"`.
    Proves: the report rules that step 13 uses.

### Run wiring (commit `feat(experiment): add workspace capture to run output and failed-run reports`)

12. In `src/airedale/types.py`, add `HarnessResult.workspace: dict[str, Any] | None = None`. `to_output_data()` adds `workspace` only when it is set. Extend `tests/test_types.py` → `uv run pytest tests/test_types.py -k HarnessResult -q` → expect exactly four keys without capture, and five with it.
    Proves: the output shape stays the same without capture (part of the **Success path** criterion).
13. In `src/airedale/experiment.py`, change `_task_body`:
    - **Open.** When `scenario.workdir` has `capture`, open the recorder after `workspace()` and before `create_runner`. Use git mode when `workdir.repo` is set. Measure `elapsed` before the capture.
    - **Capture.** Run it outside any `except` block on success, on a runner `Exception` and on `RunTimeoutError`. Run none on `CancelledError`, `KeyboardInterrupt` and `SystemExit`.
    - **Success.** Set `result.workspace`.
    - **Failure.** Write the report, log one fixed line, and raise the same error object.
    - **Metadata.** When `LLMObs.enabled`, annotate `metadata.workspace_capture`.
    - **Baseline failure.** It gives `baseline_failed`, and the run continues.

    Add an optional `scenario` argument to the `run_cell` fixture in `tests/conftest.py`. Create `tests/test_experiment_capture.py` with `TestCaptureSuccessPath`, `TestCaptureRunnerErrorPath`, `TestCaptureTimeoutPath`, `TestCaptureCancellation` and `TestCaptureFailure`. These tests set `experiment_module.LLMObs.enabled` to `True` and record the `annotate` calls → `uv run pytest tests/test_experiment_capture.py tests/test_experiment_timeout.py tests/test_experiment_errors.py -q` → expect these tests to pass:
    - **Success.** A runner that writes a file gives a row with `output["workspace"]` that lists it. Without capture, the row output has exactly the four keys of today.
    - **Runner error.** A runner that writes a file and raises `ValueError` gives row output `None`, the same error type and text as without capture, a `0600` report that lists the file, a summary with only fixed codes and numbers, and one fixed log line that names the report.
    - **Timeout.** A runner that writes a file and then blocks, with `timeout_seconds=0.2`, gives the `RunTimeoutError` text pattern of `tests/test_experiment_timeout.py:48-58`, a capture after the runner was cancelled, and a report.
    - **Cancellation.** An outside cancellation gives the same `CancelledError`, no capture call (a spy on `capture`) and no report.
    - **Capture failure.** A runner that deletes the object directory of the clone (found with `git rev-parse --git-path objects`) on a successful run gives a successful row with `status: "error"` and `reason: "git_failed"`. The text `fatal` is in neither the serialized output nor the `caplog` text.
    - **Existing tests.** The existing timeout and error tests stay green.

    Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and run `jj commit -m "feat(experiment): add workspace capture to run output and failed-run reports"`.
    Proves: the **Success path**, **Runner error path**, **Timeout path**, **Cancellation** and **Capture failure** criteria.

### Docs (commit `docs: document workspace capture`)

14. Update the docs:
    - `README.md`, "Working directories": the `capture` key and its table, the limits, the `exclude` rules, a note that `output.workspace` holds file content and goes to LLM Observability, the limit of the copy guard, the safe reader and its `unsafe_platform` refusal, the private git directory in the user cache directory, and the trust note.
    - `README.md`, "Private report of a failed run": the file `workspace-run-<time>-<id>.json`.
    - `AGENTS.md`: the `workdir` contract in section 2.1, the `HarnessResult` contract in section 4 (`workspace` key), and the `metadata.workspace_capture` summary in section 5.

    Then run `grep -n "capture = true\|workspace-run-\|credential_copy\|workspace_capture\|git_unsafe\|unsafe_platform\|changed_during_capture" README.md AGENTS.md` → expect matches in both files, and run `jj commit -m "docs: document workspace capture"`.
    Proves: the **Docs** criterion (the Reviewer reads the text at PR review).

### Full checks and PR update

15. Run the CI commands locally, with the real git of step 2 → `uv run ruff format --check . && uv run ruff check --no-fix . && uv run pyright && uv run pytest -q` → expect all green, and no test reports the real-git failure message.
    Proves: the change passes the same checks as the required CI jobs, on POSIX.
16. Push and update the PR:
    - Move the branch to the last commit and push: `jj bookmark set romain.marcadier/capture-workspace-changes -r @- && jj git push --bookmark romain.marcadier/capture-workspace-changes`.
    - Update the PR description with the `jj-pr` rules of the workflow: WHY before WHAT, links only to GitHub or Jira issues, no CI test list, `Fixes: DataDog/airedale#40`.
    - Run the grep check of the PR description rules on the body file.
    - Reply in each of the 12 Copilot review threads with the commit or the design section that handles it.

    → expect no output from the grep, the new head on the PR, and a reply in each thread.
    Proves: the PR text matches the content, and each review thread has an answer.
17. Wait for the CI result of the pushed head, in one foreground call, because the **Windows** and **Windows reparse points** criteria are CI checks → `gh pr checks 88 -R DataDog/airedale --watch` → expect `checks`, `test (py3.11)` to `test (py3.14)` and `test-windows (py3.13)` to pass. In the Windows job log, `TestWindowsReparsePoints` must show passed tests, with only the file-link case allowed to skip.
    Proves: the **Windows**, **Windows reparse points** and Windows **Root identity** criteria, and the Linux matrix.
18. Only if a git-mode test fails only in CI, check the git version that CI used → `gh run view <run id> --log | grep -i "git version"` → expect 2.32 or later. If it is older, stop and report to the Delivery Lead, because this changes an assumption of the design.
    Proves: a CI-only failure is not caused by a git without `GIT_CONFIG_GLOBAL`.

### Live check of the harness files

19. Run a throwaway script outside the repository, one run per engine (Claude, Codex, pi):
    - Use an empty workspace from `WorkspaceManager`, with `capture = true`.
    - Use `create_runner` with a scenario that has no skills and no MCP servers, and the prompt `Reply with the word OK. Do not use tools.`
    - Print `json.dumps(capture["files"])`.

    Command: `uv run python <scratch directory>/live_capture.py claude codex pi` → expect `[]` for each engine.
    - **Credential path found.** If an engine writes a file that holds a credential, add its path to the exclusion rules with a test (as in step 6). Commit it as a new commit `fix(workdir): exclude <path> from the workspace capture`, and run steps 15 to 17 again.
    - **Other file found.** List it in the README as a known harness file.
    - **No credentials on the machine.** Report `Live check: not run (<missing item>)` to the Delivery Lead.

    Proves: the **Harness files** criterion.

### Remove the design and plan files

20. After steps 1 to 19 are complete and the local tests pass, delete the review documents → `rm _docs/design.md _docs/plan.md && jj commit -m "chore: remove design and plan documents" && jj bookmark set romain.marcadier/capture-workspace-changes -r @- && jj git push --bookmark romain.marcadier/capture-workspace-changes` → expect `gh pr view 88 -R DataDog/airedale --json files,isDraft` to show no `_docs/` file and `isDraft: true`. The PR leaves draft only through the readiness steps of the workflow.
    Proves: the review documents do not reach `main`.

## Safe stop and recovery

- **Safe stop points.** After the commits of steps 3, 5, 11, 13 and 14, the suite is green and the branch can stay as it is. Stop there when a run ends. Do not stop in the middle of a step with a failing suite.
- **A step fails.** Fix it inside the same step. To start the step again, run `jj restore` on the files of that step. To drop a whole unpushed change, run `jj abandon @`. Do not change a test expectation to match the code unless the design says the new expectation.
- **Real-git failure message.** Put the real binary first on `PATH` (step 2), and run the tests again. Do not weaken the check of the configuration, and do not skip the tests.
- **The reader follows a link or a junction, or reads through a part replaced between its check and its open, in a test.** Stop the step and fix the reader. Do not mark the test as expected to fail. If no fix within the design rules exists for a platform, stop and report to the Delivery Lead. The issue goes back to `design`.
- **A new way for git to run a command.** If a test of step 8 finds one that the private configuration does not block, stop and report to the Delivery Lead. The issue goes back to `design`.
- **A design rule cannot be met** (for example, the CI git is older than 2.32, or ddtrace drops the metadata summary). Stop, keep the last green commit, and report the evidence to the Delivery Lead. The issue goes back to `design`. Do not change the design rule in the code.
- **CI fails only on Windows.** A platform skip is allowed only where the design allows it: the report mode, the FIFO, the file symbolic link, the POSIX reader tests and the git wrappers. The junction tests must run. Any other Windows failure is a defect to fix in the code. A read through a junction follows the design fallback: the Windows reader is replaced by the `unsafe_platform` refusal.
- **After a push.** Do not rewrite pushed commits. Fix with a new commit on top. The config commit of step 3 is rewritten with `jj squash` only because it is not pushed yet.
