# Plan: type-check macOS code paths in the CI `checks` job

## Execution brief

- Outcome: the `checks (format, lint)` job of DataDog/airedale#101 gets the step `Type check macOS (Darwin)`, which runs `uv run pyright --pythonplatform Darwin`. `CONTRIBUTING.md` lists the new pass and gives the platform in the local type-check commands. The approved design (`_docs/design.md`) gives each decision, its reason and the contract of the new step. This plan does not change them.
- Who: the Implementer runs steps 1 to 8 and step 10. The Reviewer runs step 9, and checks the results of steps 7 and 8 again on the PR head.
- First action: run the start-state check, step 1 of `## Steps`.
- Time: about 15 minutes of work, then about 6 minutes of CI. Observed on the PR head `b60fced`: the slowest job, `test-windows (py3.13)`, took 5 minutes 16 seconds.
- Riskiest step: the CI run on the GitHub runner (step 9). The full Darwin pass gave 0 errors on a macOS host and in a Linux x86-64 container, but not yet on `ubuntu-latest`. Step 9 gives the action for each result.
- Push gate: nothing is pushed before the pre-push check of step 7 passes. Step 7 names the commit to check by the PR bookmark, not by `@-`, so it also works when the tip is a merge commit. Each push in this plan runs step 7 first, with the expectation set that step 7 gives for that case.
- Not in this plan: committing `_docs/plan.md` for review, and removing the `_docs/` files before merge. The workflow does these.

## Starting conditions

- Verified: the approved design attachment and `_docs/design.md` at the PR head `b60fced` have the same `sha256` hash, `b4a404aa8f1e15486aa30311dd8f0cd504d5436b3a7e90a2f7e878ae51de594f` (`shasum -a 256` on both, 2026-12-21).
- Verified: `origin/main` is `cda14845`. The PR branch `romain.marcadier/ci-pyright-darwin` has 1 commit on top of it, and that commit adds only `_docs/design.md` (`git log --oneline origin/main..FETCH_HEAD` and `git diff --stat`, 2026-12-21). After the plan review, `_docs/plan.md` is also on the branch.
- Verified: `Type check Windows NT reader` is the last step of the `checks` job. Its `run` line is `.github/workflows/ci.yml:50`, line 51 is blank, and line 52 is `  test:` (read at `cda14845`). A YAML parse gives the step names `Check out the repository`, `Set up uv`, `Install dependencies`, `Check formatting`, `Lint`, `Type check`, `Type check Windows NT reader`.
- Verified: `CONTRIBUTING.md:175-176` is the `uv run pyright` item of the `checks` list. `CONTRIBUTING.md:230-231` is the 2 lines `# Type check` and `uv run pyright`. These are the only 2 pyright lines in the file (`grep -n pyright CONTRIBUTING.md`, at `cda14845`). The list items have 3 spaces of indent, and the continuation lines have 5.
- Verified: `uv run pyright --pythonplatform Darwin` on the full tree gives `0 errors, 0 warnings, 0 informations` and exit code 0. Sources: the design probe on a macOS host, and an independent review probe in a Linux x86-64 container, both at `cda14845` with pyright 1.1.414.
- Verified: a type error added after the line `base = str(Path.home() / "Library" / "Caches")` (the macOS branch at `src/airedale/workspace_capture.py:1017`) gives `0 errors` as Linux and 1 `reportAssignmentType` error at line 1019 as Darwin (design probe, 2026-12-21).
- Verified: on the planning host, `actionlint` 1.7.12 gives no output and exit code 0 for the current `.github/workflows/ci.yml`, and the system `python3` has PyYAML 6.0.3 (2026-12-21).
- Verified: `@-` cannot name the commit to check when the tip is a merge. Source: the Implementer feasibility probe on 2026-12-21: after the merge shape of the `jj-pr-update` skill, `@` and the PR bookmark are the merge commit, `@-` gives 2 parents, and `jj diff --from 'fork_point(main | @-)' --to @-` fails with `Revset @- resolved to more than one revision`.
- Verified: the step 7 commands, with the PR bookmark as the tip, give the expected output in each case of this plan. Source: a planning probe on 2026-12-21 with jj 0.48.0, in a throw-away clone of the PR branch with a local bare repository as the remote (the throw-away pushes used `--config git.sign-on-push=false`; nothing reached GitHub):
  - After the steps 2 and 3 edits and the commit of step 6: the `ci.yml` diff has 5 added and 0 removed lines, `CONTRIBUTING.md` has 5 added and 2 removed lines, and the comment search prints the 4 expected lines.
  - After a new commit on the remote `main` and the merge shape of the `jj-pr-update` skill (`jj new <pr-head>@origin main@origin`, then `jj bookmark move <pr-head> --to @`): the tip has 2 parents and no conflict, the base resolves to the new `main`, and each output is the same as in the first case.
  - After the merge of step 1 (before the edits), then the edits and the commit on top of the merge: the tip has 1 parent and no conflict, the base resolves to the new `main`, the `--stat` lists the same files, and the comment search prints 4 lines. `jj log -r '@ & <pr-head>'` prints the merge commit when `@` is the merge, and prints nothing after `jj commit`.
  - After the revert commit of `## Safe stop and recovery` (`jj restore --from 'fork_point(main@origin | <pr-head>)'`): the base-to-tip diff of `.github/workflows/ci.yml`, `CONTRIBUTING.md`, `pyproject.toml`, `src` and `tests` is empty, and the revert commit removes the 5 `ci.yml` lines and returns `CONTRIBUTING.md` to its base text.
  - The stop commands of `## Safe stop and recovery` for a stop before the push (`jj bookmark set <pr-head> -r <pr-head>@origin`, then `jj abandon '<pr-head>@origin..@ ~ ::main@origin'`), run after a merge and a change commit, moved the bookmark back to `b60fced` with no `*` mark, abandoned the merge, the change and the empty working copy, and left `main@origin` as it was. jj 0.48.0 allows the backward bookmark move and prints a warning for it.
