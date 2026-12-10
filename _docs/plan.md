# Plan: macOS CI job that runs the full Airedale test suite

## Execution brief

- **Outcome.** Pull request [DataDog/airedale#97](https://github.com/DataDog/airedale/pull/97) adds the job `test-macos (py3.13)` to `.github/workflows/ci.yml`, aligns the CI text in `AGENTS.md`, `CONTRIBUTING.md` and `README.md`, and removes `_docs/design.md` and `_docs/plan.md`. The approved design is the source of each decision. This plan does not change a decision.
- **First action.** Step 1: read the state of the pull request and of `main`.
- **Order.** Prepare the branch, edit, remove the design and plan files, push one time, verify the hosted run, record the evidence. All edits go in one push, because each new head needs new hosted evidence. The expected test IDs come from a source snapshot of the merge SHA that CI tested, not from the local tree.
- **Time.** About 30 minutes of edits and local checks. Then one hosted CI run: on `750676b` the Linux jobs took about 2.5 minutes and the Windows job about 4.5 minutes (run 48574816874), and the macOS job has a 30-minute limit. The evidence checks take about 15 minutes after the run.
- **Main risk.** The full suite has never run on hosted macOS. "Handle a failed or incomplete attempt" gives the only allowed actions when the run fails or lacks evidence.
- **Map of the design success criteria to the steps.** "Criterion N" in this plan means the numbered item N under "Success criteria" in the approved design.
  - Criterion 1 (the attempt ran on `macos-15` and `Run tests` passed): steps 18, 23.
  - Criterion 2 (named `PASSED` lines for all Codex cases): steps 22, 24.
  - Criterion 3 (named `PASSED` lines for the 2 macOS-only tests): steps 22, 25.
  - Criterion 4 (same collected count as Linux): steps 20, 26.
  - Criterion 5 (each macOS skip has a valid reason): steps 27, 34.
  - Criterion 6 (the required `ci.yml` checks pass): step 28.
  - Criterion 7 (ruleset unchanged): step 29.
  - Criterion 8 (the job is a copy of `test-windows` with 4 changes): steps 5, 6.
  - Criterion 9 (no hidden red result): step 35.
  - Criterion 10 (docs agree with the workflow): step 11.
  - Criterion 11 (head SHA, merge SHA, run, attempt and failed attempts recorded): steps 21, 34.
  - Criterion 12 (merge-queue and `push` runs pass after the merge): steps 38 to 40.
- **Failures.** Only a failure of the macOS job gets one re-run, and the re-run is checked with the same steps as the first attempt, criteria 6 and 7 included (step 31). A missing macOS job, a red required check or a changed ruleset is held and reported without a re-run (step 30). A permitted fix is pushed with its own checks (step 33).

## Starting conditions

- Verified: the approved design file has sha256 `077069b7894b57fa2524b71eb08f02163f6e1a601fde497d2715701b3ed3824b` (download of the issue attachment, compared on 2026-12-10).
- Verified: [DataDog/airedale#97](https://github.com/DataDog/airedale/pull/97) is open and draft, base `main`, branch `romain.marcadier/ci-macos-full-suite`, head `cf080c4`, with only `_docs/design.md` and `_docs/plan.md` (`gh pr view 97 --repo DataDog/airedale`, read 2026-12-10). The implementer has a local merge of `main` that is not pushed.
- Verified: the pull request has one open review thread, from Copilot, on `_docs/design.md:34`. It asks for the workflow and doc changes (GraphQL `reviewThreads`, read 2026-12-10). One `main` ruleset sets `required_review_thread_resolution: true`, so this thread must be resolved before the merge.
- Verified: `main` is at `750676b` (`git log origin/main`, read 2026-12-10). It has [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96) (`a110a6b`) and [DataDog/airedale#92](https://github.com/DataDog/airedale/pull/92) (`750676b`). Results for this plan:
  - The Codex pin is `openai-codex` 0.174.0 (`uv.lock:675-676`).
  - `AGENTS.md:470` has the CI sentence that step 8 replaces, with the same text as before. The macOS Codex note is at `AGENTS.md:275-286`.
  - `CONTRIBUTING.md:165-175` did not change.
  - `README.md:114-126` is the Windows section that DataDog/airedale#92 wrote. It says that workspace capture uses the real Windows API, and `README.md:121-122` says "The `main` ruleset requires this check, and it runs in the merge queue". The README macOS Codex paragraph is at `README.md:401`. The README Contributing section is at `README.md:935-940`.
  - `ci.yml` has 111 lines. The job `test-windows` is at `.github/workflows/ci.yml:85-111` and did not change. DataDog/airedale#92 added a step `Type check Windows NT reader` to the job `checks` (`ci.yml:49-50`). The check names did not change.
- Verified: on `750676b`, the 2 macOS-only tests are `tests/test_workspace_capture.py:1837` and `:1870` (`skipif` marks at `:1836` and `:1869`), in class `TestGitExclusions`, with the same names. The Codex test IDs did not change. The Linux-only tests are at `tests/test_workspace_capture.py:459` and `:1897` (marks at `:458` and `:1896`). The 2 tests that need a case-insensitive file system are `tests/test_harness_pi.py:1724-1731` and `tests/test_workspace_capture.py:3625-3629`.
- Verified: in the `main` CI run 48574816874 for `750676b` (2026-12-10):
  - `test (py3.13)` collected 2959 tests, with `2869 passed, 90 skipped`. Its skip list has the 2 macOS-only tests (`:1836`, `:1869`), the 2 case-insensitive tests (`tests/test_harness_pi.py:1731`, `tests/test_workspace_capture.py:3629`), 6 `pi` skips, 4 Windows identity and executable skips, and 76 "Windows NT API required" skips (90 in total).
  - `test-windows (py3.13)` collected 2959 tests, with `2775 passed, 184 skipped`. Both case-insensitive tests ran there. Its skip list has the Linux-only tests at `tests/test_workspace_capture.py:458` and `:1896`.
- Verified: the `main` rulesets require these 8 checks: `devflow/mergegate`, `verify LICENSE-3rdparty.csv`, `checks (format, lint)`, `test (py3.11)`, `test (py3.12)`, `test (py3.13)`, `test (py3.14)`, `test-windows (py3.13)` (`gh api repos/DataDog/airedale/rules/branches/main`, read 2026-12-10).
- Verified: a source snapshot of a commit can be downloaded and collected. The tarball of `750676b` (`gh api repos/DataDog/airedale/tarball/750676b09c89095d52aebc9e9b7d7e94854a0be4`) gave a tree in which `uv run --locked --prerelease=allow pytest --collect-only -q` collected 2959 tests, and 22 for the 20 Codex IDs and the 2 macOS-only IDs (local run, 2026-12-10). The same worked with `32254d8`, the merge SHA of a pull request run of DataDog/airedale#96.
- Verified: in this sandbox, `UV_PYTHON=3.13` fails, because uv cannot write to `~/.local/share/uv/python` ("Operation not permitted", 2026-12-10). The collection in step 22 then uses the local default Python.
- Verified: for DataDog/airedale#96, the `merge_group` run and the `push` run that have `head_sha` equal to its merge commit `a110a6b` are runs 48568357184 and 48568995091. An earlier `merge_group` run of the same queue branch, 48560667661, tested `70514c6` (`gh api "repos/DataDog/airedale/actions/runs?event=merge_group&head_sha=<sha>"`, 2026-12-10).
- Verified: the jobs API gives the attempt number of each job: `gh api "repos/DataDog/airedale/actions/runs/48563604887/jobs?filter=all"` lists `run_attempt: 1` for each job (2026-12-10).
- Assumed: the implementer's machine has `jj`, `gh`, `uv`, `ruby` and `actionlint` (seen on this machine: `actionlint` 1.7.12 at `~/go/bin/actionlint`, `ruby` at `/opt/homebrew/bin/ruby`). Check: `jj --version; gh --version; uv --version; ruby --version; actionlint -version`. If `actionlint` is missing, skip its check in step 4. The structural check in step 5 and the hosted run still validate the workflow.
- Unknown: whether the first hosted attempt meets the acceptance rule. Check: steps 17 to 29.

## Steps

### Prepare the branch

1. Read the starting state → `gh pr view 97 --repo DataDog/airedale --json state,isDraft,headRefName,headRefOid,files --jq '{state,isDraft,headRefName,headRefOid,files:[.files[].path]}'` and `gh api repos/DataDog/airedale/commits/main --jq .sha` → expect `OPEN`, `isDraft: true`, branch `romain.marcadier/ci-macos-full-suite`, files `_docs/design.md` and `_docs/plan.md` only, and a `main` SHA. Write down the head SHA and the `main` SHA. If `main` is not `750676b09c89095d52aebc9e9b7d7e94854a0be4`, run `gh api repos/DataDog/airedale/compare/750676b...main --jq '[.files[].filename]'`: if the list has `.github/workflows/ci.yml`, `AGENTS.md`, `CONTRIBUTING.md` or `README.md`, stop and report before you edit, because the exact texts of steps 4 to 10 can be different.
   Proves: the work starts from the reviewed draft.
2. Merge `main` into the pull request branch → load the `jj-pr-update` skill and merge `main@origin` into `romain.marcadier/ci-macos-full-suite` as a merge commit (no rebase). A local merge that is not pushed can be used if its parents are the pull request head and the current `main@origin` → expect `jj diff --from main@origin --to @ --name-only` to list only `_docs/design.md` and `_docs/plan.md`.
   Proves: the branch contains the current `main`, so the local line numbers and the Codex pin (0.174.0) are the same as in the CI merge commit.
3. Start an empty working change → `jj new` on top of the merge, then `jj describe -m "wip: add macOS CI job running the full test suite"` → expect `jj status` to show no file changes and the `wip:` description.
   Proves: the edits start on an empty change with a description.

### Edit the workflow

4. Add the job `test-macos` → in `.github/workflows/ci.yml`, after line 111 (`run: uv run pytest -rs`, the last line of `test-windows` and of the file), add one empty line and a copy of lines 85-111 with exactly these 4 changes:
   - `  test-windows:` becomes `  test-macos:`.
   - `name: test-windows (py3.13)` becomes `name: test-macos (py3.13)`.
   - `runs-on: windows-latest` becomes `runs-on: macos-15`.
   - In the step `Run tests`, `run: uv run pytest -rs` becomes `run: uv run pytest -v -rs`. Put this comment line between `- name: Run tests` and `run:`: `# -v writes one line for each test, so the log shows which tests ran on macOS.`

   Then run `actionlint .github/workflows/ci.yml` → expect no output and exit code 0 (checked on 2026-12-10 with the `ci.yml` of `750676b`, before and after this edit).
   Proves: the workflow syntax is valid.
5. Compare the new job with `test-windows` → run:

   ```sh
   ruby -ryaml -e '
   j = YAML.load_file(ARGV[0])["jobs"]; w = j["test-windows"]; m = j["test-macos"]
   abort "no test-macos job" unless m
   puts "differing job keys: #{(w.keys | m.keys).reject { |k| w[k] == m[k] }.sort.inspect}"
   abort "step count differs" unless w["steps"].size == m["steps"].size
   w["steps"].zip(m["steps"]).each_with_index { |(a, b), i| puts "step #{i} #{a["name"]}: #{a.inspect} -> #{b.inspect}" unless a == b }
   ' .github/workflows/ci.yml
   ```

   → expect exactly these 2 lines (checked on 2026-12-10 against a copy of the `ci.yml` of `750676b` with this edit):

   ```text
   differing job keys: ["name", "runs-on", "steps"]
   step 4 Run tests: {"name" => "Run tests", "run" => "uv run pytest -rs"} -> {"name" => "Run tests", "run" => "uv run pytest -v -rs"}
   ```

   Proves: criterion 8 (same SHAs, Node 24, `uv sync --locked --prerelease=allow`, `timeout-minutes: 30`, no `if:`, no `continue-on-error`; only the name, the runner and `-v` differ).
6. Check that the rest of the workflow did not change → `jj diff --git -- .github/workflows/ci.yml` → expect only added lines (`+`), all after line 111, and no removed line (`-`). The `on:`, `permissions:` and `concurrency:` blocks are not in the diff.
   Proves: criterion 8 and the design invariants on triggers, permissions, concurrency and the 6 required check names.
7. Commit the workflow change → `jj commit -m "ci: add macOS job running the full test suite"`, with a body that says why: the suite has no macOS coverage, and `-v` gives named results. Use the `commit-message` skill. Do not write internal tracker keys or links → expect `jj log -r @-` to show the commit with only `.github/workflows/ci.yml` changed.
   Proves: the workflow change is a separate commit.

### Edit the documentation

8. Edit `AGENTS.md:470` → in that line, replace this exact sentence:

   ```text
   The required CI jobs run on Linux only; a separate job `test-windows (py3.13)` (not a required check, not run in the merge queue; a failed run is a regression) runs the whole suite on `windows-latest`.
   ```

   with this text, on the same line:

   ```text
   CI runs the whole suite on Linux (`test (py3.11)` to `test (py3.14)`), on `windows-latest` (`test-windows (py3.13)`) and on `macos-15` (`test-macos (py3.13)`). On macOS this includes `tests/test_codex_binary.py`, which checks the sandbox and the loopback network switch of the pinned Codex binary, but not external DNS. Every job runs on pull requests, in the merge queue and on pushes to `main`. A failed run of any job is a regression, and the PR is not ready to merge (`CONTRIBUTING.md`, "Continuous integration").
   ```

   → expect `grep -c 'test-macos (py3.13)' AGENTS.md` to print `1`, and `jj diff --stat -- AGENTS.md` to show 1 line changed.
   Proves: part of criterion 10 (`AGENTS.md` describes the jobs and triggers, and says nothing about the ruleset).
9. Edit `CONTRIBUTING.md:165-175` → replace these exact lines:

   ```text
   All automated checks must pass before a PR is eligible for merging. PRs with
   failing checks will not be reviewed as a priority.

   The [CI workflow](./.github/workflows/ci.yml) runs two jobs:

   1. **checks (format, lint):**
      - `uv run ruff format --check .` — formatting.
      - `uv run ruff check --no-fix .` — lint.
      - `uv run pyright` — type check of `src` and `tests` against the pinned
        dependency types.
   2. **test (py3.11 – py3.14):** `uv run pytest` on every supported Python version.
   ```

   with:

   ```text
   All automated checks must pass before a PR is eligible for merging. PRs with
   failing checks will not be reviewed as a priority. This rule covers every check
   of the CI workflow, also a check that GitHub does not enforce: GitHub can allow
   the merge of a PR with such a red check, but do not merge it.

   The [CI workflow](./.github/workflows/ci.yml) runs four jobs:

   1. **checks (format, lint):**
      - `uv run ruff format --check .` — formatting.
      - `uv run ruff check --no-fix .` — lint.
      - `uv run pyright` — type check of `src` and `tests` against the pinned
        dependency types.
   2. **test (py3.11 – py3.14):** `uv run pytest` on every supported Python version.
   3. **test-windows (py3.13):** the whole suite on `windows-latest`.
   4. **test-macos (py3.13):** the whole suite on `macos-15`, with one result line
      for each test. It includes `tests/test_codex_binary.py`, which checks the
      sandbox and the loopback network switch of the pinned Codex binary.

   Every job runs on pull requests, in the merge queue and on pushes to `main`. A
   failed run of any job is a regression.
   ```

   → expect `grep -n 'runs four jobs\|also a check that GitHub does not enforce\|test-macos (py3.13)' CONTRIBUTING.md` to print 3 lines.
   Proves: part of criterion 10 (the contributor rule covers every CI check, and the list has the 4 jobs).
10. Edit `README.md` in 2 places → first, in the Windows section, replace these exact lines (`README.md:120-122`):

    ```text
    A separate CI job, `test-windows (py3.13)`, runs the test suite on
    `windows-latest`. The `main` ruleset requires this check, and it runs in the
    merge queue. The tests that need POSIX (shell scripts, file modes, process groups) are skipped on
    ```

    with:

    ```text
    A separate CI job, `test-windows (py3.13)`, runs the test suite on
    `windows-latest`. Like every CI job, it runs on pull requests, in the merge
    queue and on pushes to `main`, and a failed run is a regression. The tests that
    need POSIX (shell scripts, file modes, process groups) are skipped on
    ```

    Keep the rest of the Windows section (`README.md:114-126`) as DataDog/airedale#92 wrote it, with the real Windows workspace capture text. Second, in the Contributing section, after the line `architectural contract.` (`README.md:940`), add one empty line and these lines:

    ```text
    CI runs the whole test suite on Linux (`test (py3.11)` to `test (py3.14)`), on
    Windows (`test-windows (py3.13)`) and on macOS (`test-macos (py3.13)`). See
    "Continuous integration" in [`CONTRIBUTING.md`](./CONTRIBUTING.md).
    ```

    → expect `jj diff --git -- README.md | grep '^@@'` to print 2 hunks, one at lines 121-122 and one after line 940, and `grep -c 'test-macos (py3.13)' README.md` to print `1` (checked on 2026-12-10 with copies of the files of `750676b`).
    Proves: part of criterion 10 (the README names the macOS job, makes no claim about the ruleset, and keeps the Windows text of DataDog/airedale#92).
11. Check all doc edits together → run:
    - `grep -nE 'not a required check|required CI (checks|jobs) run on Linux only|runs two jobs|not run in the merge queue|does not run in the merge|ruleset requires' AGENTS.md CONTRIBUTING.md README.md`
    - `jj diff --git -- AGENTS.md README.md | grep '^@@'`

    → expect the first command to print nothing (on `750676b`, before the edits, it prints `AGENTS.md:470`, `CONTRIBUTING.md:168` and `README.md:121`). Expect the second command to print 1 hunk at `AGENTS.md:470` and the 2 README hunks of step 10, and no hunk in `AGENTS.md:275-286` or at `README.md:401` (checked on 2026-12-10 with copies of the files of `750676b`).
    Proves: criterion 10 (the docs agree with `ci.yml` and the ruleset, and the macOS Codex notes are not touched).
12. Commit the doc change → `jj commit -m "docs: align the CI documentation with the workflow"`, with a body that says why: `AGENTS.md` says that `test-windows (py3.13)` is not required and skips the merge queue, which is false; the README states the ruleset, which can change without a commit; and the contributor rule did not cover checks that GitHub does not enforce → expect `jj log -r @-` to show the commit with only `AGENTS.md`, `CONTRIBUTING.md` and `README.md` changed.
    Proves: the doc change is a separate commit.

### Remove the design and plan files

13. Remove the design and plan files from the pull request → `rm _docs/design.md _docs/plan.md` (only the files that step 1 found), then `jj commit -m "chore: remove the design and plan documents"` → expect `jj diff --from main@origin --to @- --name-only` to list exactly `.github/workflows/ci.yml`, `AGENTS.md`, `CONTRIBUTING.md` and `README.md`.
    Proves: the final revision has only the product change. The design and plan stay as issue attachments.

### Commit and push

14. Point the bookmark at the last commit → `jj bookmark set romain.marcadier/ci-macos-full-suite -r @-` → expect `jj log -r 'romain.marcadier/ci-macos-full-suite'` to show the removal commit.
    Proves: the push sends the 4 new commits (merge, workflow, docs, removal).
15. Push → `jj git push --bookmark romain.marcadier/ci-macos-full-suite` → expect the push to succeed and `gh pr view 97 --repo DataDog/airedale --json headRefOid,files --jq '{headRefOid,files:[.files[].path]}'` to show a new head and exactly the 4 files of step 13. Write down the new head SHA. If the signature fails, follow the signing rule in the user instructions (check `pmset -g assertions` for `UserIsActive`, try 3 times in total, else stop and report).
    Proves: the final revision is on GitHub with signed commits.
16. Answer the Copilot review thread → load the `gh` skill. Reply to [the Copilot thread](https://github.com/DataDog/airedale/pull/97#discussion_r4874079167) with the SHAs of the workflow and doc commits, then resolve the thread with the GraphQL `resolveReviewThread` mutation → expect the thread to show `isResolved: true` in `gh api graphql` (`pullRequest(number: 97) { reviewThreads(first: 20) { nodes { id isResolved } } }`).
    Proves: the review-thread ruleset does not block the merge. A new Copilot review after the push is review feedback: handle it as the implementer instructions say.

### Verify the hosted run

Do steps 17 to 29 for each attempt that you check. Put all evidence files in `../evidence/` (run `mkdir -p ../evidence` from the repository root one time; the directory is outside the repository). The names in angle brackets are values that you write down:
- `<HEAD>`: the head SHA from step 15.
- `<RUN>`: the ID of the CI workflow run for `<HEAD>`.
- `<N>`: the attempt number that you check.
- `<JOB>`: the job ID of `test-macos (py3.13)` in attempt `<N>`.
- `<LINUX_JOB>`: the job ID of the successful `test (py3.13)` job of the same run.
- `<MERGE>`: the 40-character merge SHA that the run tested.

Steps 17 to 22 collect data and do not judge it. Steps 23 to 29 judge it.

17. Find the run and wait for the attempt → `gh api "repos/DataDog/airedale/actions/runs?event=pull_request&head_sha=<HEAD>" --jq '.workflow_runs[] | select(.name=="CI") | {id, run_attempt, status}'`, then one foreground call `gh run watch <RUN> --repo DataDog/airedale --exit-status` → expect one run ID, and the watch to return when the attempt is complete, with exit code 0 (green) or not 0 (red). A red result is not a stop: continue with step 18, and use the data in "Handle a failed or incomplete attempt". A cancelled run (a new push) does not count: use the run of the new head.
    Proves: the attempt to check is complete.
18. Record the macOS job of the attempt → `gh api repos/DataDog/airedale/actions/runs/<RUN>/attempts/<N>/jobs --jq '.jobs[] | select(.name=="test-macos (py3.13)") | {id, run_attempt, conclusion, labels, html_url, steps: [.steps[] | {name, conclusion}]}' | tee ../evidence/macos-job-<N>.json` → expect one JSON object with `run_attempt` equal to `<N>`. Write down `id` as `<JOB>`. If there is no object, write down "no macOS job" for this attempt, skip step 19, and do steps 20 to 22.
    Proves: the job ID, its attempt and its step results exist before any check, so a setup failure can be sorted and re-run.
19. Save the macOS log (only when step 18 found a job) → `gh api --allow-escape-sequences repos/DataDog/airedale/actions/jobs/<JOB>/logs | sed -E 's/\x1b\[[0-9;]*m//g' > ../evidence/macos-<N>.txt` (`gh run view --log` can fail in the sandbox with a cache directory error, so use the API) → expect a file with the log of each step that ran. If the API returns an error, save the error text in the same file.
    Proves: the log of this attempt is kept, also when the attempt failed.
20. Find and save the Linux comparison log → `gh api "repos/DataDog/airedale/actions/runs/<RUN>/jobs?filter=all" --jq '[.jobs[] | select(.name=="test (py3.13)" and .conclusion=="success")] | max_by(.run_attempt) | {id, run_attempt}'`, then save its log as in step 19 into `../evidence/linux.txt` → expect one job ID, written down as `<LINUX_JOB>`. Its `run_attempt` can be lower than `<N>`, because a re-run of only the macOS job does not run the Linux jobs again ([GitHub re-run docs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)). If no `test (py3.13)` job of the run passed, write down "no passing Linux job": step 30 handles it.
    Proves: the comparison data comes from the same workflow run, also after a re-run of only the macOS job.
21. Record the revision → `gh api repos/DataDog/airedale/actions/runs/<RUN> --jq .head_sha`, `grep -oE 'HEAD is now at [0-9a-f]+ Merge [0-9a-f]+ into [0-9a-f]+' ../evidence/macos-<N>.txt` and `grep -oE '\+[0-9a-f]{40}:refs/remotes/pull/97/merge' ../evidence/macos-<N>.txt` → expect the head SHA to be `<HEAD>`, and one merge line whose message names `<HEAD>`. Write down the 40-character SHA as `<MERGE>`, the run URL `https://github.com/DataDog/airedale/actions/runs/<RUN>` and the attempt number `<N>`. If the macOS checkout did not run, use the same 2 `grep` commands on `../evidence/linux.txt`: all jobs of a run test the same SHA. If neither log has the lines, write down "merge SHA not known" and skip step 22.
    Proves: the data of criterion 11 for this attempt.
22. Get the expected test IDs from the tested tree → one time for each new `<MERGE>`, download a source snapshot and collect in it:

    ```sh
    mkdir -p ../evidence/tree-<MERGE>
    gh api repos/DataDog/airedale/tarball/<MERGE> > ../evidence/tree-<MERGE>.tar.gz
    tar -xzf ../evidence/tree-<MERGE>.tar.gz -C ../evidence/tree-<MERGE> --strip-components=1
    cd ../evidence/tree-<MERGE>
    uv run --locked --prerelease=allow pytest --collect-only -q -p no:cacheprovider \
      tests/test_codex_binary.py \
      'tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_decomposed_tracked_name_excluded' \
      'tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_unicode_macos' \
      > ../collect-<MERGE>.txt
    grep '^tests/test_codex_binary.py::' ../collect-<MERGE>.txt > ../codex-ids-<MERGE>.txt
    cd -
    ```

    → expect `22 tests collected` in `collect-<MERGE>.txt`, and 20 lines in `codex-ids-<MERGE>.txt`, among them `tests/test_codex_binary.py::test_agent_turn_network_access[True]` and `tests/test_codex_binary.py::test_agent_turn_network_access[False]` (checked on 2026-12-10 with the snapshots of `750676b` and of `32254d8`: 22 collected). A re-run of the same run has the same `<MERGE>` (step 21 shows it), so the list stays valid. A new head has a new `<MERGE>` and needs a new list. Collect with the local default Python if Python 3.13 cannot be installed in the sandbox: the parameters of these tests are fixed values (`tests/test_codex_binary.py:223-226`, `:355`), so the IDs do not depend on the Python version.
    Proves: the expected IDs for criteria 2 and 3 come from the exact tree that CI tested.
23. Check the runner and the test step → read `../evidence/macos-job-<N>.json` → expect `conclusion: "success"`, `labels: ["macos-15"]`, and the step `Run tests` with `conclusion: "success"`.
    Proves: criterion 1.
24. Check the Codex cases by name → run:
    - `while read -r id; do grep -qF "$id PASSED" ../evidence/macos-<N>.txt || echo "missing: $id"; done < ../evidence/codex-ids-<MERGE>.txt`
    - `grep -E 'tests/test_codex_binary.py::[^ ]+ (SKIPPED|FAILED|ERROR|XFAIL|XPASS)|SKIPPED \[[0-9]+\] tests/test_codex_binary.py' ../evidence/macos-<N>.txt`
    - `grep -cF 'tests/test_codex_binary.py::test_agent_turn_network_access[True] PASSED' ../evidence/macos-<N>.txt` and the same for `[False]`

    → expect no output from the first 2 commands, and `1` from each network command.
    Proves: criterion 2 (every Codex case of the tested tree passed by name on macOS, both network cases included, no Codex skip).
25. Check the macOS-only tests by name → `grep -cF 'tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_decomposed_tracked_name_excluded PASSED' ../evidence/macos-<N>.txt` and the same for `tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_unicode_macos PASSED` → expect `1` from each command. Step 22 shows that both IDs exist in the tested tree.
    Proves: criterion 3.
26. Compare the collected counts → `grep -hoE 'collected [0-9]+ items' ../evidence/macos-<N>.txt ../evidence/linux.txt` → expect 2 equal lines (2959 on `750676b`).
    Proves: criterion 4.
27. Check every macOS skip → list them with `grep -oE 'SKIPPED \[[0-9]+\] [^ ]+: .*' ../evidence/macos-<N>.txt | sed -E 's/^SKIPPED \[[0-9]+\] //' | sort -u > ../evidence/macos-skips.txt`. For each line (`<file>:<line>: <reason>`), find the skip condition of that test in `../evidence/tree-<MERGE>`: a `skipif` mark on the test, its class or its module (`pytestmark`), or a `pytest.skip` call at that line. Then check the condition against the macOS runner:
    - **Valid on macOS.** Conditions that are true on every macOS runner: Windows only (`os.name != "nt"`, for example "Windows environment identity", "Windows executable semantics", "Windows NT API required"), and Linux only (`sys.platform != "linux"`, "Linux filename semantics required"). Conditions that depend on the runner state: "needs node and a pi executable" (valid because no job step installs `pi`: see `ci.yml`), "Claude Code managed settings can override the fake endpoint" (valid: the skip shows that the runner image has a managed settings file in a path of `tests/test_claude_binary.py:24-28`; the pull request comment names it), "the file system is case-sensitive" and "case-insensitive filesystem required" (valid only together: both tests skip on a case-sensitive disk, and neither skips on a case-insensitive disk).
    - **Never valid on macOS.** POSIX skips (`os.name == "nt"`, also the reasons that start with "POSIX only:"), `sys.platform == "win32"` skips, `sys.platform != "darwin"` skips, "needs Node 24+ to run the TypeScript extension" (the job sets up Node 24), "root can read mode 000 files" (the runner user is not root, inferred: the hosted macOS user is `runner`), "pi has no RPC bash command" (only with a `pi` executable), and the Windows private-report skips ("no private report is written on Windows", "private reports are not written on Windows").
    - **Not in these lists.** Read the condition. It is valid only if it is a true property of macOS or of the runner, as the design invariants say.

    Then run `grep -oE 'SKIPPED \[[0-9]+\] [^ ]+: .*' ../evidence/linux.txt | sed -E 's/^SKIPPED \[[0-9]+\] //' | sort -u > ../evidence/linux-skips.txt` and `comm -13 ../evidence/linux-skips.txt ../evidence/macos-skips.txt` → expect each macOS skip line to have a valid condition, also the lines that Linux has too. A line with a condition that is not valid is missing evidence (see the next section). The `comm` output is the list of skips that only macOS has: keep it for step 34. On `750676b` it is expected to have `tests/test_workspace_capture.py:458` and `:1896` (Linux filename semantics), and nothing else unless the runner state adds a line. The Linux list is expected to have `tests/test_workspace_capture.py:1836` and `:1869` that macOS does not have, and also `tests/test_harness_pi.py:1731` and `tests/test_workspace_capture.py:3629` if the macOS disk is case-insensitive.
    Proves: criterion 5 (each macOS skip has a valid reason). The Linux list only selects the lines to report.
28. Check the other jobs of the run → `gh api "repos/DataDog/airedale/actions/runs/<RUN>/jobs?filter=latest" --jq '.jobs[] | "\(.name) \(.conclusion)"'` → expect 7 lines that end with `success`: `checks (format, lint)`, `test (py3.11)` to `test (py3.14)`, `test-windows (py3.13)` and `test-macos (py3.13)`. `filter=latest` gives the latest attempt of each job, also after a re-run of only the macOS job.
    Proves: criterion 6.
29. Check the ruleset → `gh api repos/DataDog/airedale/rules/branches/main --jq '[.[] | select(.type=="required_status_checks") | .parameters.required_status_checks[].context] | sort'` → expect exactly the 8 contexts of "Starting conditions", and no `test-macos (py3.13)`.
    Proves: criterion 7.

An attempt qualifies only when the watch of step 17 is green and steps 23 to 29 all pass for it. This rule is the same for the first attempt and for the re-run. If it qualifies, continue with step 34.

### Handle a failed or incomplete attempt

Use this section when the watch of step 17 is red, or when an expectation of steps 18 to 29 fails. Use the data that steps 18 to 22 saved for that attempt. Only a failure of the macOS job gets a re-run.

30. Sort the failed attempt → write down `https://github.com/DataDog/airedale/actions/runs/<RUN>/attempts/<N>`, then put the failure in one of these 3 groups:
    - **No macOS job.** Step 18 found no `test-macos (py3.13)` job. Record the attempt data with `gh api repos/DataDog/airedale/actions/runs/<RUN>/attempts/<N> --jq '{run_attempt, status, conclusion, html_url}'` and `gh api repos/DataDog/airedale/actions/runs/<RUN>/attempts/<N>/jobs --jq '.jobs[] | "\(.name) \(.conclusion)"'`. Hold, and report the missing job with these data. Do not re-run: a re-run of failed jobs does not create a job that was never created ([GitHub re-run docs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs#re-running-failed-jobs-in-a-workflow)).
    - **Another check failed.** Step 20 found no passing `test (py3.13)` job, step 28 shows a red required check, or step 29 shows a changed ruleset. Hold, and report the check with its job URL and error lines, or the new ruleset list. Do not re-run the macOS job for this reason. If the macOS job failed too, also sort that failure into the next group.
    - **macOS job failure.** The macOS job exists, and it is red or an expectation of steps 23 to 27 fails for it. Write down its type: setup, collection, launch, assertion, timeout, or missing evidence (the definitions are in the design section "Failure on a hosted run"). Use the step results in `../evidence/macos-job-<N>.json` for a setup failure, and the lines in `../evidence/macos-<N>.txt` for the other types. Copy the lines that show the type. Do not decide the cause from a test name.

    → expect one line with the attempt URL and its group, plus the type and the log lines for a macOS job failure. Hold for the first 2 groups. Continue with step 31 only for a macOS job failure.
    Proves: no failed attempt is lost, the type comes from the logs, and only a macOS job failure leads to a macOS re-run.
31. Re-run the macOS job one time on the same revision → `gh run rerun <RUN> --job <JOB> --repo DataDog/airedale`, then the watch of step 17, then `gh api repos/DataDog/airedale/actions/runs/<RUN> --jq .run_attempt` → expect `<N>+1`. Then do steps 18 to 29 for attempt `<N>+1`. In step 18, expect the macOS job to have `run_attempt` equal to `<N>+1`. If the run or the job still reports `<N>`, the re-run did not start: hold and report it, and do not accept a result. Step 20 takes the successful Linux job of any attempt of the run.
    Proves: the result comes from the new attempt, and it meets the same rule as the first attempt, criteria 6 and 7 included.
32. Act on the result of the re-run → do one of these:
    - **It qualifies.** Steps 23 to 29 passed for attempt `<N>+1`. Continue with step 34. Report the failed attempt to the Delivery Lead under `Follow-up:` as a defect, with root cause `not known` unless the logs show it.
    - **Another check failed in the re-run.** Hold and report it as in step 30.
    - **It is green, but evidence is missing.** Hold the review. Report the missing IDs and their `SKIPPED` lines, if any. Then apply the cause rules below.
    - **The logs show a cause in a test or in the job setup.** Fix that cause in a new commit, one commit for each cause, with the cause and the failed attempt URL in the message. Do not add a skip, `xfail`, `continue-on-error`, retry or sandbox change. Then do step 33.
    - **The logs show a cause in `src/`.** Stop. Report the cause, the log lines and the proposed fix to the Delivery Lead for Romain's approval. Make the `src/` fix commit only after that approval, with the cause, the failed attempt URL and the approval in the message. Then do step 33.
    - **The cause is not known.** Stop. Report the type, the failed test IDs, the log lines, `cause: not known`, and one diagnostic step that can show the cause. Do not say that standard runners cannot run Seatbelt, and do not propose a paid runner.

    → expect exactly one of these 6 outcomes in the hand-off comment, with its evidence.
    Proves: the failure rule of the design is applied as written.
33. Push a permitted fix → for a fix commit from step 32, or for a fix of a review comment: `jj bookmark set romain.marcadier/ci-macos-full-suite -r <FIX>` (`<FIX>` is the last fix commit), then `jj git push --bookmark romain.marcadier/ci-macos-full-suite` (the signing rule of step 15 applies), then `jj log -r <FIX> --no-graph -T 'commit_id ++ "\n"'` and `gh pr view 97 --repo DataDog/airedale --json headRefOid,files,commits --jq '{headRefOid, files: [.files[].path], last: .commits[-1].messageHeadline}'` → expect `headRefOid` to equal the commit ID of `<FIX>`, `last` to be the subject of `<FIX>`, and `files` to be the 4 files of step 13 plus only the files that the fix commits change. Each fix commit names its cause in its message. Write down `headRefOid` as the new `<HEAD>`, then start again at step 17, with a new snapshot in step 22.
    Proves: the new head is the reviewed fix with no other change, and the hosted evidence is made again for it.

### Record the evidence and finish the review checks

34. Post the evidence on the pull request → write `../evidence/pr-comment.md` with a heading `macOS CI evidence` and these items: `<HEAD>`, `<MERGE>`, the run URL and attempt `<N>` of the accepted attempt, the job URL (`html_url` from step 18), each failed attempt URL with its type, the skip lines that only macOS has (step 27) with their conditions, and whether the 2 case-insensitive tests ran or skipped. Check it with `grep -niE 'ROMAIN-[0-9]+|multica' ../evidence/pr-comment.md`, then post it with `gh pr comment 97 --repo DataDog/airedale --body-file ../evidence/pr-comment.md` → expect the grep to print nothing, and the comment to be on the pull request. The evidence goes in a comment, not in the description, because attempt URLs and SHAs are review evidence, not a description of the change.
    Proves: criterion 5 (the macOS-only skips are named) and criterion 11 (head SHA, merge SHA, run, attempt and failed attempts are recorded in the pull request text).
35. Check that no red result is hidden → `jj diff --from main@origin --to romain.marcadier/ci-macos-full-suite --git | grep -nE '^\+.*(skipif|pytest\.skip|xfail|continue-on-error|flaky|reruns)'` and `jj diff --from main@origin --to romain.marcadier/ci-macos-full-suite --name-only | grep -E '^(src|tests)/'` → expect no output from either command. If steps 32 and 33 added a fix, the second command lists only the fixed files, and each commit names its cause and failed attempt (and, for `src/`, Romain's approval).
    Proves: criterion 9.
36. Hand off → post one comment on the issue with: the head SHA, the merge SHA, the run URL and attempt, the result of each step from 23 to 29 and 34 to 35, and each failed attempt with its type → expect the Delivery Lead to get all evidence in one comment.
    Proves: the Reviewer can check criteria 1 to 11 from links, on the current head.

### After the review

37. Leave draft → when the Delivery Lead asks, after the Reviewer reports `Readiness: READY` for the current head, run `gh pr ready 97 --repo DataDog/airedale` → expect `gh pr view 97 --repo DataDog/airedale --json isDraft,files --jq '{isDraft,files:[.files[].path]}'` to show `isDraft: false` and no `_docs/` file.
    Proves: the pull request leaves draft without the design and plan files.

### After the merge

38. Record the merge commit → after Romain merges, run `gh pr view 97 --repo DataDog/airedale --json state,mergeCommit --jq '{state, merged: .mergeCommit.oid}'` → expect `MERGED` and a 40-character SHA. Write it down as `<MERGED>`.
    Proves: the runs of steps 39 and 40 are matched to this merge by SHA.
39. Find the merge-queue run of that SHA → `gh api "repos/DataDog/airedale/actions/runs?event=merge_group&head_sha=<MERGED>" --jq '.workflow_runs[] | select(.name=="CI") | {id, head_branch, conclusion}'`, then `gh api "repos/DataDog/airedale/actions/runs/<id>/jobs?filter=latest" --jq '.jobs[] | select(.name=="test-macos (py3.13)") | .conclusion'` → expect one CI run with a `head_branch` that starts with `gh-readonly-queue/main/pr-97-`, and `success`. A queue branch can have more than one run: for DataDog/airedale#96, run [48560667661](https://github.com/DataDog/airedale/actions/runs/48560667661) tested `70514c6`, and run [48568357184](https://github.com/DataDog/airedale/actions/runs/48568357184) tested the merge commit `a110a6b` (observed on 2026-12-10). Use only the run with `head_sha` equal to `<MERGED>`. If there is no such run, report the merge-queue part of criterion 12 as "not verified", and do not count another run.
    Proves: the merge-queue part of criterion 12.
40. Find the `push` run of that SHA → `gh api "repos/DataDog/airedale/actions/runs?event=push&branch=main&head_sha=<MERGED>" --jq '.workflow_runs[] | select(.name=="CI") | {id, conclusion}'`, then the same `jobs?filter=latest` command for its ID → expect one CI run and `success` (for DataDog/airedale#96: run [48568995091](https://github.com/DataDog/airedale/actions/runs/48568995091) for `a110a6b`). If there is no such run, report the `push` part of criterion 12 as "not verified".
    Proves: the `push` part of criterion 12.

## Safe stop and recovery

- **Stop when an expectation fails outside "Handle a failed or incomplete attempt".** Do not push more. Report the step, the command, the output and the state of the branch to the Delivery Lead.
- **Local changes that are not pushed.** Undo with `jj undo`, or remove a change with `jj abandon <change>`. Nothing on GitHub changes.
- **Pushed commits.** Do not rewrite them. Fix with a new commit, push it with step 33, and verify the new head again from step 17. The design requires new evidence for each new head.
- **A new head after the review** (a review fix or a merge of `main`). Push it with step 33 (for a merge of `main`, the files list stays the 4 files of step 13 plus any permitted fix files). Then do steps 17 to 29 and 34 again for the new head, with a new snapshot in step 22, and post the new evidence.
- **An exact old text of steps 8 to 10 is not in the file.** `main` changed it after this plan. Stop before you edit, and report the step and the current text. Do not write a new text.
- **Signing fails.** Follow the signing rule in the user instructions. Do not disable signing.
- **The macOS job waits in the queue.** Wait in the one `gh run watch` call of step 17. Do not merge while the job is pending: the contributor rule applies to it.
