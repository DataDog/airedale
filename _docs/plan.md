# Plan: capture the workspace changes of each run before cleanup

## Execution brief

- **Goal.** Implement `_docs/design.md` in draft PR [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88), on the branch `romain.marcadier/capture-workspace-changes`. The design choices are closed. This plan orders the work and names the check for each success criterion of the design.
- **Commits.** The PR gets six `jj` commits:
  1. `feat(config): parse workdir capture settings` (the existing local commit, updated);
  2. `feat(workdir): add a safe reader of the workspace`;
  3. `feat(workdir): capture workspace changes before cleanup`;
  4. `feat(experiment): add workspace capture to run output and failed-run reports`;
  5. `docs: document workspace capture`;
  6. `chore: remove design and plan documents`.

  Each commit ends with green local checks, so the work can stop safely after each one.
- **Riskiest steps.** Step 4 (the POSIX reader), and steps 9 and 10 (the private git directory and git mode). If one is wrong, the capture reads outside the workspace or runs a command from the clone configuration. Both steps have planted-attack tests with positive controls.
- **Platforms.** The capture runs on Linux and macOS. On Windows it gives `unsafe_platform`, so there is no Windows reader to build. The Windows CI job checks the refusal and the rest of the suite.
- **Real git for the tests (required).** The capture fails closed when the effective git configuration is not the private snapshot. On the planner machine, the agent sandbox has a `git` shim that drops all `GIT_CONFIG_*` variables (observed on 2026-12-07). With that shim, every git-mode capture test gives `reason: "git_unsafe"`. Step 1 checks the git on `PATH` before any test runs. The tests do not skip on a shim: a session fixture fails them with a message that names the cause.
- **Test names.** Each check of this plan is a named test function. The commands select a test class with `-v`, and the expected observation names the tests that must show `PASSED`. A `-k` filter is never the only proof.

## Starting conditions

- Verified: `origin/main` is `025265f8546596b416bd9a069516e758535d1898`, and the PR head is `4eca9c5b8f419e2cf1d892951ea8d59d72a587ae`, with the files `_docs/design.md` and `_docs/plan.md` (`gh api repos/DataDog/airedale/branches/...`, `gh pr view 88`, 2026-12-07).
- Verified: the configuration step exists only as the local, unpushed commit `a8441dbbcf15793a3e9014a5f802f1032479c135`, on the local bookmark `local/workspace-capture-config` (Implementer reports of 2026-12-07). It is not in the PR, so its content is checked in step 2 and changed in step 3.
- Verified: on 2026-12-07, [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88) had 22 review threads, 13 resolved and 9 open (GraphQL `reviewThreads`). The open threads were on `_docs/design.md` lines 183, 192, 201, 206 and 226, and on `_docs/plan.md` lines 104, 171, 178 and 180. These counts can change, so step 17 reads the threads again after the push.
- Verified: the checks on the PR head are `checks (format, lint)`, `test (py3.11)` to `test (py3.14)` and `test-windows (py3.13)` (workflow `CI`), `verify LICENSE-3rdparty.csv` (workflow `LICENSE-3rdparty`), `CodeQL` and `Analyze (actions)`, `Analyze (javascript-typescript)` and `Analyze (python)`, and `devflow/mergegate`, which waits for a human (`gh pr checks 88`, 2026-12-07). `CI` runs plain `uv run pytest` (`.github/workflows/ci.yml:80, 108`).
- Verified: the runner git is 2.56.1 on `ubuntu-latest` (actions/runner-images readme, read on 2026-12-07), above the 2.32 minimum for `GIT_CONFIG_GLOBAL`.
- Verified: the capture git commands of the design work with the git 2.54 binary of the Apple command line tools, with the private directory (planner experiments, 2026-12-07):
  - `read-tree`, `add -A` and `add --refresh` with `--pathspec-from-file` and `--pathspec-file-nul`, `ls-files -s -z`, `diff-files -z --ignore-submodules=all`, `ls-files -z --others --exclude-standard`, `cat-file --batch` and `config --list --show-scope -z`;
  - planted filters, an `fsmonitor` command and a hook in the clone did not run, while a normal `git status` and `git add` ran them;
  - a `core.fsmonitor` command in a tracked submodule ran during `add -A` and `diff-files`, and did not run with the git link excluded from `add` and `--ignore-submodules=all` on `diff-files`;
  - `add --refresh -- .` on an empty index exited with 128; `add -A`, `diff-files` and `ls-files --others` did not;
  - `cat-file --batch` answered `<id> missing` with exit code 0; a missing object directory made `diff-files` and `cat-file` exit with 128, while `config --list --show-scope -z` exited with 0 and printed nothing;
  - an excluded `.gitignore` still hid another file from `ls-files --others` (a review observation with git 2.54); on macOS, a decomposed entry in a `--pathspec-from-file` file was not composed (a review observation);
  - a whole-directory deletion gave one `D` record for each file, and a file replaced by a directory gave `D notes` and an untracked `notes/new.txt`;
  - on macOS, git with `core.precomposeunicode=true` listed and excluded the composed form of a decomposed name;
  - `difflib.unified_diff` on a 20,000-line input whose adjacent line pairs are swapped took 10.70 seconds on Python 3.14.7 (5,000 lines: 0.65 seconds; one change in 20,000 lines: 0.004 seconds); a prototype worker process with framed requests stopped that input after 2.0 seconds, the killed worker was reaped (`os.waitpid` raised `ChildProcessError`), and a new worker built the next patch; with `asyncio.create_subprocess_exec`, a 2 MiB request to a worker that never reads expired at its 0.5-second deadline, and a cancelled request left no child while a sibling task ran 29 times in 0.3 seconds (planner, 2026-12-08);
  - a child that wrote 1 MiB to `stdout` and slept: after `kill()`, `await proc.wait()` alone was still blocked after 1 second on Python 3.11.17 and 3.12.15 and returned on 3.14.7; a close of `stdin`, `os.killpg`, a drain of `stdout` to the end of the file and then `wait()` ended at once on all three (planner, 2026-12-08; the Reviewer saw the block on 3.12.9);
  - a reply of 530,037 bytes through the child protocol (Python 3.12.15 and 3.14.7): a read that waited for the whole reply in the buffer stopped with 327,680 bytes buffered and expired at 2 seconds; a read that moved chunks as they arrived returned it in 0.02 seconds (planner, 2026-12-08);
  - a prototype of the child protocol on `loop.subprocess_exec` (Python 3.11.17, 3.12.15 and 3.14.7): a paused reader with a running child stopped at once, with the end of the file and no warning; a leader that exited with code 0 while a helper of its group held `stdout` stopped at the 0.5-second test limit with the warning and the transport closed, and the helper still ran until the probe killed it (planner, 2026-12-08);
  - on macOS, `os.stat("link/", dir_fd=..., follow_symlinks=False)` gave a directory for a link to a directory, and `os.open("link/", O_DIRECTORY | O_NOFOLLOW, dir_fd=...)` opened the target, while the bare name `link` gave a link and `ENOTDIR` (planner and Reviewer, 2026-12-08);
  - creation through the canonical base, after a test changed the base link to a refused target between the check and the creation, made the directories in the checked place and nothing in the new target (planner prototype with Python 3.14 on macOS, 2026-12-07);
  - on macOS, for a tracked name that the tree holds in decomposed form, a composed exclusion did not stop `add -A` from hashing it, and `diff-files` reported it; an added `:(exclude,literal)` entry with the decomposed bytes kept the blob of the tree, while `diff-files` still reported the path, with no content check, because `read-tree` left no file status in its entry (planner experiment, also seen by the Reviewer).