- Verified: `jj git push` signs the commits that it pushes on the Implementer host. Source: the Implementer feasibility probe on 2026-12-21, with a local bare repository as the remote, printed `Updated signatures of 1 commits.`, and the pushed commit had a `gpgsig` header. `jj config get signing.behavior` gives `drop`, so the commit is signed at push time, and its commit ID changes at push time.
- Verified: `gh run list --commit`, `gh run view --json jobs` and `gh run view --job <id> --log` give the step list and the `0 errors, 0 warnings, 0 informations` line of each pyright step. Tested on the CI run `50776138952` of the PR head `b60fced`.
- Verified: the CI and `LICENSE-3rdparty` workflows run on `pull_request` and `merge_group` (`.github/workflows/ci.yml:7-11`, `.github/workflows/license-3rdparty.yml:29-33`). On `b60fced`, `gh pr checks 101` shows each check as `pass`, except `devflow/mergegate`, which is `pending`. That gate is not part of these 2 workflows.
- Assumed: the Implementer's jj checkout tracks the bookmark `romain.marcadier/ci-pyright-darwin@origin`. Check: `jj log -r 'romain.marcadier/ci-pyright-darwin@origin'`. If it is false: run `jj git fetch`, then `jj bookmark track romain.marcadier/ci-pyright-darwin@origin`.
- Assumed: the `ubuntu-latest` runner gives the same Darwin result as the local and container runs. Basis: the same pyright version (`uv.lock:899-900`) and the same package set on Linux and macOS (design, `## Assumptions and risks`). Step 9 checks this, and gives the action for each result.

## Steps

