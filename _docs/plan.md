# Plan: remove the names that `/bin/sh` adds to the agent environment

## Execution brief

- **Goal.** Implement the approved design (`_docs/design.md`, `SHA-256` `9389d29cdc256fc034e2cc7d8d8e4b4c471cb8b70d8635611f1e953527952aee`) on the draft PR [DataDog/airedale#104](https://github.com/DataDog/airedale/pull/104), branch `romain.marcadier/strip-shell-startup-env`. After the change, the Claude and Codex CLIs do not get `SHLVL` or `PWD` from the `/bin/sh` wrapper of a long or spaced install path, unless the parent, `set` or the runner gives the name.
- **First action.** Step 1: make the checkout a `jj` repository and start a new change on the PR head.
- **Riskiest step.** Step 10 (the only push). It moves the PR bookmark in a checkout that shares its Git repository with other checkouts, and `jj` signs the commits at that time. Step 1 and step 10 say how to move only the PR bookmark, and how to check that the PR head is the pushed commit.
- **Shape of the work.** One `jj` commit per step that changes files, with a conventional-commit subject and a body that says what and why (`AGENTS.md`, "Version control — jj (Jujutsu), never git"). Every new file starts with the Apache-2.0 header (year 2026) and `from __future__ import annotations` (`AGENTS.md` section 8). All commits go to the PR in one push (step 10). So no red head is pushed, and no step waits for CI.
- **CI.** The Implementer does not wait for CI. After step 12, the Delivery Lead gets the hand-off, and the Reviewer's `### PR readiness` report reads the CI of the pushed head, with the log checks of step 12. The failure before the fix is shown locally instead: on macOS (step 2) and in a Linux container with dash as `/bin/sh` and with bash (step 3). Reason: the runtime of the Implementer does not let it wait for CI, and the container runs the same tests with the same shells as `ubuntu-latest`.
- **Contracts.** The new constant `SHELL_START_NAMES`, the changed `resolve()` and the test helper `shell_wrapped_launcher()` have their contracts in the design, section "Contracts of new and changed code". This plan adds no other new function, type, file format or command.
- **Time.** About 50 minutes of local work. Each Linux container run takes about 10 seconds after the first image download (observed: 9.7 s and 7.5 s). The CI that the Reviewer reads takes about 5 minutes (the CI of head `92bd661` ran from 12:15:42 to 12:20:45 UTC).
- **Where each design success criterion is proved.**

| Design success criterion | Steps |
|---|---|
| The reported test passes through a shell wrapper | 2 (red on macOS), 3 (red on Linux), 4 (green on macOS), 5 (green on Linux), 12 (green in CI, read by the Reviewer) |
| The launcher keeps parent and `set` values and removes shell names | 2, 3, 4, 5, 12 |
| Codex gets no shell names | 2, 3, 4, 5, 12 |
| The resolver rule is exact | 4, 12 |
| The reported failure is gone in a real long install | 8 |
| The rule is documented | 6 |
| No other behavior changes (also the lint, format and type checks) | 7, 12 |

## Starting conditions

- Verified: [DataDog/airedale#104](https://github.com/DataDog/airedale/pull/104) is a draft against `main` on branch `romain.marcadier/strip-shell-startup-env`. At the time of this plan, its head is `92bd6613601d519c85da48c5b15948e930109a5b` and it holds only `_docs/design.md` with the `SHA-256` hash above (`gh pr view 104 --json headRefName,headRefOid,files,isDraft`, `shasum -a 256 _docs/design.md`, 2026-12-21). It has no review and no review comment (`gh api repos/DataDog/airedale/pulls/104/comments`, 2026-12-21). Romain approved the design on 2026-12-21.
- Assumed: when the implementation starts, the PR head is one commit after `92bd661` that adds `_docs/plan.md` (this plan). Step 1 checks the head and the files. If the head has other commits, step 1 starts from it anyway, because the bookmark names the PR head.
- Verified: the Implementer checkout is not a `jj` repository (`jj workspace root` returned `There is no jj repo`, Implementer feasibility probe, 2026-12-21), and it is on a new branch at `bed52b0`, not on the PR head.
- Verified: a checkout is a Git worktree of a shared bare repository (`git worktree list`, 2026-12-21). In a copy of such a checkout, `jj git init --colocate` worked (with the warning `Initialized a new colocated jj repo inside a Git worktree`), and `jj` then wrote its bookmark moves to the shared local branch `refs/heads/romain.marcadier/strip-shell-startup-env` (reflog entry `export from jj`). So the plan moves only the PR bookmark, and never runs `jj git push --all` (local probe with a dry-run push, 2026-12-21; the probe ref was restored to `92bd661`).
- Verified: in that probe, `jj new romain.marcadier/strip-shell-startup-env` started a change on the PR head, and `jj git push --remote origin --bookmark romain.marcadier/strip-shell-startup-env --dry-run` reported `move forward from 92bd6613601d to <new commit>`. The user `jj` configuration advances `romain.marcadier/*` bookmarks on commit (`experimental-advance-branches.enabled-branches = ["glob:romain.marcadier/*"]`), so `jj bookmark move ... --to @-` printed `No bookmarks to update`. The plan still runs it, so that the result does not depend on that setting. The same configuration signs commits on push (`revsets.git-sign-on-push = "~signed() & mine()"`, `jj config list`, 2026-12-21), so the commit IDs change when step 10 pushes.
- Verified: `main` is at `bed52b0`, one commit after the PR base `cda1484`. That commit changes only `.github/workflows/ci.yml` (it adds `uv run pyright --pythonplatform Darwin` to the `checks` job) and `CONTRIBUTING.md` (`git diff --stat cda1484 origin/main`, 2026-12-21). The design line numbers stay correct. The PR CI runs on the merge with `main` (`pull_request` trigger, `.github/workflows/ci.yml:7-11`), so step 7 also runs the Darwin type check.
- Verified: CI has `checks (format, lint)`, `test (py3.11)` to `test (py3.14)` on `ubuntu-latest`, `test-windows (py3.13)` on `windows-latest` and `test-macos (py3.13)` on `macos-15`. The Linux and Windows jobs run `uv run pytest -rs`, and the macOS job runs `uv run pytest -v -rs` (`.github/workflows/ci.yml:83`, `:111`, `:140`). None of the files of this plan is in the Windows `pyright` file list of the `checks` job.
- Verified: on macOS the five related test files pass at `92bd661`: `uv run pytest -q -p no:cacheprovider tests/test_agent_env.py tests/test_env_launcher.py tests/test_env_launcher_posix.py tests/test_claude_env.py tests/test_codex_env.py` gives `51 passed, 2 skipped` (2026-12-21).
- Verified: a local spike (not committed) put the 3-line `uv` wrapper in front of the launcher. On macOS, with `/bin/sh` and with `/opt/homebrew/bin/bash`, the Claude names test failed with `'SHLVL'` in `Extra items in the left set`, and a Codex names test found `SHLVL` and `PWD`. With a draft of the resolver rule, the same tests passed, and `tests/test_agent_env.py`, `tests/test_env_launcher*.py`, `tests/test_claude_env.py`, `tests/test_codex_env.py`, `tests/test_pi_isolation.py`, `tests/test_harness_codex.py` and `tests/test_harness_claude.py` gave `248 passed, 2 skipped` (2026-12-21).
- Verified: the same spike in a `python:3.12-slim` container (Debian, `/bin/sh -> dash`, bash at `/usr/bin/bash`, Docker 29.5.2 on this Mac, 2026-12-21) gave, without the fix, these failures only: the Claude `bash` case (`'SHLVL'`), and the Codex test with `/bin/sh` and with `bash`; the Claude `/bin/sh` case passed. With the draft rule: `21 passed, 2 skipped`. In an `ubuntu:24.04` container, `/bin/sh` is dash, which adds only `PWD`, and bash 5.2.21 adds `PWD` and `SHLVL`; both keep a parent `SHLVL=3`. So the container shells are the shells of `ubuntu-latest` (inferred: `ubuntu-latest` is Ubuntu 24.04).
- Verified: tests import support modules as `support.<name>` (`tests/test_claude_env.py:17`, `tests/test_codex_env.py:17`). `tests/support/env_record_cli.py:17-25` records `names` and the values of the names that its second argument lists. `tests/test_codex_env.py:38-70` starts a real `CodexClient` with `codex_bin` and a fake target.

## Steps

### Start on the PR head

1. **Make the checkout a `jj` repository on the PR head.** In the checkout root, run `jj git init --colocate`, then `jj git fetch --remote origin --branch romain.marcadier/strip-shell-startup-env`, then `jj bookmark track romain.marcadier/strip-shell-startup-env --remote=origin` (the message `Remote bookmark already tracked` is fine), then `jj new romain.marcadier/strip-shell-startup-env`, then `uv sync --locked --prerelease=allow` → run `jj log -r @- --no-graph -T 'commit_id ++ "\n"'` and `gh pr view 104 --json headRefOid,files` → expect the same commit ID in both, and `_docs/design.md` and `_docs/plan.md` in the PR files. Expect `shasum -a 256 _docs/design.md` to print the hash of the goal.
   Proves: the work starts on the PR head, with the approved documents, in a `jj` repository.

### Regression tests before the fix

2. **Add the wrapper helper and the wrapper tests.** No product file changes in this step.
   - Create `tests/support/launcher_wrapper.py` with `shell_wrapped_launcher(directory: Path, shell: str) -> Path`, as the design contract says. The file text is the `uv` header, then a 3-line body:

     ```text
     #!<shell>
     '''exec' '<sys.executable>' "$0" "$@"
     ' '''
     import sys
     from airedale.env_launcher import main
     sys.exit(main())
     ```

     It raises `ValueError` when `sys.executable` contains `'`, writes `directory / "airedale-env-launcher"`, sets mode `0o755` and returns the path.
   - In `tests/test_claude_env.py`, add the module constant `BASH = shutil.which("bash")`. It is read at import, before any test removes `PATH`. Parametrize `test_sdk_adds_no_unlisted_environment_names` with `launcher` in `"installed"`, `"/bin/sh"` and `"bash"`. The `"installed"` case is the current test, with no skip. The two wrapper cases skip when `os.name == "nt"` (reason `POSIX shell wrapper`), and the `"bash"` case also skips when `BASH is None` (reason `bash not found`). For a wrapper case, the test makes the wrapper in `tmp_path` and replaces `claude.find_launcher` with `lambda: (wrapper, "distribution")` before `_run_transport`.
   - In `tests/test_env_launcher_posix.py`, add `test_shell_wrapper_adds_no_names`, parametrized with the shell (`"/bin/sh"`, and `BASH` with the same skip) and with these 5 cases. Each case calls `resolve(parent, provider="anthropic", allow=..., deny=..., set_values=...)`, starts the wrapper with `subprocess.run([str(wrapper)], env=env, capture_output=True, timeout=20, cwd=tmp_path)`, where `env` is `base_env()`, the parent, the `set` values and `AIREDALE_ENV_LAUNCH` (the launch spec with target `[sys.executable, str(SCRIPT), str(record), '["SHLVL", "PWD"]', "0"]`). Then it reads the record:
     - parent `{}` → `SHLVL` and `PWD` are not in `names`;
     - parent `{"SHLVL": "3"}` → `values["SHLVL"] == "3"`;
     - parent `{}` and `set_values={"SHLVL": "7"}` → `values["SHLVL"] == "7"`;
     - parent `{}` and `allow=["SHLVL"]` → `SHLVL` is not in `names`;
     - parent `{"SHLVL": "3"}` and `deny=["SHLVL"]` → `SHLVL` is not in `names`.
   - In `tests/test_codex_env.py`, add `test_shell_wrapper_adds_no_codex_names`, skipped on Windows (reason `POSIX shell wrapper`) and when `BASH is None`. It sets `CODEX_HOME` to `tmp_path / "operator"`, removes `SHLVL` and `PWD` with `monkeypatch.delenv(..., raising=False)`, replaces `codex.launch_spec` so that the target is `[sys.executable, str(FAKE_CLI), str(record), "[]", "0"]`, builds `codex.CodexRunner(cwd=tmp_path, env_policy=EnvConfig())`, and starts `CodexClient(CodexConfig(codex_bin=str(wrapper), cwd=str(tmp_path), env=runner._codex_env()))` with the `bash` wrapper. It waits at most 5 seconds for the record, closes the client, and asserts that `SHLVL` and `PWD` are not in `names`.

   Run `uv run pytest -q -p no:cacheprovider tests/test_claude_env.py tests/test_env_launcher_posix.py tests/test_codex_env.py` on macOS → expect exactly these failures: both Claude wrapper cases (`'SHLVL'` in `Extra items in the left set`), the launcher cases "parent `{}`" and "`allow=["SHLVL"]`" for both shells, and the Codex test. Expect all other tests to pass. Then run `uv run ruff format --check .`, `uv run ruff check --no-fix .` and `uv run pyright` → expect no error. Commit `test(env): start the launcher through a /bin/sh wrapper`.
   Proves: on macOS, the new tests fail when a shell is in the start chain and the resolver has no start-name rule.

3. **Run the same tests in a Linux container before the fix.** Make a scratch directory outside the checkout, under the agent working directory (Docker Desktop shares `/Users`), for example `P="$(cd .. && pwd)/linux-check"`, with `mkdir -p "$P"`. Write the committed tree to it with the read-only command `git archive --format=tar -o "$P/src.tar" "$(jj log -r @- --no-graph -T commit_id)"`. Write `"$P/run.sh"`:

   ```sh
   set -e
   pip install -q --root-user-action=ignore uv==0.13.1
   mkdir /work && cd /work && tar -xf /p/src.tar
   uv sync --locked --prerelease=allow -q
   ls -l /bin/sh && command -v bash
   uv run --no-sync pytest -q -p no:cacheprovider tests/test_claude_env.py tests/test_env_launcher_posix.py tests/test_codex_env.py
   ```

   Run `docker run --rm -v "$P:/p:ro" python:3.12-slim bash /p/run.sh` → expect `/bin/sh -> dash`, `/usr/bin/bash`, and exactly these failures: the Claude `bash` case (`'SHLVL'` in `Extra items in the left set`), the launcher case "parent `{}`" for both shells, the launcher case "`allow=["SHLVL"]`" for `bash` only, and the Codex test. Expect the Claude `/bin/sh` case to pass (dash adds only `PWD`, which is in the Claude `keep`), and all other tests to pass. This step makes no commit.
   If `docker run` fails before `pytest` starts (no Docker daemon, or the image or `uv` cannot be downloaded), run `rm -rf "$P"`, keep the first error line for the step 12 hand-off, and go to step 4. Steps 5 and 12 then follow their "no container run" text.
   Proves: on Linux, with the shells of `ubuntu-latest`, the regression tests detect the defect, although the venv path in the container is short.

### Product change

4. **Add the resolver rule and its unit tests.** In `src/airedale/agent_env.py`, add `SHELL_START_NAMES = frozenset({"PWD", "SHLVL"})` next to the other name sets. In `resolve()`, after `rules_for_run(...)` and before the parent filter, compute the upper-case names of `parent`. Then replace `rules` with `EnvRules(rules.allow, rules.deny, tuple(sorted({*rules.always_remove, *absent})))`, where `absent` is each name of `SHELL_START_NAMES` that is not in that set. Add a comment that says why: when the interpreter path is long or has a space, the installer starts the launcher through `/bin/sh`, which adds these names. In `tests/test_agent_env.py`, add the 4 cases of design criterion "The resolver rule is exact" (provider `anthropic`, default policy):
   - `parent={}` → `PWD` and `SHLVL` in `rules.always_remove`;
   - `parent={"SHLVL": "3", "PWD": "/w"}` → neither in `rules.always_remove`, and `env == {"SHLVL": "3", "PWD": "/w"}`;
   - `parent={"shlvl": "1"}` with `windows=False` → `PWD` in and `SHLVL` not in `rules.always_remove`, and `env == {"shlvl": "1"}`;
   - `parent={"PATH": "/bin"}` → `env == {"PATH": "/bin"}`, `keep == ()`, `report.passed == ("PATH",)` and `report.removed == ()`.

   Run `uv run pytest -q -p no:cacheprovider tests/test_agent_env.py tests/test_env_launcher.py tests/test_env_launcher_posix.py tests/test_claude_env.py tests/test_codex_env.py tests/test_pi_isolation.py tests/test_harness_codex.py tests/test_harness_claude.py tests/test_harness_pi.py` → expect all tests to pass, including every test of step 2 and `tests/test_env_launcher.py::test_filter_keep_and_round_trip` (late names still pass under `allow = ["*"]`). Commit `fix(env): remove shell start names that the parent does not have`.
   Proves: the resolver rule removes a shell-added `SHLVL` or `PWD`, keeps a parent, `set` or `keep` value, and does not change `env`, `keep` or `report`.

5. **Run the Linux container again after the fix.** If step 3 had no container run, do not run Docker in this step: `"$P"` does not exist, so go to step 6 (the CI test jobs of step 12 then cover Linux). Otherwise, write the new tree with `git archive --format=tar -o "$P/src.tar" "$(jj log -r @- --no-graph -T commit_id)"`. In `"$P/run.sh"`, add `tests/test_agent_env.py` to the `pytest` line. Run `docker run --rm -v "$P:/p:ro" python:3.12-slim bash /p/run.sh` → expect no failure. Then run `rm -rf "$P"`. If `docker run` fails here before `pytest` starts, also run `rm -rf "$P"`, and keep the first error line for the step 12 hand-off. This step makes no commit.
   Proves: on Linux, with dash and bash, the wrapper tests and the resolver unit tests pass with the fix.

6. **Document the rule.** In `README.md`, in the list after "The following fixed rules apply before `allow` and `deny`:" (`README.md:328`), add at the end of the list: "`SHLVL` and `PWD` pass only when the parent environment has them (in any case), or when `set` or the runner gives them. Reason: when the Python path of the install is long or has a space, the installer starts the launcher through `/bin/sh`, which adds these names." Commit `docs: document the shell start name rule` → run `grep -n "SHLVL" README.md` → expect one match, in that list.
   Proves: the README fixed-rules list has the rule and its reason.

7. **Run the local checks.** Run `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright --pythonplatform Linux`, `uv run pyright --pythonplatform Darwin` and `uv run pytest -q -p no:cacheprovider` → expect all to pass. Expect the pytest count to be the count of `main` plus the new tests, and no new skip on macOS.
   Proves: the change breaks no other test, and the format, lint and type checks of CI pass on this machine.

8. **Probe a real long install and a real spaced install.** On macOS, from the checkout root, for `D="${TMPDIR:-/tmp}/airedale-long-$(printf 'a%.0s' $(seq 1 100))"` and then for `D="${TMPDIR:-/tmp}/airedale sp"`:
   1. `uv venv "$D/.venv" --python 3.12`
   2. `uv pip install --python "$D/.venv/bin/python" -e . pytest pytest-asyncio pytest-mock`
   3. `head -1 "$D/.venv/bin/airedale-env-launcher"`
   4. `"$D/.venv/bin/python" -m pytest -q -p no:cacheprovider tests/test_agent_env.py tests/test_claude_env.py tests/test_env_launcher_posix.py tests/test_codex_env.py`
   5. `rm -rf "$D"`

   → expect `#!/bin/sh` from the `head` command and no failure from pytest, for both directories. This step changes no file and makes no commit.
   Proves: the reported failure is gone in a real install where `uv` writes the wrapper.

### Remove the design and plan files

9. **Remove the design and plan files.** Remove `_docs/design.md` and `_docs/plan.md` in one commit `chore: remove the planning documents` → run `jj diff --stat -r @-` → expect only the two removed files in that commit.
   Proves: the head that step 10 pushes holds no planning documents, so the CI that the Reviewer reads runs on the head that merges.

### Push and hand off

10. **Push all commits to the PR.** Run `jj bookmark move romain.marcadier/strip-shell-startup-env --to @-` (the message `No bookmarks to update` is fine), then `jj log -r 'romain.marcadier/strip-shell-startup-env@origin..romain.marcadier/strip-shell-startup-env' --no-graph -T 'description.first_line() ++ "\n"'` → on the first push, expect the 4 commit subjects of steps 2, 4, 6 and 9, and nothing else. Then run `jj git push --remote origin --bookmark romain.marcadier/strip-shell-startup-env` → expect one line `move forward from <old head> to <new head>` for that bookmark only. Then run `jj log -r romain.marcadier/strip-shell-startup-env --no-graph -T 'commit_id ++ "\n"'` and `gh pr view 104 --json headRefOid,files --jq '.headRefOid, .files[].path'` → expect the same commit ID (after the signature that the push adds), and neither `_docs/design.md` nor `_docs/plan.md` in the files.
    On a later push (after a fix or a revert from "Safe stop and recovery"), the first commits are already on the remote. Then expect the `jj log` range to list only the subjects of the new fix or revert commits since the last push, and the push line to move forward from the last pushed head.
    Proves: the PR head is the signed final commit of this plan, and only the PR bookmark moved.

11. **Update the PR description.** Write the new body to a file and run `gh pr edit 104 --body-file <file>`. Keep the why-before-what text. Replace the sentence "This draft contains the proposed approach for review; it does not yet contain the implementation." with one paragraph that says what the PR now does: the resolver removes `SHLVL` and `PWD` when the parent does not have them; the launcher and the launch spec do not change; tests start the launcher through the `/bin/sh` header that `uv` writes, with `/bin/sh` and with `bash`. Follow the PR description rules of the Implementer → run `gh pr view 104 --json body,headRefOid` → expect the new paragraph, the same head as step 10, no private issue key, no private URL and no `Stacking` heading.
    Proves: the PR description matches the delivered change, and this edit changes no commit.

12. **Hand off to the Delivery Lead.** Do not run `gh pr checks --watch` and do not wait for CI. Post the hand-off with: the head of step 10; the results of steps 2 to 8 (test counts, and the failures before the fix on macOS and in the container); for each of steps 3 and 5 that had no container run, the line `Local Linux container run <before the fix | after the fix>: not done (<first error line>); Linux is covered only by the CI test jobs after the fix`; and these CI checks for the Reviewer's `### PR readiness` report on that head → expect the hand-off to list each check below:
    - `checks (format, lint)`, `test (py3.11)` to `test (py3.14)`, `test-windows (py3.13)` and `test-macos (py3.13)` are green on the head;
    - in each `test (py3.x)` log, no `SKIPPED` line has the reason `POSIX shell wrapper` or `bash not found`, so the new tests ran;
    - in the `test-macos (py3.13)` log, each case of `test_sdk_adds_no_unlisted_environment_names`, `test_shell_wrapper_adds_no_names` and `test_shell_wrapper_adds_no_codex_names` shows `PASSED`;
    - in the `test-windows (py3.13)` log, a `SKIPPED` line with the reason `POSIX shell wrapper` exists for `tests/test_claude_env.py` and for `tests/test_codex_env.py`, and no test fails.

    Proves: the CI proof of the design criteria on the final head has an owner (the Reviewer's readiness report), with checks that a log can show.

## Safe stop and recovery

- **Safe stop points.** Stop only between steps. Before step 10, nothing is pushed: the PR and `main` do not change, and the local commits stay in the checkout. After step 10, the PR head passes the local checks of steps 4 to 8.
- **Undo a step before the push.** `jj abandon <change id>` of the step commit. The steps before it stay valid.
- **Undo after the push.** Make a new commit that reverts the change (`jj revert -r <change id> -B @`), then do steps 10 to 12 again. Do not rewrite pushed commits: they are immutable.
- **Step 1: `jj git init --colocate` fails, or `jj log -r @-` is not the PR head.** Run `jj git fetch --remote origin --branch romain.marcadier/strip-shell-startup-env` again and compare with `gh pr view 104 --json headRefOid`. If they still differ, stop and report both commit IDs to the Delivery Lead: another push changed the PR.
- **Step 2 shows other failures than expected on macOS.** If a wrapper case passes before the fix, the test does not detect the defect: compare its environment with the spike (for example, the test did not remove `SHLVL` from the parent) and fix the test, not the expected result. If an existing test fails, fix the new test code; do not change an existing assertion.
- **Step 3: Docker is not available, or the image cannot be downloaded.** Run `rm -rf "$P"`, then continue with step 4. Step 5 runs no container, and the step 12 hand-off has the `Local Linux container run ... not done` lines with the error. Reason: CI after the fix still runs the tests on Linux; only the proof that they fail without the fix on Linux is missing.
- **Step 3: the Claude `bash` case passes in the container before the fix.** Then bash in the container does not add `SHLVL`, which is against the observed probe. Keep the output, continue with step 4 (macOS still proves the defect), and report it in the step 12 hand-off.
- **Step 4: an existing test fails.** Fix the code, not the assertion. The rule changes only `rules.always_remove`; if a test compares the complete rules or the complete launch spec, report it to the Delivery Lead before you change that assertion.
- **Step 8: `head -1` does not print `#!/bin/sh`.** The installed `uv` writes another form. Report the line and the `uv --version` output in the hand-off. Steps 9 to 12 can continue, because the wrapper tests do not depend on the installer.
- **Step 10: the push lists another bookmark, or the PR head differs from the local bookmark.** Stop. Do not push again. Report the `jj git push` output and both commit IDs to the Delivery Lead.
- **Signed commits.** `jj git push` signs the commits. If signing fails, do not push unsigned commits. Stop and report to the Delivery Lead.
- **The Reviewer finds a red CI job.** It is review feedback on this PR: fix the cause in a new commit, then do steps 7, 10, 11 and 12 again. If the same test also fails on `main`, do not fix it here: report it to the Delivery Lead as a follow-up with the job link.
- **A pin or `main` changes during the work.** Do not change pins in this PR. If `main` changes `src/airedale/agent_env.py`, `src/airedale/env_launcher.py` or a file of this plan, merge `main` into the branch, then run steps 4, 5, 7 and 10 to 12 again.