- Verified: the POSIX reader rules work with Python 3.14 on macOS (planner prototype and Implementer test, 2026-12-07). A real directory renamed in before its `stat` is read as workspace content, as the design states.
- Verified: `run_cell` runs the real `experiment_task`, `WorkspaceManager` and ddtrace `Experiment.run`, with a fixed `ScenarioConfig(name="s1")` (`tests/conftest.py:372-410`). `ddtrace_experiment` sets `LLMObs.enabled = False` with a no-op `annotate` (`tests/conftest.py:329-369`). `private_report_dir` (autouse) sends private reports to a temporary directory (`tests/conftest.py:28-30`). `pytest_report_header` exists (`tests/conftest.py:23`).
- Verified: pytest puts `tmp_path` under the system temporary directory, which the storage rule refuses. So the capture tests replace the list of refused places (the design's location check) with a test list, and a second fixture checks the refusal.
- Assumed: Romain approved the design and this plan, in the versions whose sha256 values the Delivery Lead records in `## Current documents`. Step 2 checks this. If it is false, stop: the issue stays at `design` or `plan` until he does.
- Unknown: whether the `git` on the Implementer `PATH` applies `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_NOSYSTEM`. Read-only check in step 1.
- Unknown: which files Claude Code, the Codex app-server and pi write into the workspace by themselves. Step 19 checks this. A live check that does not run leaves the **Harness files** criterion unproved.
- Unknown: whether the Implementer machine has the credentials for step 19. Read-only checks:
  - **Claude:** `test -n "$ANTHROPIC_API_KEY"`, or a gateway configuration for `anthropic`;
  - **Codex:** `test -n "$OPENAI_API_KEY" || codex login status`, or a gateway configuration for `openai`;
  - **pi:** `pi --version`, and `test -n "$ANTHROPIC_API_KEY" || test -f "${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/auth.json"`, or a gateway configuration for `anthropic`.

  If one is missing, the Implementer reports `Live check: not run (<missing item>)`, and the Delivery Lead asks Romain to run the script of step 19 (about 5 minutes).

## Steps

### Prepare

1. Check the git on `PATH` before any test:
   - Run, outside any repository: `d="$(mktemp -d)" && cd "$d" && printf '[airedale]\n\tprobe = global\n' > g.gitconfig && printf '[airedale]\n\tsystemprobe = system\n' > s.gitconfig && GIT_CEILING_DIRECTORIES="$(dirname "$d")" GIT_CONFIG_GLOBAL="$d/g.gitconfig" GIT_CONFIG_SYSTEM="$d/s.gitconfig" GIT_CONFIG_NOSYSTEM=1 git config --list --show-scope && git --version`.
   - If the output has another line than `global	airedale.probe=global` (for example a `system` line, or user keys), or the version is below 2.32, use a real binary for all commands of this plan, for example `export PATH="$(dirname "$(xcrun --find git)"):$PATH"` on macOS, and run the check again.

   → expect exactly one line `global	airedale.probe=global`, no `airedale.systemprobe` line, and a version of 2.32 or later.
   Proves: the tests run against a git that reads the given global file and no system file, as the CI git does.
2. Preflight:
   - **Approval gate.** Check that `## Current documents` of the issue lists this exact design and plan as approved (the sha256 values of the attached pair), and that `_docs/design.md` and `_docs/plan.md` on the PR head have the same sha256 values (`shasum -a 256`). Otherwise stop.
   - Run `jj git fetch && jj log -r 'bookmarks(exact:"local/workspace-capture-config")'`.
   - **When the bookmark exists.** Run `jj rebase -s local/workspace-capture-config -d romain.marcadier/capture-workspace-changes@origin && jj new local/workspace-capture-config && uv sync && uv run pytest -q`. Step 3 then updates that commit with `jj squash`.
   - **When the bookmark is missing.** Run `jj new romain.marcadier/capture-workspace-changes@origin && uv sync && uv run pytest -q`. Step 3 then writes the whole config change and commits it with `jj commit`.

   → expect the approval and the same sha256 values, one of the two cases, and all tests to pass.
   Proves: the work starts from the approved documents and a green suite, whether or not the earlier local commit still exists.

### Configuration (commit `feat(config): parse workdir capture settings`)

3. Bring `src/airedale/config/experiment.py` to the design rules:
   - **Settings.** `WorkdirCaptureConfig` (`max_bytes = 262144`, `max_files = 200`, `max_file_bytes = 65536`, `exclude = ()`) and `WorkdirConfig.capture: WorkdirCaptureConfig | None = None`. `capture` is parsed from `true`, `false` or a table, with the ranges of the design.
   - **`exclude` check.** Remove one leading `./` and one trailing `/`. Refuse an empty entry, `.`, empty, `.` or `..` parts, absolute paths, backslashes, NUL, more than 64 entries, and an entry above 255 bytes in UTF-8 (Unicode text encoding).
   - **Command-line bound.** Refuse a scenario whose exclusion pathspecs are above 16 KiB together. They are `:(exclude,icase,literal)` plus each `exclude` entry, the Codex home, and `.claude/skills/<name>` for each scenario skill (the longer root).
   - **Size bound.** Keep the fixed lists of `status`, `reason` and `text_omitted` codes of the design. `capture_envelope(...)` returns the object without entries. `capture_envelope_bound(config)` serializes it with `json.dumps(..., ensure_ascii=True)`, with the longest code of each list (`max(..., key=len)`), 20-digit counts and `files: []`. The parser refuses a configuration when this length is above `max_bytes`.

   Update `TestWorkdirCapture` in `tests/test_config_experiment.py` and the capture case in `tests/test_cli.py` → `uv run pytest tests/test_config_experiment.py::TestWorkdirCapture tests/test_cli.py -v -k "capture or TestWorkdirCapture"`, then `uv run pytest -q && uv run ruff check . && uv run pyright`, then `jj squash --into local/workspace-capture-config` (when the bookmark exists) or `jj commit -m "feat(config): parse workdir capture settings"` (when it is missing) → expect these tests to show `PASSED`:
   - `test_capture_true_defaults`, `test_capture_table`, `test_capture_false_and_absent`;
   - `test_capture_bad_type`, `test_capture_unknown_key`, `test_capture_ranges` (each bound and one past it), `test_max_file_bytes_above_max_bytes`;
   - `test_exclude_refused` (parametrized over `""`, `.`, `./`, `/abs`, `a/../b`, `a//b`, `a/./b`, `foo\bar`, NUL), `test_exclude_normalized` (`./node_modules/` becomes `node_modules`), `test_exclude_too_many`, `test_exclude_entry_too_long`, `test_pathspecs_too_long`;
   - `test_envelope_bound_uses_longest_codes`: an `exclude` list whose object fits with `unreadable_paths` but not with `changed_during_capture` is refused;
   - `test_defaults_workdir_replaced`;
   - `test_cli_invalid_capture_exit_2` (with `--dry-run`).

   Also expect one config commit and all checks green. The lists of codes include `control_name`, `guard_incomplete` and `too_slow`, and the longest `reason` and `text_omitted` code is `changed_during_capture`.
   Proves: the **Config** criterion.

### Safe reader (commit `feat(workdir): add a safe reader of the workspace`)

4. Create `src/airedale/workspace_reader.py` (Apache-2.0 and Datadog header, 2026) with the rules of "Safe reads in the workspace":
   - **Platform check.** The 4 function checks and the 4 flags of the design, giving `unsafe_platform` when one is missing.
   - **Root identity.** Opened first, `(st_dev, st_ino)` recorded, and the descriptor held until `close()`. `check_root()` opens the root by its path and compares.
   - **Part opens.** One part at a time with `dir_fd`. An empty part, or a part with `/` (also a trailing `/`), is refused before any call. A `stat` with `follow_symlinks=False` before each open and an `fstat` after it, with the same kind and `(st_dev, st_ino)`. No entry into another `st_dev`. `O_NONBLOCK` on file opens.
   - **Results.** Each read returns a link entry, a regular file, another kind, refused (`changed_during_capture`) or unreadable (permission error), never an `errno` value.
   - **One read per file.** One pass of bounded reads gives the size (the bytes read), the `sha256` up to the 64 MiB hash limit, and the bytes up to the 1 MiB diff input limit. The caps apply while reading. A count that is not the `fstat` size at the open gives `changed_during_capture`. Both limits are module constants.
   - **Test hooks.** A test can run code before the `stat`, between the `stat` and the open, and after the open, for one named part.

   Create `tests/test_workspace_reader.py`, skipped on Windows. The outside files hold a marker text → `uv run pytest tests/test_workspace_reader.py -v` → expect these tests to show `PASSED`:
   - `test_link_before_stat` (a link entry, never opened);
   - `test_link_between_stat_and_open` and `test_directory_between_stat_and_open` (refused);
   - `test_swap_after_open` (the inside content, read through the descriptor, for a link and for an outside real directory);
   - `test_moved_in_directory_is_content` (read with its marker text);
   - `test_swap_under_load` (2 seconds: the inside directory and a link to the outside directory at one name; the outside directory never moves; no marker text in any result);
   - `test_root_replaced` and `test_root_removed` (`check_root()` gives `changed_during_capture`);
   - `test_part_with_slash_refused` (a part `link/` for a link to an outside directory, an empty part, and `a/b` as one part: refused, and the instrumented `os.stat` and `os.open` see no call for them);
   - `test_final_link_refused`, `test_fifo_not_read`, `test_other_device_not_entered` (with `os.stat` and `os.fstat` patched together), `test_unreadable_file` (mode `000`, skipped for the root user);
   - `test_missing_capability` (parametrized over each function check and each flag: `unsafe_platform`, no open);
   - `test_one_read_per_file` (an instrumented `os.read` sees one pass for each file);
   - `test_hash_and_diff_limits` (with the constants patched lower);
   - `test_file_grows_during_read` and `test_file_shrinks_during_read` (a test hook writes or truncates the file during the pass: `changed_during_capture`, no facts).

   For each refusal, expect the result code, not an `errno` value. Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and run `jj commit -m "feat(workdir): add a safe reader of the workspace"`.
   Proves: the reader part of the **POSIX parent swap**, **POSIX swap under load**, **Root identity**, **Unsafe platform** and **Verified bytes** criteria. Steps 8 and 10 run the same cases through the captures.

### Capture module (commit `feat(workdir): capture workspace changes before cleanup`)

5. Create `src/airedale/workspace_capture.py` (Apache-2.0 and Datadog header, 2026), importing the config module and the reader, with these functions. Each is tested alone here; steps 8 and 10 test them inside the captures.
   - **Platform check.** `capture_supported(os_name=os.name)`: `"nt"`, or a failed reader check, gives `unsafe_platform`. The parameter lets a test check the Windows rule without a patch of `os.name`.
   - **Exclusion rules.** These cover the Codex home, the staged names for the engine (`runner_engine` and `_derive_skill_name`), the `exclude` entries, and `.git` entries in files mode. Matching uses equality or a `/` prefix, with ASCII-only case folding.
   - **Name form.** `match_form(name, *, platform, precompose)` gives the composed form (NFC) only when `platform == "darwin"` and, in git mode, `precompose` is true; otherwise the name stays as it is. `pathspec_entries(...)` puts each exclusion entry in that form before it is written to the `pathspecs` file or the command line. The native name stays the name for opens.
   - **Storage.** `prepare_private_storage(workspace, cache_root)`: the cache base from `XDG_CACHE_HOME` (absolute) or `HOME`, resolved once to `<canonical base>` (`os.path.realpath`); `<canonical base>` and the real path of `<canonical base>/airedale` checked against the refused places before anything is made; after the check, only `<canonical base>` used, never the original name, for each creation (`os.makedirs` of the base, `os.mkdir` of `airedale`, both mode `0700`), open, check and deletion; `<canonical base>/airedale` opened with `O_DIRECTORY | O_NOFOLLOW` and checked with `fstat` (a directory of the user, mode `0700`); the new directory made and later removed through that descriptor; the canonical path `<canonical base>/airedale` (its real path still the same, and the same `st_dev` and `st_ino` as the descriptor) returned for every private path given to git; and the descriptor of `capture-<random>` returned for every private file that Python writes, reads or deletes. The refused places come from one function, `refused_storage_roots(workspace, cache_root)`, so a test can replace it. A test hook runs after the check and before the first creation.

   Add test fixtures to `tests/test_workspace_capture.py`:
   - **Normal fixture (autouse).** It sets `HOME`, `XDG_CONFIG_HOME` and `XDG_CACHE_HOME` to directories under `tmp_path`, patches `tempfile.tempdir` to `tmp_path / "tmp"`, and patches `refused_storage_roots` to that temporary directory, the workspace and the clone cache.
   - **Unsafe fixture.** It undoes the patch of `refused_storage_roots` and of `tempfile.tempdir`, so the real cache selection and the real list run. pytest puts `tmp_path` in the system temporary directory, so a cache under `tmp_path` is refused on Linux and on macOS.

   Run `uv run pytest tests/test_workspace_capture.py -v -k "TestPlatform or TestExclusionRules or TestNameForm or TestStorageLocation"` → expect these tests to show `PASSED`:
   - `TestPlatform`: `test_windows_refused` (`capture_supported(os_name="nt")` is false) and `test_reader_capability_missing`;
   - `TestExclusionRules`: `test_codex_home_and_ascii_variant`, `test_staged_names_per_engine`, `test_exclude_prefix` (`node_modules/x` matched, `node_modules2/x` not), `test_repo_skill_not_matched` and `test_non_ascii_variant_not_matched`;
   - `TestNameForm`: `test_composed_only_on_darwin` (with `platform="linux"` and `precompose=True`, a decomposed name stays decomposed), `test_decomposed_config_entry_composed_for_pathspecs` (`platform="darwin"`, `precompose=True`: the `pathspecs` entry is NFC) and `test_native_name_kept_for_open`;
   - `TestStorageLocation`, with the unsafe fixture: `test_xdg_cache_in_temp_refused`, `test_home_in_temp_refused` (no `XDG_CACHE_HOME`, so the base comes from `HOME`), and `test_cache_link_into_temp_refused`. Each gives `unsafe_storage`, and nothing is made in the refused place;
   - `TestStorageLocation`, with the normal fixture, where the base `tmp_path / "cache"` is outside the patched refused places:
     - `test_airedale_child_link_into_temp_refused`: first, the base with a normal `airedale` directory passes; then, with the same base, an `airedale` link into the patched temporary directory gives `unsafe_storage`, and nothing is made in that directory;
     - `test_alias_base_uses_canonical_paths`: `XDG_CACHE_HOME` is a link inside the patched temporary directory to `tmp_path / "cache"`; the storage passes, and each returned private path starts with the canonical path, not with the link;
     - `test_base_link_swapped_after_check`: `XDG_CACHE_HOME` is a link inside the patched temporary directory to `tmp_path / "cache"`, which does not exist yet. The test hook changes the link to `tmp_path / "tmp" / "target"` after the check and before the creation. Expect `tmp_path / "cache" / "airedale" / "capture-<random>"` to be made, and `tmp_path / "tmp" / "target"` to stay empty. Run it also with an existing `tmp_path / "cache"`;
     - `test_canonical_airedale_replaced_after_check`: the test hook replaces `tmp_path / "cache" / "airedale"` with a link into the patched temporary directory after the check. Expect `unsafe_storage` from the `O_NOFOLLOW` open, and nothing made in the target;
     - `test_airedale_child_bad_mode_refused` (mode `0755`), `test_airedale_child_other_owner_refused` (`os.getuid` patched), and `test_cache_outside_ok` (the new directory is made in `<base>/airedale` and removed through its descriptor).

   Proves: the **Storage location** criterion (without its git part, which step 10 adds), the platform part of **Unsafe platform**, and the shared match and name rules of **Exclusions**.
6. Add the copy guard:
   - **Fingerprints.** Size and `sha256` of the operator files at the baseline, through `CodexRunner._operator_codex_home()` and `_operator_agent_dir()`, patched to test directories, reading at most 1 MiB of each. An existing file that cannot be read, or that is larger than 1 MiB, gives `guard_incomplete`.
   - **Codex home copy.** The capture-time fingerprint of `.dd-ai-devx-codex-home/auth.json`, through the reader, with the same bound. A file that the reader refuses, cannot read, or finds above 1 MiB gives `guard_incomplete`.
   - **`write` targets.** The resolution of `_apply_write` (`(workspace / path).resolve()`, relative to the resolved root), read through the reader, with the matches remembered.
   - **Match.** It uses the size and the digest of the reader pass (new side), the checked old blob read only when its size is a fingerprint size, or the remembered path. A match gives `null` facts and no text.
   - **Unfinished check.** An old blob that is `missing` or has another digest gives `null` facts and `changed_during_capture`.
   - **Order.** The decision for an entry comes before any of its facts or text is published.
   - **Never written.** No fingerprint goes into any serialized object.

   Run `uv run pytest tests/test_workspace_capture.py::TestCopyGuardRules -v` → expect these tests to show `PASSED`:
   - `test_unreadable_operator_file_guard_incomplete` and `test_large_operator_file_guard_incomplete` (above 1 MiB);
   - `test_codex_copy_unreadable_guard_incomplete`, `test_codex_copy_too_large_guard_incomplete` and `test_codex_copy_is_link_guard_incomplete` (at the capture);
   - `test_write_target_canonical` (a non-canonical `source` and target path) and `test_codex_home_refreshed_copy`;
   - `test_guard_uses_digest_of_large_file`: the diff input limit (the retained bytes) is patched to 4 KiB, and the fake credential is 16 KiB, below the 1 MiB fingerprint bound. An exact copy of it is found by its digest, although only 4 KiB are retained. A file above 1 MiB that holds the credential is not a match;
   - `test_unverified_old_side_null_facts`: a modified file whose new side was read, with an old side given as `missing` or with another digest. Expect `size`, `sha256` and `binary` all `null`, and `changed_during_capture`;
   - `test_fingerprint_never_serialized`.

   Proves: the rule part of the **Copy guard** criterion. Steps 8 and 10 prove it through the captures.
7. Implement the text builder, the patch worker and the fill, with no workspace access:
   - **Texts.** The line rule of the design and `build_patch` in a new `src/airedale/patch_worker.py` (Apache-2.0 and Datadog header, 2026; standard-library imports only): `difflib.unified_diff(old, new, "a/<path>", "b/<path>", n=3, lineterm="")` for git mode, the 1 MiB and 20,000-line bounds, the binary and UTF-8 rules, `control_name`, `no_text_change`, and the decoded text for files mode.
   - **Patch worker.** The worker loop in `patch_worker.py`, and its control in `workspace_capture.py`:
     - **Child protocol**, one class `ChildProtocol(asyncio.SubprocessProtocol)` shared with the git runner of step 9: a bounded `stdout` buffer (reading paused above 256 KiB, resumed below 128 KiB), the end-of-file state, an exit future, and the write flow (`pause_writing` and `resume_writing`). It gives an awaitable `write`, an awaitable `read_exactly(n)` and an awaitable `read_chunk()` (at most 64 KiB). `read_exactly(n)` moves each chunk from the buffer into its own frame as it arrives (so the buffer goes below 128 KiB and the reading resumes) and returns only when all `n` bytes are there; a frame length above 4 times `max_file_bytes` gives `internal_error`;
     - start with `loop.subprocess_exec(<ChildProtocol factory>, sys.executable, "-I", <path of patch_worker.py>, ...)`, `env={}`, the private directory as `cwd` (a test directory here), `stdin` and `stdout` pipes, `stderr=asyncio.subprocess.DEVNULL` and `start_new_session=True`, at the first patch only;
     - framed requests (both sides, the path, `max_file_bytes` as a character bound) and framed replies (`patch`, `equal`, `too_large`), through the awaitable `write` and `read_exactly`, all inside one `asyncio.timeout_at(<deadline>)` block. No blocking pipe call and no `selectors` wait;
     - the deadline of each request: the earlier of `PATCH_TIME_LIMIT_SECONDS = 2.0` and the capture deadline (read through the injectable clock), as one absolute loop time. On expiry: the stop of a child (below) before the return, any part of a reply discarded, and `too_slow` or `timeout`, with the facts kept;
     - on a `CancelledError` during a request: the stop of a child, then the `CancelledError` continues;
     - **Stop of a child**, one function `stop_child(transport, protocol)` shared with the git runner of step 9, with the 5 actions of the design: cancel the pending write and close the `stdin` pipe transport (errors ignored); only when `transport.get_returncode()` is `None`, `os.killpg(transport.get_pid(), signal.SIGKILL)` (`ProcessLookupError` ignored), and never a signal after the return code is set; read and discard `stdout` with `read_chunk()` until the end of the file; wait for the exit future; then always `transport.close()`. The drain and the wait run inside one stop limit of 2 seconds (`CHILD_STOP_LIMIT_SECONDS = 2.0`); on expiry, one fixed warning, then `transport.close()`;
     - an exit or a reply outside the protocol that the capture did not cause gives `internal_error`;
     - at the end: close the input, then `stop_child` when the worker has not ended within 1 second;
     - a test hook at the start of each request, and `await asyncio.sleep(0)` between entries of the reader pass and of the text step.
   - **Fill.** The fill order of the design, measured with `capture_envelope_bound` and the entries added so far, and the priority of the `partial` reasons.

   Run `uv run pytest tests/test_workspace_capture.py -v -k "TestTextBuilder or TestPatchWorker or TestFill"` → expect these tests to show `PASSED`:
   - `TestTextBuilder`: `test_line_split_rule` (CRLF and LF sides compare by their lines), `test_patch_exact_text` (a small known change gives exactly the expected patch, with no empty line after a control line), `test_added_and_deleted_patches`, `test_no_text_change`, `test_final_newline_not_shown`, `test_control_name` (a path with a line feed), `test_binary_and_not_utf8`, `test_diff_input_bounds` (above 1 MiB and above 20,000 lines: `too_large`, with the limits patched lower) and `test_files_content_decoded`;
   - `TestPatchWorker` (POSIX):
     - `test_worker_matches_in_process` (the worker and `build_patch` in process give the same result for the cases of `test_patch_exact_text` and `test_no_text_change`);
     - `test_slow_input_too_slow` (the slow input: 20,000 distinct lines on each side, with the 10,000 adjacent pairs swapped, so within the 20,000-line limit; `too_slow` in less than 3 seconds, no patch, the worker `returncode` set, and `os.waitpid(pid, os.WNOHANG)` raises `ChildProcessError`);
     - `test_new_worker_after_stop` (the next request after a stop gets its patch);
     - `test_capture_deadline_before_text_limit` (the slow input; the test hook at the start of the request moves the controlled clock to 0.5 seconds before the capture limit, so the expiry comes during the patch: `timeout`, the worker reaped, no part of a reply used);
     - `test_undrained_large_request_expires` (a worker script that sleeps and never reads, and a request of 2 MiB, larger than the pipe buffer: the request expires at a 0.5-second deadline, within 1 second, and the worker is reaped);
     - `test_cancel_in_flight_request` (a request to the sleeping worker in one task, and a sibling task that counts ticks every 10 ms; the request task is cancelled after 0.3 seconds: `CancelledError`, the worker reaped, and at least 15 sibling ticks during the request);
     - `test_character_bound_too_large` (a patch with more characters than the bound: `too_large`, no text sent);
     - `test_worker_exit_internal_error` (a worker script that exits at once: `internal_error`);
     - `test_worker_isolation` (a spy on `loop.subprocess_exec` sees `-I`, `env={}`, the test directory as `cwd`, `stderr=asyncio.subprocess.DEVNULL` and `start_new_session=True`);
     - `test_large_fast_reply` (old and new sides of 5,000 different lines of about 50 characters, so the patch has about 530,000 characters and is built in less than 0.01 seconds; `max_bytes` and `max_file_bytes` set to 1,000,000. Expect the `patch` result, the same text as `build_patch` in process, within 1 second. A read that waits for the whole reply in the buffer fails this test, because the reading pauses at 256 KiB);
     - `test_frame_length_bound` (a worker script that announces a frame above 4 times `max_file_bytes`: `internal_error`, the worker stopped and reaped);
     - `test_child_protocol_bounded_buffer` (a child that writes 1 MiB: the reading is paused when the buffer passes 256 KiB and resumed below 128 KiB, and all bytes arrive in order through `read_chunk()`);
     - `test_end_closes_and_reaps` (no child process after the end);
     - `test_stop_with_paused_stdout` (a worker script that first writes 1 MiB to `stdout`, then sleeps and never reads; a 2 MiB request with a 0.5-second deadline, so the `stdout` reader of the capture pauses while the write waits: the request ends with `too_slow` within 0.5 + 2 seconds, the drain reached the end of the file, no stop-limit warning is in `caplog`, the worker is reaped, and no partial patch is used);
     - `test_stop_child_order` (a spy sees the close of `stdin`, then `os.killpg`, then the drain, then the exit, then `transport.close()`; and no `os.killpg` when the return code is already set).

   Then run `uv run --python 3.12 pytest tests/test_workspace_capture.py -v -k "stop_with_paused_stdout or undrained_large_request or cancel_in_flight_request"` → expect the same 3 tests `PASSED` on Python 3.12, where a stop that only waits blocks (the CI jobs on 3.11 and 3.12 check this again after the push).
   - `TestFill`: `test_max_files` (ten entries with `max_files = 3`: 3 entries, `omitted_files: 7`), `test_text_above_max_file_bytes` (`too_large`), `test_budget_fill` (200 texts of 10 KiB to 64 KiB: `truncated: true`, `budget` on the later entries, whole texts only), `test_reserve_longest_codes` (a fill up to `max_bytes = 4096`, then `ok` changed to `partial`/`timeout` and `budget` to `timeout`: the length stays at or below 4,096) and `test_reason_priority`.

   Proves: the text part of **Changes and texts**, the worker part of **Slow patch**, and the fill part of **Limits** and **Capture time**, before any capture uses them.
8. Implement files mode with the reader, the copy guard, the text builder and the fill:
   - **Baseline map.** Size, `st_mtime_ns` and `sha256` for regular files; the kind, `st_ino` and `st_mtime_ns` for other entries.
   - **Name form.** `match_form` for matching and output; native names for opens.
   - **Walk.** The second walk compares with the map. Above the hash limit it uses the size and the modification time.
   - **Content.** It comes from the buffer of the one read, through the text builder.
   - **Skipped and refused entries.** `.git` entries are skipped. Refused entries are dropped and counted, with `partial`/`changed_during_capture`.
   - **Refused platform.** With `capture_supported()` false, the recorder gives the refusal object and calls no reader function.

   Run `uv run pytest tests/test_workspace_capture.py -v -k "files_mode"` → expect these tests to show `PASSED`:
   - `TestFilesMode`: `test_files_mode_added_modified_deleted` (with `content`, `size` and `sha256`), `test_files_mode_binary`, `test_files_mode_hash_limit_uses_size_and_mtime`, `test_files_mode_dot_git_entries_skipped` (a directory, a file and a link), `test_files_mode_fifo_is_other`, `test_files_mode_link_entry`, `test_files_mode_link_to_link_modified` (`modified`, no text) and `test_files_mode_refused_platform_no_read` (a spy on the reader);
   - `TestExclusions`: `test_files_mode_exclusions` (the Codex home, staged names, an `exclude` entry, an ASCII case variant excluded, a non-ASCII case variant kept, and a change to a repo-provided `.claude/skills/<other>` file kept), `test_files_mode_unicode_macos` (macOS only: a decomposed name below a composed `exclude` entry, and a composed name below a decomposed `exclude` entry, are excluded; other decomposed names are shown composed and opened by their native name) and `test_files_mode_unicode_linux` (Linux only: a composed and a decomposed name are two entries, and an `exclude` entry matches only its own form);
   - `TestCopyGuard`: `test_files_mode_copy_guard` (a copy and a hard link of an operator `auth.json`, and a copy of the refreshed Codex home file: `null` facts, and no credential bytes or hex `sha256` in the output; an instrumented reader shows that the text and the facts come from the pass that the guard checked) and `test_files_mode_codex_copy_unreadable` (`guard_incomplete`, no entries);
   - `TestCaptureSwap::test_files_mode_swap`, parametrized over the 5 cases of step 4, with the expected results of the design for each;
   - `TestSwapUnderLoad::test_files_mode_under_load` (2 seconds, captures in a loop, no marker text or outside name in any result);
   - `TestRootIdentity::test_files_mode_root_replaced` and `test_files_mode_root_removed` (`error`/`changed_during_capture`, and the instrumented reader sees no other read).

   Proves: the **Files mode** criterion, and the files-mode parts of **Exclusions**, **Copy guard**, **POSIX parent swap**, **POSIX swap under load**, **Root identity** and **Unsafe platform**.
9. Implement the private git directory and the git command runner:
   - **Layout and snapshot.** The layout of the design, made through `prepare_private_storage` without `git init`, with the configuration snapshot (8 keys from the worktree plus the fixed keys) and the `pathspecs` file. Python writes these files through the descriptor of `capture-<random>`. Each private path in the git environment and in the private configuration (`core.hooksPath`, `core.excludesFile`, `core.attributesFile`) is built from the canonical path.
   - **Preflight.** `git --version` (below 2.32 gives `git_unsafe`), the two `rev-parse` calls and the `config --get` calls, after the storage check, with the preflight environment (the inherited environment with every `GIT_*` variable removed, and no private variable).
   - **Private environment.** For every later command: every inherited `GIT_*` variable removed, then the private variables of the design, with `GIT_ATTR_NOSYSTEM=1`.
   - **Executable.** The absolute git path from `shutil.which("git")`, used for every command and check.
   - **Checks before each private command.** First the object store check (`git_failed` when the recorded object directory is gone), then `config --list --show-scope -z` (a result that is not exactly the snapshot in the `local` scope gives `git_unsafe`). After a failed check, no further git command runs.
   - **Command runner.** An awaitable runner on `loop.subprocess_exec` with the `ChildProtocol` of step 7 (`start_new_session=True`, `stderr` to `DEVNULL`) that streams the output with `read_chunk()` under one absolute deadline, and uses `stop_child` of step 7 at the time limit or on a cancellation. No stderr goes into a result or a log.
   - **Test hook.** A hook runs before each git command.
   - **Real-git fixture.** The session fixture runs the check of step 1 with the same executable, and calls `pytest.fail` with the message `git does not apply GIT_CONFIG_GLOBAL and GIT_CONFIG_NOSYSTEM (a git wrapper, or git older than 2.32): put a real git binary first on PATH, for example $(dirname "$(xcrun --find git)") on macOS` when it fails.
   - **Git version in the log.** `pytest_report_header` in `tests/conftest.py` also prints `git --version`, so the CI log shows the git that the tests used.

   Run `uv run pytest tests/test_workspace_capture.py -v -k "TestPrivateGitDirectory or TestConfigurationCheck"` → expect these tests to show `PASSED`. They call the preflight and the command runner directly, on a test worktree, with no capture:
   - `TestPrivateGitDirectory::test_no_template_hooks`. An `init.templateDir` with a hook in the user configuration does not reach the private directory.
   - `TestPrivateGitDirectory::test_snapshot_keys_only`. The private `git/config` holds the 8 snapshot keys with the values of the worktree and the fixed keys, and nothing else.
   - `TestPrivateGitDirectory::test_environment_of_each_command`. A spy on the command runner sees, on each preflight command, the inherited environment with no `GIT_*` variable and no private variable; and, on a private command (`ls-files -z`), `GIT_ATTR_NOSYSTEM=1`, `GIT_CONFIG_NOSYSTEM=1`, the private `GIT_CONFIG_GLOBAL`, `GIT_DIR` and `GIT_INDEX_FILE`, and no inherited `GIT_*` variable. With a base given through a link, each private path in that environment and in the private configuration starts with the canonical path.
   - `TestPrivateGitDirectory::test_missing_object_store_git_failed`. With the recorded object directory removed before a private command, the result is `git_failed`, and the spy sees no `config --list` call after the object store check.
   - `TestConfigurationCheck`, skipped on Windows. The test home has a user configuration with a marker key, and each wrapper logs its subcommands:
     - `test_wrapper_drops_global`;
     - `test_wrapper_sets_system` (it drops `GIT_CONFIG_NOSYSTEM` and sets `GIT_CONFIG_SYSTEM` to a file with a marker key);
     - `test_wrapper_adds_parameters`.

     Each gives `git_unsafe`, with no command after the failed `config` call in the log.
   - `TestConfigurationCheck::test_old_git_version`. A fake git that answers `git version 2.31.0` gives `git_unsafe` from the preflight, before any private command.
   - `TestPrivateGitDirectory::test_runner_stop_with_paused_stdout`. A fake git that writes 1 MiB to `stdout` and then sleeps; the consumer does not read, so the `stdout` reader pauses. At a 0.5-second deadline the runner gives `timeout` within 0.5 + 2 seconds, the drain reached the end of the file, no stop-limit warning is in `caplog`, the fake git is reaped, and no record of it is used.
   - `TestPrivateGitDirectory::test_runner_stop_leader_exited_helper_holds_stdout`. A fake git (a Python script) forks a helper that keeps `stdout` open and sleeps, writes the helper pid, and exits with code 0 before the stop. With `CHILD_STOP_LIMIT_SECONDS` patched to 0.5 and a 0.5-second deadline, expect `timeout` within 0.5 + 0.5 + 0.5 seconds, one fixed stop-limit warning in `caplog`, the `stdout` pipe transport closed, and no `os.killpg` call after the return code was set (a spy). The `finally` block of the test kills the helper by its pid.

   Run both also on Python 3.12: `uv run --python 3.12 pytest tests/test_workspace_capture.py -v -k "runner_stop_with_paused_stdout or runner_stop_leader_exited"` → expect both `PASSED`.

   Proves: the **Configuration check** criterion, the runner part of **Private git directory**, the git part of **Capture failure** (the object store check), and the git-runner stop of **Capture time**. Step 10 proves the rest of **Private git directory** and **Clean environment** through captures.
10. Implement git mode:
    - **Baseline.** The order of "Baseline after setup" in the design: platform check, root identity, fingerprints, storage, preflight, snapshot, `read-tree` into `baseline.index`, a stream of `ls-files -s -z` for the git link paths and for the excluded tracked names whose bytes are not their name form, the `pathspecs` file (with `:(exclude,literal)` entries for both lists, in the bytes of the index), `add -A --pathspec-from-file`, then a second stream that counts the kept entries that are not git links. These inventory passes keep nothing else. No listing of the repository is kept. Python drops each `diff-files` record of an excluded path.
    - **Capture.** `check_root()`. Then `capture.index` copied from `baseline.index`, `add --refresh --pathspec-from-file` only when the count is above 0, and the streams of `diff-files -z --no-renames --ignore-submodules=all -- . <exclusions>` and `ls-files -z --others --exclude-standard -- . <exclusions>`, with the exclusions in the name form of step 5.
    - **Old blobs.** The protocol of the design: `cat-file --batch-check`, then `cat-file --batch` for the ids within the bounds, a header check (id, `blob`, size), an exact read, and the Python id check (`sha1`, or `sha256` for that object format). `missing` and a digest that is not equal give `null` facts and `changed_during_capture` for that entry. Any other answer gives `git_failed`.
    - **Records.** Deleted entries come from the `diff-files` record (old mode and id from the private index), with no live-parent check. `change` is `modified` when the old and new kinds are the same, else `type_changed`. New sides of tracked records go through the reader: a refused parent part drops the entry, and a refused or missing last part gives `null` facts and `changed_during_capture`. An untracked record (also a nested repository, with a trailing `/`) is confirmed by the reader before the fill: safe parent parts and a successful `lstat` of the last part relative to its parent descriptor, plus an `O_DIRECTORY | O_NOFOLLOW` open for a nested repository. An unconfirmed record is dropped and counted in `omitted_files`, with `partial`/`changed_during_capture`, and never gets a `null`-facts entry. Each record of a file and directory replacement is its own entry.
    - **Copy guard and texts.** The guard of step 6 on both sides, with the remembered `write` targets, then the text builder, the patch worker and the fill of step 7.

    Run `uv run pytest tests/test_workspace_capture.py -v -k "git_mode"` → expect these tests to show `PASSED`:
    - `TestPrivateGitDirectory::test_git_mode_planted_commands_do_not_run`. Each planted command writes a marker file: filter drivers `evil` and `Ev.il` (`clean` and `process`) in the clone configuration with a matching `.gitattributes`, `core.fsmonitor`, `diff.external`, and a `post-index-change` hook in the clone hooks and through a planted `core.hooksPath`. First a positive control runs a normal git command in the worktree and sees each marker file, so the fixture works. Then, after a new fixture, a baseline and a capture make no marker file.
    - `TestPrivateGitDirectory::test_git_mode_race_injection`. The hook adds a new driver to the clone configuration and `* filter=<new>` to `.gitattributes` right before each command of the baseline and of the capture. Expect no marker file. Its positive control shows that the new driver runs with a normal command.
    - `TestPrivateGitDirectory::test_git_mode_user_ignore_and_attributes_ignored`. A default user ignore file, a user ignore file set with `core.excludesFile`, and a default user attributes file under the test home have no effect on the records.
    - `TestPrivateGitDirectory::test_git_mode_tracked_submodule_not_checked`. A tracked submodule has a `core.fsmonitor` command in its own configuration. The positive control runs a normal `git add -A` in the worktree and sees the marker file. Then, after a new fixture, a baseline and a capture make no marker file, and a change inside the submodule gives no entry.
    - `TestCleanEnvironment::test_git_mode_hostile_variables`. `GIT_DIR` and `GIT_INDEX_FILE` set to another repository, `GIT_CONFIG_PARAMETERS` with a filter and `GIT_EXTERNAL_DIFF` set only around the recorder calls give the same capture and no marker file. They are not set around the `WorkspaceManager` calls, which use the ambient environment (`src/airedale/workdir.py:233-260`).
    - `TestGitBaseline::test_git_mode_setup_steps_not_reported` (`write`, `restore` and `remove` steps, then agent changes: only the agent changes, with patches);
    - `TestAgentView::test_git_mode_real_index_head_exclude_unchanged` (the bytes of the real index, `HEAD` and `info/exclude` are the same before and after, and `git status --porcelain` after the baseline is the same as without capture);
    - `TestStorageLocation::test_git_mode_unsafe_storage_no_git_command` (with the unsafe fixture: `unsafe_storage`, and the spy sees no git command);
    - `TestChangesAndTexts`, each with the expected result of the design:
      - `test_git_mode_one_line_change_in_large_file` (100 KiB);
      - `test_git_mode_directory_deleted` (each file is `deleted` with a `-` patch);
      - `test_git_mode_file_to_directory` and `test_git_mode_directory_to_file` (one entry for each record);
      - `test_git_mode_link_to_file` (`type_changed`, no text) and `test_git_mode_link_to_link_modified` (`modified`, no text);
      - `test_git_mode_mode_only` (`no_text_change`);
      - `test_git_mode_crlf_unchanged_absent` and `test_git_mode_crlf_changed_real_lines` (with `core.autocrlf=true`);
      - `test_git_mode_nested_repository` (`kind: "other"`);
      - `test_git_mode_split_index_in_user_config` (`core.splitIndex=true` in the test home before the worktree is made: the capture still works, because the private index is built from the tree);
      - `test_git_mode_empty_baseline_new_file` (an empty tree: the refresh is skipped, and the new file is `added`);
      - `test_git_mode_tracked_submodule_not_reported` (a change inside a tracked submodule and a new commit of it give no entry);
      - `test_git_mode_control_name` (a path with a line feed: `control_name`).
    - `TestVerifiedBytes`:
      - `test_git_mode_change_between_listing_and_read` (the hook changes the file after the listing: the reader's bytes in both the facts and the text);
      - `test_git_mode_tampered_loose_object` (a loose object of the old side of a modified file replaced in the clone: `size`, `sha256` and `binary` all `null`, `changed_during_capture`, no text);
      - `test_git_mode_missing_object` (one loose object of the old side of a modified file removed: `missing`, then `size`, `sha256` and `binary` all `null` and `changed_during_capture` for that entry);
      - `test_git_mode_cat_file_protocol_errors`, parametrized over a fake `cat-file` that answers another id, another type, another size, a reply that ends early, or a nonzero exit code: each gives `git_failed`;
      - `test_git_mode_file_changes_during_read` (the hook makes a file grow during the reader pass: `changed_during_capture`, `null` facts).
    - `TestExclusions`:
      - `test_git_mode_exclusions`: the cases of step 8, plus an `exclude` entry that holds tracked files, and a git wrapper log that shows the exclusion pathspecs on `add -A`, `add --refresh`, `diff-files` and `ls-files`, and no record of an excluded path in the output of `add`, `diff-files` or `ls-files --others` (the two `ls-files -s` inventory passes and the reads of control files are allowed);
      - `test_git_mode_excluded_gitignore_rule_applies`: an excluded `.gitignore` whose rule hides another file; that file is absent, and no byte of the `.gitignore` is in the output;
      - `test_git_mode_decomposed_tracked_name_excluded` (macOS only): the baseline tree holds `café/tracked` in decomposed bytes (committed with `core.precomposeunicode=false`), the repository then has `core.precomposeunicode=true`, and `exclude` has the composed `café`. A setup `write` step and then the agent change the file. Expect the decomposed bytes as an `:(exclude,literal)` entry in the `pathspecs` file, the blob of that name in the private index after the baseline equal to the blob of the tree (git did not hash it), and no entry for it in the capture;
      - `test_git_mode_unicode_macos` (macOS only): a decomposed name below a composed `exclude` entry, and a composed name below a decomposed `exclude` entry, are excluded; the `pathspecs` file holds the composed entry; other names are shown composed;
      - `test_git_mode_unicode_linux` (Linux only, with `core.precomposeunicode=true` in the repository configuration): a composed and a decomposed name are two entries.
    - `TestCopyGuard::test_git_mode_copy_guard`: the cases of step 8, plus a `write` step with a non-canonical `source` path that places a CRLF copy of an operator `auth.json` with `core.autocrlf=true`, which the agent then deletes. Expect a credential copy with no text.
    - `TestCaptureSwap::test_git_mode_swap`: the 5 cases of step 4, through a git-mode capture, with the git-mode results of the design. For a link before the `stat` of a directory that git listed a file below, the entry is dropped and counted in `omitted_files`, with `status: "partial"`.
    - `TestCaptureSwap::test_git_mode_restored_parent_missing_leaf`: a git wrapper for `ls-files --others` adds the records `d/outside-name` and `d/outside-repo/` below a real directory `d` that holds neither (the result of a swap during the git walk, which a test cannot pause), and the record `d/link/` for a link `d/link` to an outside directory. Expect the three names and any outside name absent from the output and from a report, `omitted_files` three higher than in the same capture without the wrapper, an instrumented `os.open` with no call for the target of `d/link`, `status: "partial"` and `reason: "changed_during_capture"`;
    - `TestCaptureSwap::test_git_mode_unconfirmed_name_with_budget`: the same wrapper with `max_bytes = 4096` and `max_file_bytes = 4096`, plus two confirmed untracked control files `a1.txt` and `a2.txt` with a text of about 3,000 characters each. Expect `a1.txt` with its text and `a2.txt` with `text_omitted: "budget"`, so the budget branch ran, and the same absence and counts for the wrapper records;
    - `TestSlowPatch::test_git_mode_slow_patch`: a modified tracked file with the slow input of step 7 (20,000 lines on each side, 10,000 swapped pairs), and a later file in path order with a small change. Expect `too_slow` within 3 seconds, no `patch` key, the `size`, `sha256` and `binary` of the reader pass, no child process left, and the patch of the later file;
    - `TestSwapUnderLoad::test_git_mode_under_load`, `TestRootIdentity::test_git_mode_root_replaced` and `TestRootIdentity::test_git_mode_root_removed`, as in step 8.

    Proves: the **Git baseline**, **Agent view**, **Changes and texts**, **Verified bytes**, **Private git directory** and **Clean environment** criteria, the git parts of **Storage location** and **Slow patch**, and the git-mode parts of **Exclusions**, **Copy guard**, **POSIX parent swap**, **POSIX swap under load** and **Root identity**.
11. Implement the time limit, and check the limits through both captures:
    - **Time limit.** `CAPTURE_TIME_LIMIT_SECONDS = 60.0`, read through an injectable clock. A limit during the listing gives `error`/`timeout`. A limit during the texts gives `timeout` only to the entries without a final result, `null` facts to the entries with no copy-guard decision, and drops and counts the untracked records with no confirmation. The deadline of each patch request is at or before the capture deadline.

    Run `uv run pytest tests/test_workspace_capture.py -v -k "TestLimits or TestCaptureTime"` → expect these tests to show `PASSED`:
    - `TestLimits`: `test_max_files_through_capture` and `test_length_bound` (at or below `max_bytes` with many changes, also with non-ASCII text), each parametrized over both modes;
    - `TestCaptureTime` (with a controlled clock, in both modes):
      - `test_timeout_in_text_step` (`partial`/`timeout`, `timeout` only on entries without a final result, `credential_copy` and `not_a_file` kept);
      - `test_full_budget_then_timeout` (`max_bytes = 4096`, filled, then the time limit: the length stays at or below 4,096);
      - `test_changed_during_capture_has_priority`;
      - `test_timeout_before_guard_decision` (`null` facts and `timeout`);
      - `test_timeout_in_listing` (`error`/`timeout`);
      - `test_timeout_before_confirmation` (git mode: the clock passes the limit before the reader pass of an untracked record; the record is absent, counted in `omitted_files`, with `partial`/`timeout`);
      - `test_capture_limit_during_patch` (git mode, the slow input of step 7; the test hook at the start of the patch request moves the controlled clock to 0.5 seconds before the capture limit, so the expiry comes during the patch and not during the git listing: `text_omitted: "timeout"`, `partial`/`timeout`, no child process left, no partial patch, and the facts kept).

    Proves: the **Limits** and **Capture time** criteria through the captures, and the capture-limit part of **Slow patch**.
12. Implement the private report and the summary:
    - **Report.** `write_failed_run_report(capture)` writes `workspace-run-<time>-<id>.json` through `open_private_report`, only for a capture with entries. Any `Exception` gives one fixed warning and `not_written`.
    - **Summary.** `metadata_summary(...)` returns only the 8 fields of the design.

    Run `uv run pytest tests/test_workspace_capture.py::TestPrivateReport -v`, then `uv run pytest -q && uv run ruff check . && uv run pyright` → expect these tests to show `PASSED`:
    - `test_report_written_0600` (POSIX);
    - `test_report_has_no_credential`;
    - `test_empty_capture_no_report`;
    - `test_report_failure_not_written` (a capture with entries and `open_private_report` patched to raise: no file, the fixed warning and `not_written`);
    - `test_empty_capture_report_none` (a failed run with a capture that has no entries: no call to `open_private_report`, and `report: "none"`);
    - `test_summary_fields_only`.

    Also expect all checks green, then run `jj commit -m "feat(workdir): capture workspace changes before cleanup"`.
    Proves: the report and summary rules that step 14 uses.

### Run wiring (commit `feat(experiment): add workspace capture to run output and failed-run reports`)

13. In `src/airedale/types.py`, add `HarnessResult.workspace: dict[str, Any] | None = None`. `to_output_data()` adds `workspace` only when it is set. Extend `tests/test_types.py` → `uv run pytest tests/test_types.py -v -k HarnessResult` → expect `test_to_output_data_shape` (four keys without capture) and `test_to_output_data_with_workspace` (five keys) to show `PASSED`.
    Proves: the output shape stays the same without capture (part of the **Success path** criterion).
14. In `src/airedale/experiment.py`, change `_task_body`:
    - **Open.** When `scenario.workdir` has `capture`, open the recorder after `workspace()` and before `create_runner`, with git mode when `workdir.repo` is set. Measure `elapsed` before the capture.
    - **Capture.** Run it outside any `except` block on success, on a runner `Exception` and on `RunTimeoutError`. Run none on `CancelledError`, `KeyboardInterrupt` and `SystemExit`.
    - **Success.** Set `result.workspace`.
    - **Failure.** Write the report, log one fixed line, and raise the same error object.
    - **Metadata.** When `LLMObs.enabled`, call `LLMObs.annotate(metadata={"workspace_capture": ...})` while the task runs.
    - **Contained failures.** Catch each failure of the baseline, the capture, the report, the annotation and the recorder cleanup, so that none of them can replace the run outcome.

    Add an optional `scenario` argument to `run_cell` in `tests/conftest.py`. Create `tests/test_experiment_capture.py`. The tests set `experiment_module.LLMObs.enabled` to `True` and record `annotate` calls with a flag that shows that the task had not returned yet → `uv run pytest tests/test_experiment_capture.py tests/test_experiment_timeout.py tests/test_experiment_errors.py -v` → expect these tests to show `PASSED`:
    - `TestCaptureSuccessPath`: `test_success_output_has_workspace` (with the `annotate` call while the task runs; this proves the call site only, as the design states) and `test_no_capture_four_keys`;
    - `TestCaptureRunnerErrorPath`:
      - `test_runner_error_same_object` (a spy on `safe_error` gets the runner's exception object, and the row error is the same sanitized text as without capture);
      - `test_runner_error_report` (POSIX: a `0600` report with the capture, a summary with only fixed codes and numbers, and one fixed log line);
      - `test_runner_error_report_not_written` (a capture with entries and `open_private_report` patched to raise: no file, a fixed warning and `not_written`).
    - `TestCaptureTimeoutPath::test_timeout_capture_after_cancel`: the `RunTimeoutError` text pattern of `tests/test_experiment_timeout.py:48-58`, the capture after the runner was cancelled, and a report on POSIX.
    - `TestCaptureCancellation::test_outside_cancel_no_capture`: the same `CancelledError`, no capture call and no report.
    - `TestCaptureFailure`:
      - `test_clone_objects_deleted` (a modified tracked file and the clone object directory deleted by the runner: the object store check gives a successful row with `error`/`git_failed`, with no `config --list` call after the check, and no `fatal` in the output or in `caplog`);
      - `test_baseline_failure_still_runs_runner`;
      - `test_injected_failures_keep_outcome` (parametrized over the capture, the report, the annotation and the recorder cleanup, for a success and for a runner error).
    - `TestWindowsRefusal`, in files mode so that it runs on Windows with no git, with `capture_supported` patched to `False` on POSIX and unpatched on Windows: `test_refused_success`, `test_refused_runner_error` and `test_refused_timeout`. Each gives a capture object with `error`/`unsafe_platform` and no entries, no call to the reader (a spy) and the run result unchanged. The two failed runs write no report file and have `report: "none"`.
    - The existing timeout and error tests.

    Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and run `jj commit -m "feat(experiment): add workspace capture to run output and failed-run reports"`.
    Proves: the **Success path**, **Runner error path**, **Timeout path**, **Cancellation** and **Capture failure** criteria, and the code part of **Windows**.

### Docs (commit `docs: document workspace capture`)

15. Update `README.md` ("Working directories" and "Private report of a failed run") and `AGENTS.md` (the `workdir` contract in section 2.1, the `HarnessResult` contract in section 4, and the summary in section 5). Change `.github/workflows/ci.yml` so that both test jobs run `uv run pytest -rs`, which keeps the session header and lists each skipped test with its reason in the log. Add one step to `test-windows (py3.13)` after the suite: `uv run pytest tests/test_experiment_capture.py::TestWindowsRefusal -v`, which prints the id and the result of each refusal test. Then check each item on its own:
    - Run `for t in "capture = true" "max_file_bytes" "workspace-run-" "credential_copy" "workspace_capture" "unsafe_platform" "unsafe_storage" "git_unsafe" "changed_during_capture" "too_slow" "Linux and macOS" "user cache directory" "safe reader"; do grep -q -- "$t" README.md && echo "README ok: $t" || echo "README MISSING: $t"; done`.
    - Run the same loop for `AGENTS.md` with `"capture"`, `"workspace"`, `"workspace_capture"`, `"unsafe_platform"` and `"private git directory"`.
    - Run `jj commit -m "docs: document workspace capture"`.

    → expect one `ok` line for each item and no `MISSING` line.
    Proves: the **Docs** criterion. The Reviewer reads the text at PR review.

### Full checks and PR update

16. Run the CI commands locally, with the git of step 1 → `uv run ruff format --check . && uv run ruff check --no-fix . && uv run pyright && uv run pytest -rs` (no `-q`, so the session header is printed) → expect all green, the header line with `git version` 2.32 or later, and no test that reports the real-git failure message.
    Proves: the change passes the same checks as the required CI jobs, on POSIX.
17. Push and update the PR:
    - Move the branch and push: `jj bookmark set romain.marcadier/capture-workspace-changes -r @- && jj git push --bookmark romain.marcadier/capture-workspace-changes`.
    - Update the PR description with the `jj-pr` rules of the workflow: WHY before WHAT, links only to GitHub or Jira issues, no CI test list, `Fixes: DataDog/airedale#40`.
    - Run the grep check of the PR description rules on the body file.
    - After the push, read all review threads again with GraphQL (`reviewThreads`, with `isResolved`, the path, the line and the first comment). Do not use the counts of the starting conditions.
    - Reply in each unresolved thread with the design section that handles it. For the threads of 2026-12-07, these are: "Platforms" for Windows; "Capture", deleted entry, for whole-directory deletions; "Private git directory", location, for the cache; "Constraints", one source for each output byte, for the guard and the patch bytes; "Capture", old blobs, for the object store; and "Private git directory", check of the configuration and trust contract, for the wrapper. A new thread gets its own answer, or a fix and a new commit.
    - Resolve each thread with the GraphQL `resolveReviewThread` mutation, because `main` needs resolved conversations before a merge. Then read the threads again.

    → expect no output from the grep, the new head on the PR, a reply in each thread that was unresolved, and zero threads with `isResolved: false` in the last read.
    Proves: the PR text matches the content, and each review thread has an answer.
18. Request a readiness check on the pushed head from the Reviewer. The Reviewer reads the checks of that head with `gh pr checks 88 -R DataDog/airedale --json name,bucket --jq '[.[] | select(.name != "devflow/mergegate")]'`. Nobody waits on `devflow/mergegate`, which needs a human. In the `test-windows (py3.13)` log, the Reviewer checks the header line `git version` and the output of the `TestWindowsRefusal` step → expect `pass` for `checks (format, lint)`, `test (py3.11)`, `test (py3.12)`, `test (py3.13)`, `test (py3.14)`, `test-windows (py3.13)`, `verify LICENSE-3rdparty.csv`, `CodeQL` and the three `Analyze (...)` checks, and the lines `test_refused_success PASSED`, `test_refused_runner_error PASSED` and `test_refused_timeout PASSED` in the Windows log.
    Proves: the **Windows** criterion and the Linux matrix.

### Live check of the harness files

19. Run a throwaway script outside the repository, one run per engine:
    - **Engines and auth.** Claude with `anthropic/claude-sonnet-4-6` (`ANTHROPIC_API_KEY` or the gateway configuration). Codex with `openai/gpt-5.5` (`OPENAI_API_KEY`, the gateway configuration or `codex login`). Pi with `anthropic/claude-sonnet-4-6` and `harness = "pi"`.
    - **Run.** An empty workspace from `WorkspaceManager` with `capture = true`, `create_runner` with a scenario that has no skills and no MCP servers, and the prompt `Reply with the word OK. Do not use tools.`
    - **Output.** For each engine, print only `<engine>: status=<status> reason=<reason> total_files=<n> omitted_files=<n> truncated=<bool> entries=<n>` and, for each entry, the first part of its path when it is `.claude`, `.codex`, `.pi` or `.dd-ai-devx-codex-home`, else `<other>`. Never print a path, a text or a fact.

    Command: `uv run python <scratch directory>/live_capture.py claude codex pi` → expect, for each engine, `status=ok reason=None total_files=0 omitted_files=0 truncated=False entries=0`. Any other status (for example `unsafe_platform` or `baseline_failed`) means that the check did not run, not that it passed.
    - **An engine writes a file.** If an engine writes a file that holds a credential, add its path to the exclusion rules with a test (as in step 5). Commit it as `fix(workdir): exclude <path> from the workspace capture`, and run steps 16 to 18 again.
    - **Other file found.** List it in the README as a known harness file.
    - **No credentials.** Report `Live check: not run (<missing item>)`. The **Harness files** criterion then stays unproved until someone runs the script.

    Proves: the **Harness files** criterion.

### Remove the design and plan files

20. After steps 1 to 19, delete the review documents and ask for a readiness check of the new head → `rm _docs/design.md _docs/plan.md && jj commit -m "chore: remove design and plan documents" && jj bookmark set romain.marcadier/capture-workspace-changes -r @- && jj git push --bookmark romain.marcadier/capture-workspace-changes` → expect `gh pr view 88 -R DataDog/airedale --json files,isDraft,headRefOid` to show no `_docs/` file, `isDraft: true` and the new head, and a readiness request for that head. The PR leaves draft only through the readiness steps of the workflow.
    Proves: the review documents do not reach `main`, and the readiness check covers the final head.

## Safe stop and recovery

- **Safe stop points.** After the commits of steps 3, 4, 12, 14 and 15, the suite is green and the branch can stay as it is. Stop there when a run ends. Do not stop in the middle of a step with a failing suite.
- **A step fails.** Fix it inside the same step. To start the step again, run `jj restore` on the files of that step. To drop a whole unpushed change, run `jj abandon @`. Do not change a test expectation to match the code unless the design states the new expectation.
- **Real-git failure message.** Put the real binary first on `PATH` (step 1), and run the tests again. Do not weaken the check of the configuration, and do not skip the tests.
- **The reader follows a link, or reads through a part replaced between its check and its open, in a test.** Stop the step and fix the reader. Do not mark the test as expected to fail. If no fix within the design rules exists, stop and report to the Delivery Lead. The issue goes back to `design`.
- **A planted command runs, or a positive control does not.** A planted command that runs means a defect: stop and fix it, or report to the Delivery Lead if the private configuration cannot block it (back to `design`). A positive control that fails means a broken fixture: fix the fixture before any negative test counts.
- **A design rule cannot be met** (for example, the CI git is older than 2.32). Stop, keep the last green commit, and report the evidence to the Delivery Lead. The issue goes back to `design`. Do not change the design rule in the code.
- **CI fails only on Windows.** A platform skip is allowed only for the POSIX-only tests: the reader, the captures, the wrappers, the report mode and the FIFO. `test_capture_refused` must run on Windows. Any other Windows failure is a defect to fix in the code.
- **After a push.** Do not rewrite pushed commits. Fix with a new commit on top. The config commit of step 3 is rewritten with `jj squash` only because it is not pushed yet.