1. Check the start state of the PR branch and of `main`.
   ```bash
   jj git fetch
   jj log --no-graph -r 'main@origin | romain.marcadier/ci-pyright-darwin@origin'
   jj diff --git --from cda14845 --to main@origin .github/workflows/ci.yml CONTRIBUTING.md pyproject.toml
   gh pr view 101 --repo DataDog/airedale --json files -q '[.files[].path]'
   ```
   → Expect: `jj log` shows both revisions. The `jj diff` prints nothing. The PR file list is `_docs/design.md` and `_docs/plan.md`.
   Proves: the edits below apply to the state that the design verified.
   If the `jj diff` is not empty:
   - If the text of the `Type check` or `Type check Windows NT reader` step changed, if a step now follows the Windows step in the `checks` job, or if the 2 `CONTRIBUTING.md` places of step 3 changed: stop and report to the Delivery Lead, because the design premises changed.
   - Else merge `main` into the PR branch before the edits, with the shape of the `jj-pr-update` skill: `jj new romain.marcadier/ci-pyright-darwin@origin main@origin -m "Merge origin/main into romain.marcadier/ci-pyright-darwin"`, then `jj bookmark move romain.marcadier/ci-pyright-darwin --to @`. `jj new` must print no conflict warning; if it prints one, stop and report. Do not push the merge alone: step 8 pushes it with the change, after step 7. Romain's approval of this plan is the confirmation that the skill asks for before its push. Then continue with step 2, and find each edit place by its text, not by its line number.

2. Start the change on top of the PR branch, then add the new step to `.github/workflows/ci.yml`.
   ```bash
   jj new romain.marcadier/ci-pyright-darwin
   jj describe -m "wip: ci: run pyright as Darwin in the checks job"
   ```
   Directly after the line `        run: uv run pyright --pythonplatform Windows src/airedale/nt_files.py ... tests/test_workspace_nt.py` (the last line of the `checks` job), add these 5 lines. The first line is empty. The indent is 6 spaces for the comment and `- name`, and 8 spaces for `run`:
   ```yaml

         # Without a platform flag, pyright on this Linux runner skips the code
         # under `sys.platform == "darwin"`, and airedale also runs on macOS.
         - name: Type check macOS (Darwin)
           run: uv run pyright --pythonplatform Darwin
   ```
   The comment gives only the reason for the step: the gap of the Linux pass, and the platform that needs the check. It does not repeat what the `run` line and `pyproject.toml:84` (`include = ["src", "tests"]`) already show. The design allows this wording: the name and the `run` line are fixed, the comment wording is not (design, `### Step name, placement and text`).
   Then run:
   ```bash
   jj diff --git .github/workflows/ci.yml
   actionlint .github/workflows/ci.yml
   python3 -c 'import yaml; print([s["name"] for s in yaml.safe_load(open(".github/workflows/ci.yml"))["jobs"]["checks"]["steps"]])'
   ```
   → Expect: the diff has 5 lines that start with `+` (the 2 comment lines, `- name`, `run`, and 1 empty line) and no line that starts with `-` (other than the `---` header). `actionlint` prints nothing and exits with code 0. The `python3` list ends with `'Type check', 'Type check Windows NT reader', 'Type check macOS (Darwin)'`.
   Proves: the step has the approved name, `run` line and position, the YAML is valid, and the existing steps did not change.
   If `actionlint` or PyYAML is not installed: skip that command. The CI run in step 9 also rejects an invalid workflow file.

3. Update the 2 type-check places in `CONTRIBUTING.md`.
   - After the 2 lines of the `uv run pyright` item (`CONTRIBUTING.md:175-176`, which end with `dependency types.`), add these 2 lines. The first line has 3 spaces before `-`, and the second line has 5 spaces before `macOS,`, like the item above:
     ```markdown
        - `uv run pyright --pythonplatform Darwin` — the same type check as on
          macOS, so code that runs only on macOS is also checked.
     ```
   - Replace the 2 lines `# Type check` and `uv run pyright` (`CONTRIBUTING.md:230-231`) with these 3 lines:
     ```bash
     # Type check as on Linux (like CI), then as on macOS
     uv run pyright --pythonplatform Linux
     uv run pyright --pythonplatform Darwin
     ```
   Then run `jj diff --git CONTRIBUTING.md`.
   → Expect: 2 added lines in the `checks` list; in the local block, 2 removed lines (`# Type check`, `uv run pyright`) and 3 added lines. No other line changes.
   Proves: the `checks` list names the Darwin command, and the local block has the `Linux` and `Darwin` commands.

