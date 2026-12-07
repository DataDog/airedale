# Plan: capture the workspace changes of each run before cleanup

## Execution brief

- **Goal.** Implement the approved `_docs/design.md` (sha256 `0fd6f1703ef4f33f7fd507d26208af2098139d69cc66379b5e987f28e5f5a1d0`) in draft PR [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88). Use the branch `romain.marcadier/capture-workspace-changes`, with one PR and the five `jj` commits that the steps name. The design choices are closed. This plan only orders the work and names the check for each success criterion of the design.
- **Order.** Configuration, then the capture module (files mode, git hardening, git mode, limits, reports), then the run wiring, then the docs, then the full checks, the live check and the removal of the review documents. Each group ends with green tests and one commit, so the work can stop safely after each commit.
- **Riskiest step.** Step 6 (git hardening). If it is wrong, a command from the repository or agent git configuration runs during the capture. The step has its own tests with planted filters, a planted hook, hostile `GIT_*` variables and a git wrapper that drops the overrides.
- **Real git for the tests (required).** The capture fails closed when git does not apply `GIT_CONFIG_*` overrides. On the planner machine, the agent sandbox has a `git` shim that drops all `GIT_CONFIG_*` variables (observed on 2026-12-07). With that shim, every git-mode capture test gives `reason: "git_unsafe"`. Thus the Implementer runs the test suite with a real git binary first on `PATH` (step 2). The tests do not skip on a shim: they fail with a message that names the cause, so CI can never lose these checks without notice.
- **Rules from the review of the design PR.** Copilot left 4 review threads on `_docs/design.md` in [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88) (2026-12-07 10:11, before the approval). Each one completes a rule that the design already states, and no design choice changes. The implementation applies all 4:
  - **Baseline tree in the patch call.** The per-file patch call is `git diff-index --cached -p <baseline tree> -- ':(literal)<path>'`. Without the tree, git prints its usage text (observed with git 2.54).
  - **Hooks off.** The overrides include `core.hooksPath=<empty directory of the recorder>`, and the check of the overrides includes this key. A `post-index-change` hook ran during `git add` and during `git write-tree` on a temporary index, and did not run with this override (observed with git 2.54). Without the key, the design constraint "no command from the repository or agent git configuration runs during the capture" is not met.
  - **Copy guard on the old side too.** In git mode, a `modified`, `deleted` or `type_changed` regular file is also compared with the known credential files through its old blob. A `write` step with `source` can put a copy of `auth.json` in the workspace before the baseline, and a deletion patch would show it. A match makes the entry a credential copy, with the same `null` fields and no patch call. This keeps the design invariant "no value that comes from a credential copy goes to the output or the report".
  - **The empty object must fit.** The configuration parser builds the object with no entries, with the longest values of each field (`mode: "files"`, `status: "partial"`, `reason: "unreadable_paths"`, `truncated: false`, 20-digit counts) and the configured `limits`, including `exclude`. When its `json.dumps(..., ensure_ascii=True)` length is above `max_bytes`, the result is a `ConfigError`. The `exclude` list has no length limit, so without this check the 4,096 minimum alone does not keep the design invariant "the length is never above `max_bytes`".

## Starting conditions

