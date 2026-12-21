# Type-check macOS code paths in the CI `checks` job

## Problem statement

### Current behavior

- The `checks (format, lint)` job runs on `ubuntu-latest` (`.github/workflows/ci.yml:21-23`). It has 2 pyright steps (observed at `cda14845`):
  - `Type check` runs `uv run pyright` (`.github/workflows/ci.yml:46-47`).
  - `Type check Windows NT reader` runs `uv run pyright --pythonplatform Windows` on 9 named files (`.github/workflows/ci.yml:49-50`).
- When no platform is given, pyright checks the code as the platform that it runs on ([pyright configuration docs](https://github.com/microsoft/pyright/blob/main/docs/configuration.md), `pythonPlatform`). Observed on 2026-12-21 with pyright 1.1.414 on a macOS host: plain `uv run pyright` reported a test error put in the `sys.platform == "darwin"` branch and did not report a test error put in the Linux `else` branch.
- Thus the `Type check` step checks the code as Linux. Pyright treats each branch under `sys.platform == "darwin"` as unreachable and does not check it (inferred from the probe below and the docs).
- Probe (observed on 2026-12-21, at `cda14845`): a deliberate type error in the macOS branch of `prepare_private_storage` (`src/airedale/workspace_capture.py:1017`) gives `0 errors` with `--pythonplatform Linux` and `1 error` with `--pythonplatform Darwin`.
- Other code that only the macOS pass checks: the body of `if sys.platform == "darwin":` at `tests/test_claude_env.py:95`.

### Impact

airedale runs on macOS: CI runs the whole test suite on `macos-15` (`.github/workflows/ci.yml:113-140`). A type error in macOS-only code can merge without a red static check. Tests find it only if a macOS test reaches that line.

### Goals

- CI type-checks all of `src` and `tests` as on macOS, on the existing Linux runner.
- A type error in macOS-only code makes the `checks (format, lint)` job fail on the pull request.
- The contributor guide lists the new pass, so a contributor can run it before pushing.

### Exclusions

- No change to `[tool.pyright]` in `pyproject.toml:83-85`.
- No change to the 2 existing pyright steps (`.github/workflows/ci.yml:44-50`).
- No macOS runner for static checks.
- No documentation of the Windows pass. That gap exists since DataDog/airedale#92 and is a separate change.

### Constraints

- The new step must pass on `main` at the time of merge. Observed at `cda14845`: `uv run pyright --pythonplatform Darwin` gives `0 errors, 0 warnings, 0 informations` and exit code 0.
- The step must use the pyright version in `uv.lock:899-900` (1.1.414), through the same `uv run` call as the other steps.
- The check names of the workflow must not change, so that branch protection rules stay valid.

## Proposed solution

Add 1 step at the end of the `checks` job. It runs pyright as macOS on the default `include` (`src`, `tests`). Update the 2 type-check places in `CONTRIBUTING.md`.

```mermaid
flowchart LR
  install["Install dependencies"] --> fmt["Check formatting"] --> lint["Lint"]
  lint --> tc["Type check: src and tests, as Linux (runner host)"]
  tc --> win["Type check Windows NT reader: 9 files, as Windows"]
  win --> mac["Type check macOS (Darwin): src and tests, as macOS (new)"]
```

### Scope of the pass: the default `include`

The step runs `uv run pyright --pythonplatform Darwin` with no file list. Reasons:
- The full tree passes as macOS today (observed, see `### Constraints`). Thus nothing needs to be left out.
- With no file list, pyright reads `include = ["src", "tests"]` from `pyproject.toml:83-85`. A new file with macOS-only code is checked with no workflow edit.
- The Windows step needs a file list because the full tree fails as Windows: 34 errors, observed on 2026-12-21, all in files outside the 9-file list. The errors are POSIX-only names that the Windows stubs do not have, for example `signal.SIGKILL` at `src/airedale/harness/pi.py:1317`. This is the reason for the list (inferred: the description of DataDog/airedale#92 does not give one). macOS has these POSIX names, so this reason does not apply.

### Step name, placement and text

The step goes directly after `Type check Windows NT reader` (after `.github/workflows/ci.yml:50`), as the last step of the `checks` job. Reasons:
- The default pass stays first, then each extra platform pass follows.
- The change only adds lines. No existing step moves or changes.

The step name is `Type check macOS (Darwin)`. Reasons: "macOS" is the word that a reader of the CI log knows; "Darwin" is the value of the flag, so a search for the flag value finds the step. The name starts with `Type check`, like the 2 other type-check steps.

The step has a short comment, like the comment on `Type check` (`.github/workflows/ci.yml:44-45`). Reason: the name does not tell why a Linux runner checks macOS code. Shape of the new text (the comment wording can change in review; the name and the `run` line cannot):

```yaml

      # Pyright checks the code as the platform that it runs on. On this Linux
      # runner, it skips code under `sys.platform == "darwin"`. This pass
      # checks `src` and `tests` as on macOS.
      - name: Type check macOS (Darwin)
        run: uv run pyright --pythonplatform Darwin
```

### Contract of the new CI step

1. Signature or shape: a step of the `checks (format, lint)` job, named `Type check macOS (Darwin)`, with `run: uv run pyright --pythonplatform Darwin`. Input: the checked-out tree and the environment from `Install dependencies` (`.github/workflows/ci.yml:35-36`). Result: exit code 0 passes the step; a non-zero exit code fails the step and the job.
2. Limits: it checks the files that `include` in `pyproject.toml:83-85` selects (`src` and `tests`), with `pythonVersion = "3.11"` from the same table. It does not check files outside these 2 directories. An empty or invalid input is not possible: the input is the repository tree.
3. Errors: pyright writes each diagnostic as `path:line:column - error: ...` to the step log and exits with code 1. The job fails; no file or state changes. If an earlier step fails, GitHub skips this step, and the job is already red.
4. Memory and size: 1 pyright process. Observed on 2026-12-21 on a macOS arm64 host: about 5 seconds wall time for the full tree. The step creates no file or artifact, so there is nothing to release.
5. Concurrency: the step runs in sequence with the other steps of the job. The other jobs run on other runners and share no state with it. It reuses the pyright download that the `Type check` step already put in the runner cache (inferred from the `pyright` PyPI package behavior).

### Documentation

Update `CONTRIBUTING.md` in 2 places. Reason: `CONTRIBUTING.md:170-176` lists each command of the `checks` job, and `CONTRIBUTING.md:217-235` gives the commands to run "the same checks" before a pull request. Without an update, both texts omit a check that can make CI fail.

1. In the `checks (format, lint)` list, add a line after `CONTRIBUTING.md:175-176`:
   `uv run pyright --pythonplatform Darwin` — the same type check as on macOS, so code that runs only on macOS is also checked.
2. In the local block, replace `uv run pyright` (`CONTRIBUTING.md:230-231`) with 2 commands, and say in the comment line that they check as on Linux (CI) and as on macOS:
   `uv run pyright --pythonplatform Linux` and `uv run pyright --pythonplatform Darwin`.
   Reason for the explicit `Linux` flag: plain `uv run pyright` checks as the host (observed on macOS). On a macOS host, plain `uv run pyright` and the Darwin command would both check as macOS, and no command would check as Linux, as the CI `Type check` step does.

Leave these files unchanged:
- `docs/design/ddtrace-retry-summary-raw-text.md:29`: it records how a past change was verified. It is not a description of CI.
- `AGENTS.md` and `README.md`: they do not mention pyright (observed with `grep -rn pyright` at `cda14845`).

### Existing components

- Reuse: `Install dependencies`, the pyright version from `uv.lock`, the `[tool.pyright]` table.
- Change: `CONTRIBUTING.md` (2 places).
- Add: the `Type check macOS (Darwin)` step.

## Edge cases and invariants

### Edge cases

- New file under `src` or `tests`: the macOS pass checks it, with no workflow edit.
- Linux-only standard library call with no platform guard (for example `os.pidfd_open`): the macOS pass reports an error. This is correct, because the same call fails at run time on macOS. Fix: put the call under `sys.platform == "linux"`, which pyright understands.
- Code under `sys.platform == "win32"`: the macOS pass does not check it. The Windows step still checks it for its 9 files. No change.
- `# pyright: ignore[...]` comments: they apply in each pass. No change.
- An earlier step fails: GitHub skips this step. The job is red, so the merge stays blocked. Only the macOS result comes later, in the next run.

### Invariants

- `pyproject.toml` stays the same.
- The 2 existing pyright steps keep their text and order.
- The job name `checks (format, lint)` stays the same, so the check names of the workflow do not change.
- Each pyright pass uses the same pyright version, from `uv.lock`.

## Alternatives considered

- File list like the Windows step: rejected. The full tree passes as macOS (observed), so a list removes coverage and gives nothing. A list also needs an edit for each new file with macOS-only code. For example, `tests/test_claude_env.py:95` is not in the Windows list.
- Separate CI job for the macOS pass: rejected. It needs a new runner and a new `uv sync` for a check of about 5 seconds. It also adds a new check name, which branch protection does not require until someone adds it.
- Pyright on the `test-macos` runner: rejected. The issue goal is to keep static checks off macOS runners. A type error would also show under a test job name, and the `--pythonplatform` flag gives the same result on Linux (observed probe).
- `pythonPlatform` in `pyproject.toml`: rejected. It is out of scope, and 1 value names only 1 platform, so the gap would move to Linux code.
- `--pythonplatform All`: rejected. Pyright 1.1.414 refuses it: `'All' is not a supported Python platform; specify Darwin, Linux, Windows, iOS, or Android.` (observed on 2026-12-21).
- `if: ${{ !cancelled() }}` on the new step, so it runs after an earlier failure: rejected. The step would also run after `Install dependencies` fails, and add a second, misleading error. The other steps also use the GitHub default.
- Keep plain `uv run pyright` in the local block and add only the Darwin command: rejected. On a macOS host, both commands check as macOS and none checks as Linux.
- No change to `CONTRIBUTING.md`: rejected. Its CI list and its local commands would omit a check that can make CI fail.
- Document the Windows pass in the same change: rejected. The gap exists since DataDog/airedale#92, and its 9-file list needs its own decision on how to keep the guide and the workflow the same.

## Assumptions and risks

- Assumption: the CI result is the same as the local result (0 errors). Basis: same pyright version (`uv.lock:899-900`); same package set on Linux and macOS, because the only platform markers in `uv.lock` are for `win32` and `emscripten` (`uv.lock:450-454`, `uv.lock:627`, `uv.lock:632`, `uv.lock:916`); pyright output follows the flag, not the host (observed probe). If false: the PR CI run shows the diagnostics, and the PR cannot merge until they are fixed. `main` is not affected.
- Risk: future Linux-only code fails the macOS pass. This is the purpose of the check. Mitigation: the `### Edge cases` fix above.
- Risk: longer CI. Observed: about 5 seconds for a full pass on a macOS host. The PR log gives the real CI duration.
- Risk: the comment in the workflow or the guide goes out of date if pyright changes its default platform. Low impact: only the comment becomes wrong. The step result does not change, because the step gives the platform flag.
- No escalation: the change needs no authority that the squad does not have.

## Success criteria

Each criterion has a tag for its check type: `[CI]` is the GitHub Actions run on the pull request, `[local]` is a command on the PR head, `[review]` is a check of the diff.

- `[CI]` The `checks (format, lint)` job on the pull request has a step `Type check macOS (Darwin)` after `Type check Windows NT reader`. Its log ends with `0 errors, 0 warnings, 0 informations`, and the job passes.
- `[CI]` All other jobs of the CI workflow and the LICENSE-3rdparty workflow pass on the pull request.
- `[local]` `uv run pyright --pythonplatform Darwin` on the PR head exits with code 0.
- `[local]` Add the line `probe_bad: int = "x"` to the macOS branch that starts at `src/airedale/workspace_capture.py:1017`, then run `uv run pyright --pythonplatform Linux src/airedale/workspace_capture.py` and the same command with `Darwin`. Expect `0 errors` for Linux and `1 error` for Darwin. Remove the line after the probe; do not commit it. This proves that the new step checks code that the `Type check` step skips.
- `[review]` Apart from the design and plan files under `_docs/`, which are removed before merge, the diff changes only `.github/workflows/ci.yml` and `CONTRIBUTING.md`. The `ci.yml` diff only adds lines. The `run` line is exactly `uv run pyright --pythonplatform Darwin`. `git diff origin/main -- pyproject.toml` prints nothing.
- `[review]` In `CONTRIBUTING.md`, the `checks` list names the Darwin command, and the local block has the `Linux` and `Darwin` commands.

### Review requirements

- Romain approves this design before implementation.
- The Reviewer checks each `[CI]` and `[review]` criterion on the PR head, and the Implementer reports each `[local]` result in the PR hand-off.
- Recommended risk class: not risky. Reason: the change adds a static check and documentation. It changes no runtime code, dependency, permission or configuration. The worst failure is a red check on the pull request.