4. Run the local type checks on the changed tree.
   ```bash
   uv sync --locked --prerelease=allow
   uv run pyright --pythonplatform Linux;  echo "exit=$?"
   uv run pyright --pythonplatform Darwin; echo "exit=$?"
   ```
   → Expect: each pyright run ends with `0 errors, 0 warnings, 0 informations` and `exit=0`.
   Proves: `uv run pyright --pythonplatform Darwin` on the content of the PR head exits with code 0, and the change did not break the Linux pass.
   If the Darwin run reports an error: do not change `src` or `tests`. Write the `path:line` of each error in the hand-off, and stop before step 6. A Darwin error on unchanged code means that `main` has a type error in macOS-only code: the Delivery Lead handles it as a separate defect.

5. Run the negative probe, then remove it.
   ```bash
   python3 - <<'EOF'
   p = "src/airedale/workspace_capture.py"
   s = open(p).read()
   anchor = '        base = str(Path.home() / "Library" / "Caches")\n'
   assert s.count(anchor) == 1
   open(p, "w").write(s.replace(anchor, anchor + '        probe_bad: int = "x"\n'))
   EOF
   uv run pyright --pythonplatform Linux  src/airedale/workspace_capture.py; echo "exit=$?"
   uv run pyright --pythonplatform Darwin src/airedale/workspace_capture.py; echo "exit=$?"
   jj restore src/airedale/workspace_capture.py
   jj diff --stat
   ```
   → Expect: the Linux run prints `0 errors, 0 warnings, 0 informations` and `exit=0`. The Darwin run prints 1 `reportAssignmentType` error at `workspace_capture.py:1019`, `1 error, 0 warnings, 0 informations` and `exit=1`. After `jj restore`, `jj diff --stat` lists only `.github/workflows/ci.yml` and `CONTRIBUTING.md`.
   Proves: the new step checks code that the `Type check` step skips, and the probe line is not in the change.
   If `assert` fails: the anchor line moved or changed on `main`. Use the first line of the `elif sys.platform == "darwin":` body in `prepare_private_storage` as the anchor instead, and expect the error on the line after it.

6. Commit locally, and point the PR bookmark at the commit. Do not push in this step. Copy the commands from the rendered text: the `EOF` line must start at column 1.
   ```bash
   jj commit -m "$(cat <<'EOF'
   ci: run `pyright --pythonplatform Darwin` in the `checks` job

   Pyright checks code as the platform that it runs on. The `checks` job
   runs on Linux, so pyright skips each `sys.platform == "darwin"` branch,
   and a type error in macOS-only code does not fail CI.

   Add a `Type check macOS (Darwin)` step that checks `src` and `tests` as
   macOS. List it in `CONTRIBUTING.md`, and give the platform in the local
   type-check commands, because plain `uv run pyright` on a Mac checks as
   macOS and not as Linux.
   EOF
   )"
   jj bookmark set romain.marcadier/ci-pyright-darwin -r @-
   jj log --no-graph -r romain.marcadier/ci-pyright-darwin -T 'description.first_line() ++ "\n"'
   jj diff --stat
   ```
   → Expect: `jj log` prints the subject line of the commit message above. `jj diff --stat` prints `0 files changed, 0 insertions(+), 0 deletions(-)`, because the working copy is a new empty commit on top of the bookmark.
   Proves: the whole change is 1 commit, and the PR bookmark names it.