- Verified: `origin/main` is `025265f8546596b416bd9a069516e758535d1898`, and the PR branch head is `086cc6edee17e92bb74da8c25fa9647f5250b816` (`git ls-remote origin`, 2026-12-07).
- Verified: [DataDog/airedale#88](https://github.com/DataDog/airedale/pull/88) is a draft that targets `main`, and its only file is `_docs/design.md` (`gh pr view 88 --json isDraft,files`, 2026-12-07).
- Verified: CI runs `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright`, and `uv run pytest` on Python 3.11 to 3.14 on `ubuntu-latest`. The job `test-windows (py3.13)` runs `uv run pytest` on `windows-latest` (`.github/workflows/ci.yml:39-108`).
- Verified: on `ubuntu-latest` (Ubuntu 26.04, image `20261122.9.1`) and `windows-latest` (image `windows-2025-vs2026`, version `20261123.321.1`), the runner git is 2.56.1, with Git LFS 3.8.1. This git is above the 2.31 minimum for `GIT_CONFIG_COUNT` (actions/runner-images readmes, read 2026-12-07). Git LFS can put `filter.lfs.*` keys in the runner configuration, so CI also exercises the filter overrides.
- Verified: the `run_cell` fixture runs the real `experiment_task`, a real `WorkspaceManager` and the real ddtrace `Experiment.run`. Its scenario is fixed at `ScenarioConfig(name="s1")` (`tests/conftest.py:372-410`). The `ddtrace_experiment` fixture replaces `LLMObs` with `enabled = False` and an `annotate` that does nothing (`tests/conftest.py:329-369`).
- Verified: `open_private_report` raises `OSError` on Windows (no `dir_fd`) and creates mode `0600` files elsewhere (`src/airedale/private_report.py`).
- Verified: the planner machine has a sandbox `git` shim that drops `GIT_CONFIG_*`. `xcrun --find git` gives the real binary, `/Library/Developer/CommandLineTools/usr/bin/git` (git 2.54), which applies the overrides (observed on 2026-12-07).
- Verified: the capture removes `GIT_CONFIG_GLOBAL` with all other `GIT_*` variables, so git reads the global configuration of `HOME`. In the agent sandbox, an include in the global configuration of the user could not be read (`fatal: unable to access ... Operation not permitted`, observed on 2026-12-07). The capture tests therefore set `HOME`, `XDG_CONFIG_HOME` and `USERPROFILE` to a temporary directory.
- Assumed: `uv sync` works on the Implementer machine, and the suite passes on the PR head before any change. Step 1 checks this. If it is false, stop before any change and report the failing test to the Delivery Lead as a pre-existing defect.
- Unknown: whether the `git` on the Implementer `PATH` applies `GIT_CONFIG_*` overrides. Read-only check in step 2. If it does not, put the real binary first on `PATH` for every test command of this plan.
- Unknown: which files Claude Code, the Codex app-server and pi write into the workspace by themselves. Step 17 checks this. If one writes a file that holds a credential, add its path to the exclusion rules with a test, in the same PR. Any other file stays visible as a change and is listed in the README.
- Unknown: whether the Implementer machine has the credentials for the live check (step 17). Read-only check: `test -n "$ANTHROPIC_API_KEY"` (or a gateway configuration for the provider), `codex login status`, `pi --version`. If it does not, the Implementer reports `Live check: not run (<missing item>)`, and the Delivery Lead asks Romain to run the script of step 17 (about 5 minutes).

## Steps

### Prepare

1. Check out the PR branch and start a new change → `jj git fetch && jj bookmark track romain.marcadier/capture-workspace-changes@origin && jj new romain.marcadier/capture-workspace-changes && jj describe -m "wip: capture workspace changes before cleanup" && uv sync && uv run pytest -q` → expect the working copy on top of `086cc6ed`, `_docs/design.md` present, and all tests pass.
   Proves: the work starts from the approved design head, with a green suite.
2. Check that the `git` on `PATH` applies overrides → `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=airedale.probe GIT_CONFIG_VALUE_0=yes git config --get airedale.probe` → expect `yes`. If it prints nothing, use the real binary for all test commands of this plan, for example `export PATH="$(dirname "$(xcrun --find git)"):$PATH"` on macOS, and run the probe again → expect `yes`.
   Proves: the git-mode tests run against a git that applies the overrides, as the CI git does.

### Configuration (commit `feat(config): parse workdir capture settings`)

3. In `src/airedale/config/experiment.py`, add the frozen `WorkdirCaptureConfig` (`max_bytes = 262144`, `max_files = 200`, `max_file_bytes = 65536`, `exclude = ()`) and `WorkdirConfig.capture: WorkdirCaptureConfig | None = None`. Add `capture` to `_WORKDIR_KEYS` and parse `true`, `false` and a table. Check the ranges and `max_file_bytes <= max_bytes`. Add the new `exclude` check: remove one leading `./` and one trailing `/`, then refuse empty entries, `.`, empty, `.` or `..` parts, absolute paths, backslashes and NUL. Add the check that the empty object fits (see the execution brief) in the same module: `capture_envelope(capture, *, mode, status, reason, truncated, total_files, omitted_files)` returns the object without `files`, and the parser measures it with the longest values. Step 4 builds every capture result from this function, so the fields of the object have one source, and this step does not import `airedale.workspace_capture`, which does not exist yet. Add `TestWorkdirCapture` to `tests/test_config_experiment.py` → `uv run pytest tests/test_config_experiment.py -k TestWorkdirCapture -q` → expect these tests to pass:
   - `capture = true` gives the default limits; a table gives its values; `false` and no key give `None`;
   - a string, an unknown key, `max_bytes = 4095`, `max_bytes = 2000001`, `max_files = 0`, `max_files = 10001`, `max_file_bytes = 0` and `max_file_bytes` above `max_bytes` each raise `ConfigError`;
   - each of `""`, `.`, `./`, `/abs`, `a/../b`, `a//b`, `a/./b`, `foo\bar` and a NUL character raises `ConfigError`, and `./node_modules/` becomes `node_modules`;
   - an `exclude` list too long for `max_bytes` raises `ConfigError`;
   - a scenario `workdir` replaces `[defaults.workdir]` with its `capture`;
   - in `tests/test_cli.py`, `main([str(config), "--dry-run"])` on a file with an invalid `capture` returns `2`.

   Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and `jj commit -m "feat(config): parse workdir capture settings"` with a body that gives the why.
   Proves: the **Config** criterion of the design, and the check that keeps the empty object within `max_bytes`.

### Capture module (commit `feat(workdir): capture workspace changes before cleanup`)

4. Create `src/airedale/workspace_capture.py` (with the Apache-2.0 and Datadog header, 2026). It imports `WorkdirCaptureConfig` and `capture_envelope` from `airedale.config.experiment`, and the config module never imports it. Add the exclusion rules: the Codex home (`airedale.harness.codex.ISOLATED_CODEX_HOME_DIRNAME`), staged skill names for the engine (`airedale.harness.runner_engine`, `airedale.skills._derive_skill_name`), directories that hold `airedale.skills.STAGED_MARKER`, the scenario `exclude` entries, and `.git` in files mode. Matching ignores letter case. Add the copy guard hash set (`.dd-ai-devx-codex-home/auth.json` in the workspace, `CodexRunner._operator_codex_home() / "auth.json"`, `airedale.harness.pi._operator_agent_dir() / "auth.json"`). Create `tests/test_workspace_capture.py` with an autouse fixture that sets `HOME`, `XDG_CONFIG_HOME` and `USERPROFILE` to `tmp_path` → `uv run pytest tests/test_workspace_capture.py -k TestExclusionRules -q` → expect the rules to match `.DD-AI-DEVX-CODEX-HOME/auth.json`, `.claude/skills/<staged>/SKILL.md` for a Claude engine, a marker directory under `.codex/skills`, and `node_modules/x` for `exclude = ["node_modules"]`; and not to match `.claude/skills/<repo skill>/SKILL.md` or `node_modules2/x`.
   Proves: the exclusion rules are one function that both modes use, as the design requires.
5. Implement files mode: the baseline map after setup (kind, size, `sha256` up to the 64 MiB hash limit), the second walk without following links, opening with `O_NOFOLLOW` and checking with `fstat`, the NUL rule on the first 8,000 bytes, full `content` for text files at or below `max_file_bytes`, and the copy guard. Add `TestFilesMode`, plus the files-mode cases of `TestExclusions` and `TestCopyGuard` → `uv run pytest tests/test_workspace_capture.py -k "TestFilesMode or (TestExclusions and files) or (TestCopyGuard and files)" -q` → expect these tests to pass:
   - an empty workspace with a `write` step, then agent changes, gives `added` and `modified` text files with `content`, `size` and `sha256`; a binary file with `binary: true` and `text_omitted: "binary"`; and the `write` file as `deleted` with `text_omitted: "deleted"`;
   - a FIFO is `kind: "other"` and is not opened (POSIX only);
   - a symbolic link to `auth.json` is `kind: "symlink"` with no text;
   - the Codex home, staged skills (by name and by marker), an `exclude` entry and a case variant of the Codex home name are absent, and a change to a repo-provided `.claude/skills/<other>` file is present;
   - a copy and a hard link of the Codex home `auth.json` are listed with `text_omitted: "credential_copy"` and `size`, `sha256` and `binary` set to `null`. Neither the credential bytes nor their hex `sha256` are in `json.dumps` of the capture.

   Proves: the **Files mode** criterion, and the files-mode parts of the **Exclusions** and **Copy guard** criteria.
6. Implement the git hardening layer (riskiest step):
   - An environment with every inherited `GIT_*` variable removed, then `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0`, plus `--no-pager`.
   - Overrides through `GIT_CONFIG_COUNT`: `core.fsmonitor=false`, `core.hooksPath=<empty directory in the temporary directory of the recorder>`, `gc.auto=0`, `advice.addEmbeddedRepo=false`, and four keys for each filter driver. Driver names come from `git config -z --name-only --get-regexp '^filter\.'`, as the text between `filter.` and the last `.`.
   - The check of the overrides before each `git add` and before `git write-tree`. A failed check gives `reason: "git_unsafe"`.
   - Pathspecs: `-- .`, then `:(exclude,icase,literal)<path>` for each exclusion.
   - `--no-ext-diff --no-textconv --no-renames` on each diff command.
   - A session fixture that runs the probe of step 2 and calls `pytest.fail` with the message `git drops GIT_CONFIG_* overrides (a git wrapper, or git older than 2.31): put a real git binary first on PATH, for example $(dirname "$(xcrun --find git)") on macOS` when the probe fails. The message names no file of `_docs/`, because step 18 deletes them.

   Add `TestGitHardening`, `TestCleanEnvironment` and `TestOverrideCheck` (real git; `TestOverrideCheck` is skipped on Windows) → `uv run pytest tests/test_workspace_capture.py -k "TestGitHardening or TestCleanEnvironment or TestOverrideCheck" -q` → expect these tests to pass:
   - Planted commands each write a marker file: filter drivers `Ev.il` and `lfs` (`clean` and `process`) with a matching `.gitattributes`; `core.fsmonitor`; `diff.external`; a `post-index-change` hook, both in `.git/hooks` and through a planted `core.hooksPath`. No marker file exists after a baseline and a capture.
   - The test process sets `GIT_DIR` and `GIT_INDEX_FILE` to another repository, `GIT_CONFIG_PARAMETERS` with a planted filter, and `GIT_EXTERNAL_DIFF` to a marker script. The capture is the same as without them, and no marker file exists.
   - A `git` wrapper first on `PATH` removes the `GIT_CONFIG_*` variables and then runs the real git. The capture is `status: "error"`, `reason: "git_unsafe"`, the filter marker file does not exist, and no `git add` ran (the wrapper logs each subcommand to a file).

   Proves: the **Git hardening**, **Clean environment** and **Override check** criteria, and the hook rule of the execution brief.
7. Implement git mode:
   - **Baseline.** `git rev-parse --absolute-git-dir` with the clean environment, a copy of the real index into the temporary directory of the recorder, `git add -A -- . <exclusions>` on the copy, then `git write-tree`.
   - **Capture.** A second index copy and `git add -A --ignore-errors`; the stream of `git diff-index --cached --raw -z <baseline tree>` (keep the first `max_files` entries, count the rest); facts from the workspace file (size, `sha256`, NUL rule) or from the old blob (`git cat-file blob`) for a deleted file.
   - **Copy guard on both sides.** Check the new file and the old blob, before any patch call.
   - **Patches.** One patch call per path, `git diff-index --cached -p <baseline tree> -- ':(literal)<path>'`, read up to `max_file_bytes + 1` bytes.
   - **Read bounds.** Skip the patch call for an `added` file above `max_file_bytes` and for a `deleted` file whose old blob is above it. Never skip a `modified` or `type_changed` file because of its size.

   Add `TestGitBaseline`, `TestAgentView`, `TestPatchBounds`, and the git cases of `TestExclusions` and `TestCopyGuard`. Each test builds a repository, then a `WorkspaceManager` worktree with `core.autocrlf=false` in the local configuration of the repository → `uv run pytest tests/test_workspace_capture.py -k "TestGitBaseline or TestAgentView or TestPatchBounds or (TestExclusions and git) or (TestCopyGuard and git)" -q` → expect these tests to pass:
   - `write`, `restore` and `remove` setup steps, then agent edits, additions and deletions: only the agent changes are listed, each with its patch, and no setup change is listed;
   - the real index bytes, `HEAD` and `info/exclude` are the same before and after the baseline and the capture, and `git status --porcelain` after the baseline is the same as in a workspace without capture;
   - a one-line change in a tracked 100 KiB text file has its `patch` under the default limits;
   - a symbolic link replaced by a file, next to a modified file, gives a `type_changed` entry whose `patch` holds both `diff --git` blocks, and the next file has its own correct patch;
   - a patch above `max_file_bytes` gives only that file `text_omitted: "too_large"`, and the other files keep their patches;
   - a nested repository with no commit gives `status: "partial"`, `reason: "unreadable_paths"`, and the other paths are listed;
   - the exclusion cases of step 5 give the same result in git mode;
   - a copy and a hard link of `auth.json`, and a `write` step with `source` that places a copy of `auth.json` which the agent then deletes, are each a credential copy with `null` fields and no patch. Neither the bytes nor the hex `sha256` of `auth.json` are in the capture.

   Proves: the **Git baseline**, **Agent view** and **Patch bounds** criteria, the git-mode parts of the **Exclusions** and **Copy guard** criteria, and the old-side guard and the tree operand of the execution brief.
8. Implement the fill order and the time limit:
   - **Fill order.** Sort by path. Add the empty object, then the names up to `max_files` within `max_bytes`, then whole texts in path order. Give `too_large` or `budget`, and stop the text step when the remaining budget cannot hold an empty text field. Measure with `json.dumps(..., ensure_ascii=True)`.
   - **Time limit.** `CAPTURE_TIME_LIMIT_SECONDS = 60.0`. A limit during the listing gives `error`/`timeout`. A limit during the texts gives `partial`/`timeout` and `text_omitted: "timeout"`. Stop the git processes on the limit and on cancellation.

   Add `TestLimits` and `TestCaptureTime` → `uv run pytest tests/test_workspace_capture.py -k "TestLimits or TestCaptureTime" -q` → expect these tests to pass:
   - with `max_files = 3`, ten changes give three entries and `omitted_files: 7`;
   - one text above `max_file_bytes` gets `too_large`;
   - 200 patches of 10 KiB to 64 KiB give `status: "ok"`, `truncated: true`, `budget` on the later files and whole texts only;
   - the `json.dumps(..., ensure_ascii=True)` length is at or below `max_bytes` in each case, also with non-ASCII text (parametrized over both modes);
   - for each `status` and `reason` value, the object without entries is not longer than the length that the parser of step 3 measured for the same configuration;
   - a time limit patched to 0.5 seconds, with a patch call slowed by a test double, keeps the listing and gives `status: "partial"`, `reason: "timeout"` and `text_omitted: "timeout"` on the files without text;
   - a slow listing gives `status: "error"`, `reason: "timeout"`.

   Proves: the **Limits** and **Capture time** criteria.
9. Implement the private report and the metadata summary:
   - `write_failed_run_report(capture)` writes `workspace-run-<time>-<id>.json` through `open_private_report`, only when the capture has at least one entry. Any `Exception` (an `OSError` on Windows) gives one fixed warning.
   - `metadata_summary(capture, run_failed, report)` returns only `mode`, `status`, `reason`, `truncated`, `total_files`, `omitted_files`, `run_failed` and `report`.

   Add `TestPrivateReport` (mode check skipped on Windows; a Windows-only case expects no file and the fixed warning) → `uv run pytest tests/test_workspace_capture.py -k TestPrivateReport -q` → expect a `0600` file under `$AIREDALE_OUTPUT_DIR` that holds the capture JSON; for a capture with a credential copy, a report file that does not hold the credential bytes or their hex `sha256`; no file for an empty capture; and a summary whose values are only fixed codes, booleans and integers. Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and run `jj commit -m "feat(workdir): capture workspace changes before cleanup"`.
   Proves: the report rules that the error and timeout paths of step 11 use.

### Run wiring (commit `feat(experiment): add workspace capture to run output and failed-run reports`)

10. In `src/airedale/types.py`, add `HarnessResult.workspace: dict[str, Any] | None = None`. `to_output_data()` adds `workspace` only when it is set. Extend `tests/test_types.py` → `uv run pytest tests/test_types.py -k HarnessResult -q` → expect exactly the four keys without capture, and five with it.
    Proves: the output shape stays the same without capture (part of the **Success path** criterion).
11. In `src/airedale/experiment.py`, change `_task_body`:
    - **Open.** When `scenario.workdir` has `capture`, open the recorder after `workspace()` and before `create_runner`, with git mode when `workdir.repo` is set. Measure `elapsed` before the capture.
    - **Capture.** Run the capture outside any `except` block on success, on a runner `Exception` and on `RunTimeoutError`. Run no capture on `CancelledError`, `KeyboardInterrupt` and `SystemExit`.
    - **Success.** Set `result.workspace`.
    - **Failure.** Write the report, log one fixed line, and raise the same error object.
    - **Metadata.** When `LLMObs.enabled`, annotate `metadata.workspace_capture`.
    - **Baseline failure.** It gives `status: "error"`, `reason: "baseline_failed"`, and the run continues.

    Add an optional `scenario` argument to the `run_cell` fixture in `tests/conftest.py`. Create `tests/test_experiment_capture.py` with `TestCaptureSuccessPath`, `TestCaptureRunnerErrorPath`, `TestCaptureTimeoutPath`, `TestCaptureCancellation` and `TestCaptureFailure`. These tests set `experiment_module.LLMObs.enabled` to `True` and record `annotate` calls → `uv run pytest tests/test_experiment_capture.py tests/test_experiment_timeout.py tests/test_experiment_errors.py -q` → expect these tests to pass:
    - a runner that writes a file gives a row with `output["workspace"]` that lists it, and without capture the row output has exactly the four keys of today;
    - a runner that writes a file and raises `ValueError` gives row output `None`, the same error type and text as the same run without capture, a `0600` report that lists the file, a metadata summary with only fixed codes and numbers, and one fixed log line that names the report;
    - a runner that writes a file and then blocks, with `timeout_seconds=0.2`, gives the same `RunTimeoutError` text pattern as `tests/test_experiment_timeout.py:48-58`, a capture after the runner was cancelled, and a report;
    - an outside cancellation gives the same `CancelledError`, no capture call (a spy on `capture`) and no report;
    - a runner that removes the worktree git directory (found with `git rev-parse --absolute-git-dir`) on a successful run gives a successful row with `status: "error"` and `reason: "git_failed"`, and the text `fatal` is not in the serialized output or in the `caplog` text;
    - the existing timeout and error tests stay green.

    Then run `uv run pytest -q && uv run ruff check . && uv run pyright` → expect all green, and run `jj commit -m "feat(experiment): add workspace capture to run output and failed-run reports"`.
    Proves: the **Success path**, **Runner error path**, **Timeout path**, **Cancellation** and **Capture failure** criteria.

### Docs (commit `docs: document workspace capture`)

12. Update the docs:
    - `README.md`, "Working directories": the `capture` key and its table, the limits, the `exclude` rules, a note that `output.workspace` holds file content and goes to LLM Observability, the limit of the copy guard, and the trust note about git configuration.
    - `README.md`, "Private report of a failed run": the file `workspace-run-<time>-<id>.json`.
    - `AGENTS.md`: the `workdir` contract in section 2.1, the `HarnessResult` contract in section 4 (`workspace` key), and the `metadata.workspace_capture` summary in section 5.

    Then run `grep -n "capture = true\|workspace-run-\|credential_copy\|workspace_capture\|git_unsafe" README.md AGENTS.md` → expect matches in both files for the setting, the report name, the copy guard, the metadata summary and the fail-closed reason. Then run `jj commit -m "docs: document workspace capture"`.
    Proves: the **Docs** criterion (the Reviewer reads the text at PR review).

### Full checks and PR update

13. Run the CI commands locally, with the real git of step 2 → `uv run ruff format --check . && uv run ruff check --no-fix . && uv run pyright && uv run pytest -q` → expect all green, and no test reports the real-git failure message.
    Proves: the change passes the same checks as the required CI jobs.
14. Push, then update the PR description with the `jj-pr` rules of the workflow (WHY before WHAT, links only to GitHub or Jira issues, no CI test list, `Fixes: DataDog/airedale#40`). Reply in each of the 4 Copilot review threads with the commit that handles it → `jj bookmark set romain.marcadier/capture-workspace-changes -r @- && jj git push --bookmark romain.marcadier/capture-workspace-changes`, then run the grep check of the PR description rules of the workflow on the body file → expect no output from the grep, the new head on the PR, and a reply in each thread.
    Proves: the PR text matches the content, and the review threads have an answer.
15. Wait for the CI result of the pushed head, in one foreground call, because the **Windows** criterion of the design is a CI check → `gh pr checks 88 -R DataDog/airedale --watch` → expect `checks`, the `test (py3.11)` to `test (py3.14)` jobs and `test-windows (py3.13)` to pass.
    Proves: the **Windows** criterion (the suite passes on Windows, the Windows report case expects no file and a fixed warning, and the symbolic-link tests skip where links cannot be made), and the Linux matrix.
16. Check the git version that CI used, only if a git-mode test fails only in CI → `gh run view <run id> --log | grep -i "git version"` → expect 2.31 or later. If it is older, stop and report to the Delivery Lead: this changes an assumption of the design.
    Proves: a CI-only failure is not caused by a git without `GIT_CONFIG_COUNT`.

### Live check of the harness files

17. Run a throwaway script outside the repository, one run per engine (Claude, Codex, pi):
    - Use an empty workspace from `WorkspaceManager`, with `capture = true`.
    - Use `create_runner` with a scenario that has no skills and no MCP servers, and the prompt `Reply with the word OK. Do not use tools.`
    - Print `json.dumps(capture["files"])`.

    Command: `uv run python <scratch directory>/live_capture.py claude codex pi` → expect `[]` for each engine.
    - **Credential path found.** If an engine writes a file that holds a credential, add its path to the exclusion rules with a test (as in step 4). Commit it as a new commit `fix(workdir): exclude <path> from the workspace capture`, and repeat steps 13 to 15.
    - **Other file found.** Any other file is listed in the README as a known harness file.
    - **No credentials on the machine.** Report `Live check: not run (<missing item>)` to the Delivery Lead.

    Proves: the **Harness files** criterion.

### Remove the design and plan files

18. After steps 1 to 17 are complete and the local tests pass, delete the review documents → `rm _docs/design.md _docs/plan.md && jj commit -m "chore: remove design and plan documents" && jj bookmark set romain.marcadier/capture-workspace-changes -r @- && jj git push --bookmark romain.marcadier/capture-workspace-changes` → expect `gh pr view 88 -R DataDog/airedale --json files,isDraft` to show no `_docs/` file and `isDraft: true`. The PR leaves draft only through the readiness steps of the workflow.
    Proves: the review documents do not reach `main`.

## Safe stop and recovery

- **Safe stop points.** After each commit of steps 3, 9, 11 and 12, the suite is green and the branch can stay as it is. Stop there when a run ends. Do not stop in the middle of a step with a failing suite.
- **A step fails.** Fix it inside the same step. To start the step again, run `jj restore` on the files of that step. To drop a whole unpushed change, run `jj abandon @`. Do not change a test expectation to match the code unless the design says the new expectation.
- **Real-git failure message.** Put the real binary first on `PATH` (step 2) and run the tests again. Do not weaken the check of the overrides or skip the tests.
- **A new way for git to run a command.** If the tests of step 6 show one that a configuration key controls, add the key to the overrides and to their check, with a planted case. If no key can block it, stop and report to the Delivery Lead. This goes back to `design`.
- **A design rule cannot be met** (for example, the git of CI is older than 2.31, or ddtrace drops the metadata summary). Stop, keep the last green commit, and report the evidence to the Delivery Lead. The issue goes back to `design`; do not change the design rule in the code.
- **CI fails only on Windows.** Fix the test with a platform skip only where the design allows it: the report mode, the FIFO, the symbolic links and the git wrapper. Any other Windows failure is a defect to fix in the code.
- **After a push.** Do not rewrite pushed commits. Fix with a new commit on top.