7. Run the pre-push check of the whole PR diff. Run this step before each push in this plan, and do not push when an expectation fails.
   ```bash
   TIP=romain.marcadier/ci-pyright-darwin
   BASE="fork_point(main@origin | $TIP)"
   jj log --no-graph -r "$TIP" -T 'if(conflict, "conflict", "no conflict") ++ " parents=" ++ parents.len() ++ "\n"'
   jj diff --stat --from "$BASE" --to "$TIP"
   jj diff --git  --from "$BASE" --to "$TIP"
   jj diff --git  --from "$BASE" --to "$TIP" .github/workflows/ci.yml CONTRIBUTING.md | grep -nE '^[+-][[:space:]]*#'
   jj diff --git  --from "$BASE" --to "$TIP" .github/workflows/ci.yml | grep -c '^-[^-]' || true
   jj diff --git  --from "$BASE" --to "$TIP" .github/workflows/ci.yml | grep '^+ *run:'
   jj diff --git  --from "$BASE" --to "$TIP" pyproject.toml src tests
   ```
   `TIP` is the bookmark, so the commands name 1 revision also when the tip is a merge commit (`@-` would name 2). When the PR contains a merge of `main`, `BASE` is that `main`.
   → Expect, when the change is in the PR (after step 6, after the fix commit or the merge of step 9):
   - `jj log` prints `no conflict parents=1`, or `no conflict parents=2` when the tip is the merge commit of step 9.
   - The `--stat` lists exactly 4 files: `.github/workflows/ci.yml` (5 added lines), `CONTRIBUTING.md` (5 added, 2 removed), `_docs/design.md` and `_docs/plan.md`.
   - In the full diff, the changes of `ci.yml` and `CONTRIBUTING.md` are only the changes of steps 2 and 3. No other file changes, and no existing comment is removed or shortened.
   - The comment search prints exactly 4 lines: the 2 added `#` lines of the new step in `ci.yml`, then `-# Type check` and `+# Type check as on Linux (like CI), then as on macOS` in `CONTRIBUTING.md`. The last 2 lines are the approved change of a documentation line (design, `### Documentation`, item 2). The new line keeps the words `Type check` and adds the platforms, so it does not remove or shorten a comment.
   - The `grep -c` prints `0` (with no `|| true`, `grep -c` exits with code 1 when it finds 0 lines).
   - The `run` search prints `+        run: uv run pyright --pythonplatform Darwin`.
   - The last `jj diff` prints nothing.

   → Expect, after the revert commit of `## Safe stop and recovery` (the change is removed from the PR). Also run `jj diff --stat -r "$TIP"` and `jj diff --git -r "$TIP" .github/workflows/ci.yml CONTRIBUTING.md | grep -nE '^[+-][[:space:]]*#'`, which show the revert commit only:
   - `jj log` prints `no conflict parents=1`.
   - The base-to-tip `--stat` lists only `_docs/design.md` and `_docs/plan.md`. The comment search, the `grep -c` (`0`), the `run` search (no output) and the last `jj diff` (no output) find nothing, because the PR no longer changes these files.
   - `jj diff --stat -r "$TIP"` lists `.github/workflows/ci.yml` (5 removed lines) and `CONTRIBUTING.md` (2 added, 5 removed).
   - The revert-commit comment search prints exactly 4 lines: the 2 removed `#` lines of the new step, `-# Type check as on Linux (like CI), then as on macOS` and `+# Type check`. The removed lines are lines that this PR added, so no comment of the base is removed: the empty base-to-tip diff of these files shows this.

   Proves: before each push, the whole change of the PR (apart from the `_docs/` files) is exactly the approved change, or exactly nothing after a revert; the `ci.yml` change only adds lines; the `run` line is exact; `pyproject.toml`, `src` and `tests` did not change, so the probe line of step 5 is not committed; and each comment change is one that the design approved or a removal of this PR's own lines.
   If an expectation fails: do not push. Make the fix in the working copy (`@`). If `@` is not the tip (`jj log -r '@ & romain.marcadier/ci-pyright-darwin'` prints nothing), run `jj squash` to move the fix into the tip; after the merge of step 9, `@` is the tip, and the fix is already in it. Then run this step again. The bookmark follows the rewritten commit.

8. Push the commit, then confirm the PR head.
   ```bash
   jj git push --bookmark romain.marcadier/ci-pyright-darwin
   jj log --no-graph -r romain.marcadier/ci-pyright-darwin -T 'commit_id ++ "\n"'
   HEAD_SHA=$(gh pr view 101 --repo DataDog/airedale --json headRefOid -q .headRefOid); echo "$HEAD_SHA"
   gh pr view 101 --repo DataDog/airedale --json files -q '[.files[].path]'
   jj git fetch
   jj diff --stat --from 'fork_point(main@origin | romain.marcadier/ci-pyright-darwin@origin)' --to "$HEAD_SHA"
   ```
   → Expect: `jj git push` reports that it updated the signature of the new commit, and pushes it. The `jj log` commit ID and `HEAD_SHA` are the same (signing at push time gives the commit a new ID, so this ID is not the ID that step 7 checked). The PR file list and the `--stat` are the same as the base-to-tip `--stat` of step 7.
   Proves: the pushed PR head is the signed form of the commit that step 7 checked, with the same content.
   If the signature fails: do not push without a signature. Follow the user's commit signature rule (check `UserIsActive` in `pmset -g assertions`; if it is `1`, try again, up to 3 attempts in total; else stop and report).

9. Read the CI result of the PR head (the Reviewer runs this step; the Implementer can run it if the runs are complete).
   ```bash
   HEAD_SHA=$(gh pr view 101 --repo DataDog/airedale --json headRefOid -q .headRefOid)
   RUN_ID=$(gh run list --repo DataDog/airedale --workflow CI --commit "$HEAD_SHA" --event pull_request --limit 1 --json databaseId -q '.[0].databaseId')
   gh run view "$RUN_ID" --repo DataDog/airedale --json jobs \
     -q '.jobs[] | select(.name=="checks (format, lint)") | .steps[] | [.number, .name, .conclusion, .startedAt, .completedAt] | @tsv'
   JOB_ID=$(gh run view "$RUN_ID" --repo DataDog/airedale --json jobs -q '.jobs[] | select(.name=="checks (format, lint)") | .databaseId')
   gh run view --repo DataDog/airedale --job "$JOB_ID" --log | grep -E 'errors, [0-9]+ warnings'
   gh pr checks 101 --repo DataDog/airedale
   ```
   → Expect: the steps of `checks (format, lint)` include, in this order, `Type check`, `Type check Windows NT reader` and `Type check macOS (Darwin)`, each `success`. The log has the line `checks (format, lint)	Type check macOS (Darwin)	<time> 0 errors, 0 warnings, 0 informations`. `gh pr checks` shows `pass` for `checks (format, lint)`, `test (py3.11)` to `test (py3.14)`, `test-windows (py3.13)`, `test-macos (py3.13)` and `verify LICENSE-3rdparty.csv`. Write the duration of the new step (`completedAt` minus `startedAt`) in the hand-off.
   Proves: on the GitHub runner, the new step runs after the Windows step and passes with 0 diagnostics; the job name did not change; the other jobs of the 2 workflows pass.
   For each other result:
   - A check is still `pending` or `queued`: do not wait in a loop. Report the state; the Reviewer reads it again in its next run.
   - `Type check macOS (Darwin)` fails: do not change `src` or `tests` in this PR. Write each error `path:line` under `Follow-up:` as a defect of `main`, and leave the PR in draft. After the fix is on `main`, merge `main` into the PR branch with the `jj-pr-update` skill: `jj git fetch`, `jj new romain.marcadier/ci-pyright-darwin@origin main@origin -m "Merge origin/main into romain.marcadier/ci-pyright-darwin"`, then `jj bookmark move romain.marcadier/ci-pyright-darwin --to @`. `jj new` must print no conflict warning; if it prints one, stop and report. Run step 4 again on the merge, then step 7 with the expectation set for "the change is in the PR" (`parents=2`), then step 8. Romain's approval of this plan is the confirmation that the skill asks for before its push. Then run this step again.
   - The workflow file is invalid (GitHub shows a workflow file error and no `checks` job): run `jj new romain.marcadier/ci-pyright-darwin`, so that the fix does not go into the pushed commit (after a merge of step 9, `@` is that pushed commit). Correct the indent to match step 2, and run the step 2 checks. Then run `jj commit -m "ci: fix the indent of the macOS type check step"` and `jj bookmark set romain.marcadier/ci-pyright-darwin -r @-`, then step 7 with the expectation set for "the change is in the PR", then step 8.
   - A job other than `checks (format, lint)` fails: this change does not touch the code that the tests run. Run `gh run rerun <ID of the run that failed> --failed --repo DataDog/airedale` 1 time, then run this step again. If it fails again, write it under `Follow-up:` with its root cause and origin; the Delivery Lead decides the next action.

10. Hand off the results.
    → Expect: the Implementer hand-off gives the new `HEAD_SHA`, the PR file list, the outputs of steps 4, 5 and 7 (exit codes, the summary lines of pyright, the base-to-tip `--stat`, and the 4 lines of the comment search), and the Darwin step duration if step 9 ran.
    Proves: each `[local]` result of the design, and the pre-push check, is reported for the Reviewer.

## Acceptance checks

Each success criterion of the approved design has a step that checks it:
- `[CI]` new step after the Windows step, log ends with `0 errors, 0 warnings, 0 informations`, job passes: step 9.
- `[CI]` the other jobs of the CI workflow and the `LICENSE-3rdparty` workflow pass: step 9.
- `[local]` `uv run pyright --pythonplatform Darwin` exits with code 0 on the PR head: step 4.
- `[local]` the negative probe gives `0 errors` as Linux and `1 error` as Darwin, and the probe line is not committed: steps 5 and 7.
- `[review]` apart from `_docs/`, only `.github/workflows/ci.yml` and `CONTRIBUTING.md` change; the `ci.yml` diff only adds lines; the `run` line is exact; `pyproject.toml` is unchanged: steps 2 and 7, confirmed on the PR head in step 8.
- `[review]` the `checks` list names the Darwin command, and the local block has the `Linux` and `Darwin` commands: steps 3 and 7.
- Design constraint, the check names do not change: step 9 (the job is still `checks (format, lint)`).

## Safe stop and recovery

- At any point before the push of step 8: nothing has left the machine. To stop, move the bookmark back to the PR head on GitHub, then abandon each local commit after it (the edits, the commit of step 6, and the merge of step 1 if it exists), but not the commits of `main`:
  ```bash
  jj bookmark set romain.marcadier/ci-pyright-darwin -r romain.marcadier/ci-pyright-darwin@origin
  jj abandon 'romain.marcadier/ci-pyright-darwin@origin..@ ~ ::main@origin'
  jj log --no-graph -r 'romain.marcadier/ci-pyright-darwin | romain.marcadier/ci-pyright-darwin@origin' -T 'commit_id.short() ++ " " ++ bookmarks ++ "\n"'
  ```
  → Expect: jj warns that it moves the bookmark backwards, and the last command prints 1 line: the PR head commit, with `romain.marcadier/ci-pyright-darwin` and no `*` mark. Do not use `jj abandon` with no `--retain-bookmarks` on the commit that the bookmark names: jj then deletes the local bookmark, and a later push would delete the PR branch.
- After the push, before merge: `main` does not change, because only Romain merges. To remove the change, add a revert commit; do not rewrite or force-push the pushed commit:
  ```bash
  jj new romain.marcadier/ci-pyright-darwin
  jj restore --from 'fork_point(main@origin | romain.marcadier/ci-pyright-darwin)' .github/workflows/ci.yml CONTRIBUTING.md
  jj commit -m "revert: remove the macOS type check step"
  jj bookmark set romain.marcadier/ci-pyright-darwin -r @-
  ```
  The files come from the base of the PR, not from the newest `main`, so the revert does not bring other changes of `main` into the PR. Then run step 7 with the expectation set for "after the revert commit", then step 8.
- The probe line of step 5 must never be in a commit. The `jj diff --stat` check in step 5 and the `pyproject.toml src tests` diff in step 7 show this before each push.
- After merge (not in this plan): a revert PR of the merge commit removes the step and the documentation lines together. No data or state depends on them.
