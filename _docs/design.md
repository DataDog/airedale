# Design: macOS CI job that runs the full Airedale test suite

## Problem statement

**Current behavior.** The CI workflow of `DataDog/airedale` runs the test suite on Linux and Windows only. It has three jobs: `checks` and `test` on `ubuntu-latest`, and `test-windows` on `windows-latest` (observed: `.github/workflows/ci.yml:21-108` on `main` at `cbb8b6b`). No CI job runs on macOS.

**Evidence and impact.**
- **Codex sandbox.** No automated check runs the pinned Codex binary under the macOS sandbox (Seatbelt, started with `/usr/bin/sandbox-exec`). The docs say that the macOS network behavior of Codex was checked by hand, and must be checked again on each Codex upgrade (observed: `AGENTS.md:275-284`, `README.md:405`). On the Codex bump [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96#pullrequestreview-6275653149), Copilot asked for a maintainer-run macOS check "because CI has no macOS coverage". So each Codex bump waits for a maintainer with a Mac.
- **macOS-only tests.** `tests/test_workspace_capture.py:1624` and `:1657` run only on macOS (`skipif(sys.platform != "darwin")`). The Linux and Windows jobs skip them (observed: skip lists of `test (py3.13)` and `test-windows (py3.13)` in run [48554480422](https://github.com/DataDog/airedale/actions/runs/48554480422)). So no CI job runs them today.
- **Tests that need a case-insensitive file system.** `tests/test_harness_pi.py:1724-1731` and `tests/test_workspace_capture.py:3370-3378` skip on Linux (observed: same run). The pi test runs on Windows, and the capture test skips there because its class needs POSIX operations (observed: same run). Their run on macOS is not yet verified.
- **macOS product code.** Workspace capture is documented to run on macOS (observed: `README.md:620`), and it has a macOS-only branch (observed: `src/airedale/workspace_capture.py:880`). No CI job runs this code on macOS.
- **No full-suite macOS record.** The pull request texts of [DataDog/airedale#87](https://github.com/DataDog/airedale/pull/87) and [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96#issuecomment-7587873637) report local Mac runs of the Codex binary tests only. No record of a full-suite run on macOS was found (checked: bodies and comments of DataDog/airedale#87, #88, #93, #94 and #96).

**Documentation drift.** Three docs make claims that the repository state does not support:
- `AGENTS.md:455` and `README.md:123-125` say that `test-windows (py3.13)` is not a required check and does not run in the merge queue. `README.md:119` says that the required checks run on Linux only.
  - Observed false: `gh api repos/DataDog/airedale/rules/branches/main` (read 2026-12-10) lists `test-windows (py3.13)` as a required check.
  - Observed false: merge-queue run [48560667661](https://github.com/DataDog/airedale/actions/runs/48560667661) ran `test-windows (py3.13)`. The `merge_group` trigger applies to all jobs, and no job has an `if:` (observed: `ci.yml:7-11`).
- `CONTRIBUTING.md:168` says that the CI workflow "runs two jobs". It has three (observed: `ci.yml`).
- `CONTRIBUTING.md:165-166` says that all automated checks must pass before a merge. It does not say if this applies to a check that the branch ruleset does not enforce.

**Goals.**
1. Add a macOS job to `ci.yml` that runs the full test suite, in the same way as `test-windows`.
2. Show on the pull request that the full suite passes on a GitHub-hosted macOS runner. This includes all cases of `tests/test_codex_binary.py` and the macOS-only tests.
3. Make the CI text in `AGENTS.md`, `CONTRIBUTING.md` and `README.md` agree with `ci.yml` and with the branch ruleset.

**Exclusions.**
- No change to branch rulesets. The new job is not a required check yet, because it has no pass history. Rulesets are a repository setting outside the code.
- No external DNS probe. The two network cases of `tests/test_codex_binary.py` probe only `127.0.0.1`.
- No format, lint or type check on macOS. See "Alternatives considered".
- No change to [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96). Its head `c415998` has a doc commit that edits `AGENTS.md` from line 275 and the README macOS paragraph (observed: `gh pr diff 96 --repo DataDog/airedale`, read 2026-12-10). This design does not edit those lines, so the two pull requests do not conflict.

## Proposed solution

Add one job, `test-macos`, to `.github/workflows/ci.yml`. It is a copy of `test-windows` with a different runner label and name. Change no other job and no workflow-level setting. Then align the CI text in the three docs.

### Flow of one CI run

```mermaid
flowchart LR
    T["Event: pull_request, merge_group, or push to main<br/>(reuse: ci.yml:7-11)"] --> W["Workflow CI<br/>permissions contents: read<br/>concurrency ci-ref, cancel in progress<br/>(reuse)"]
    W --> LIN["checks, test py3.11-3.14<br/>(reuse, ubuntu-latest)"]
    W --> WIN["test-windows py3.13<br/>(reuse, windows-latest)"]
    W --> MAC["test-macos py3.13<br/>(add, macos-15)"]
    MAC --> SETUP["checkout, setup-uv, setup-node 24<br/>same pinned SHAs as test-windows"]
    SETUP --> SYNC["uv sync --locked --prerelease=allow"]
    SYNC --> PYTEST["uv run pytest -v -rs<br/>(full suite)"]
    PYTEST --> CODEX["tests/test_codex_binary.py<br/>Codex binary and Seatbelt,<br/>loopback probe on 127.0.0.1"]
    PYTEST --> MACONLY["macOS-only and case-insensitive tests<br/>workspace capture, pi path checks"]
    PYTEST --> REST["all other tests<br/>(same as Linux)"]
```

### Job definition

Each decision has its reason next to it.

- **Job ID `test-macos`, job name `test-macos (py3.13)`.** This follows `test-windows (py3.13)`. The name says that the job runs the full suite on macOS.
- **Runner label: `macos-15`.**
  - A fixed label keeps the OS the same from run to run. `macos-latest` moved to macOS 26 in 2026 ([GitHub runner-images README](https://github.com/actions/runner-images#available-images), read 2026-12-10), so it can change the result with no change in the repository.
  - There is public evidence that `sandbox-exec` works on standard `macos-15` runners: the [`anthropics/sandbox-runtime` job log](https://github.com/anthropics/sandbox-runtime/actions/runs/42125500313/job/127588503579) shows passing tests that run `sandbox-exec`. `DataDog/datadog-agent` already uses this label ([job on `macos-15`](https://github.com/DataDog/datadog-agent/actions/runs/48514251151/job/149040061674)).
  - It is an Arm64 runner, the same CPU type as the local Mac check on [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96#issuecomment-7587873637). That check ran on macOS 27.2.1 (observed: same comment), so the runner tests an older macOS than the maintainer Mac. Hosted evidence for `sandbox-exec` exists for `macos-15` only, so this label is the lower-risk first step.
  - Standard runners cost nothing in a public repository, and `DataDog/airedale` is public (observed: `gh repo view DataDog/airedale --json visibility`).
- **Python: `3.13`, set with `UV_PYTHON: "3.13"`.** This is the same version and the same method as `test-windows` (observed: `ci.yml:86-87`). The Linux matrix already covers the other versions, and the macOS risk is in the OS, not in the Python version.
- **Steps: the same 5 steps as `test-windows`, with one flag added to the test command** (observed: `ci.yml:88-108`).
  - Check out: `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` with `persist-credentials: false`.
  - Set up uv: `astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951` with `enable-cache: true`.
  - Set up Node: `actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` with `node-version: "24"`. The pi extension tests run TypeScript with Node 24 and skip without it (observed: `ci.yml:69-70`, `tests/test_harness_pi_spans.py:1261`).
  - Install: `uv sync --locked --prerelease=allow`. `--locked` makes the job test the exact wheels in `uv.lock`. Each package with native code in `uv.lock` has a macOS Arm64 wheel for Python 3.13, except `pywin32`, which is for Windows only (observed: a read of the `uv.lock` wheel lists).
  - Run tests: `uv run pytest -v -rs`. This is the command of `test` and `test-windows` (observed: `ci.yml:80`, `:108`) with `-v` added. `-v` writes one line with the test ID and its result for each case, for example `tests/test_codex_binary.py::test_agent_turn_network_access[True] PASSED`. The acceptance rule needs these named results (see the next section). `-v` stays after this pull request, because each later Codex bump then also gets named macOS results.
  - The SHAs are the same as in the other jobs, because the repository requires full SHA pins. Dependabot updates each use of an action in the file (observed: commit `92be617` changed all three `setup-uv` lines).
- **Timeout: `timeout-minutes: 30`.** This is the same as `test-windows` (observed: `ci.yml:85`). The full suite takes about 2 minutes on Linux and Windows (observed: `2790 passed, 14 skipped in 116.69s` on Linux and `2450 passed, 354 skipped in 107.66s` on Windows, run [48554480422](https://github.com/DataDog/airedale/actions/runs/48554480422)). So 30 minutes gives a large margin, and stops a hung test long before the 360-minute GitHub default.
- **Triggers: the job runs on all workflow events, also `merge_group`. It has no job-level `if:`.**
  - This is the same as every other job (observed: `ci.yml:7-11`, merge-queue run [48560667661](https://github.com/DataDog/airedale/actions/runs/48560667661)).
  - A required check must report on `merge_group`. Otherwise the queue waits `check_response_timeout_minutes: 60` and then fails the entry (observed: ruleset `merge_queue` parameters). So if the job becomes required later, no workflow edit is necessary.
- **No `continue-on-error`.** A failed test makes the job red, as for `test-windows` (precedent: `docs/design/credentials-helper-utf8-decode.md:178`).

### How the log shows the required results

The acceptance evidence comes from the log of one attempt of the full suite. `-rs` alone is not sufficient: it lists only skipped tests, and a test that does not run has no line (observed: the summary of run [48554480422](https://github.com/DataDog/airedale/actions/runs/48554480422) has only `SKIPPED` lines). With `-v`, the same attempt writes a named result line for each case. The evidence is these lines:
- **Codex binary cases.** One `PASSED` line for each ID that `uv run pytest --collect-only -q tests/test_codex_binary.py` lists on the tested merge commit, and no `SKIPPED` or `FAILED` line for the file. On `cbb8b6b` the list has 20 IDs (observed: local collect-only run). The list is the same on each OS, because the parameters are static and the Windows skip applies after collection (observed: the Windows job lists 20 skips for this file). The list includes the two network cases:
  - `tests/test_codex_binary.py::test_agent_turn_network_access[True]`
  - `tests/test_codex_binary.py::test_agent_turn_network_access[False]`
- **macOS-only tests.** One `PASSED` line for each of these IDs (observed: local collect-only run):
  - `tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_decomposed_tracked_name_excluded`
  - `tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_unicode_macos`
- **Revision.** For a `pull_request` event, the checkout step tests a merge commit of the pull request head into the base branch, not the head alone. The checkout log shows it, for example `HEAD is now at 32254d8 Merge c415998... into cbb8b6b...` (observed: job `test (py3.13)` in run [48563604887](https://github.com/DataDog/airedale/actions/runs/48563604887); [GitHub `pull_request` event docs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request)). So the evidence records two SHAs: the pull request head and the tested merge commit.

### Contributor policy and the GitHub gate

These are two different rules:
- **The GitHub gate.** The branch ruleset decides which checks block the merge button and the merge queue. `test-macos (py3.13)` is not in the ruleset, so GitHub allows a merge when it is red.
- **The contributor rule.** `CONTRIBUTING.md:165-166` says that all automated checks must pass before a PR is eligible for merging.

Decision: the contributor rule applies to `test-macos (py3.13)`. A pull request with a red macOS run is not ready to merge, even when GitHub allows the merge. Reasons: the job runs the same suite as the required jobs; macOS is a documented platform for capture (`README.md:620`); and the docs already call a failed run of the non-Linux job a regression (`AGENTS.md:455`). A non-required check is not safe to ignore. It is only not enforced by GitHub, because its pass history is not known yet.

If the job fails in the merge queue or on `main` after a merge, the merge is not stopped. That failure is a regression on `main`, and it is fixed as one.

### Documentation alignment

Rule for the three docs: describe what `ci.yml` does (jobs, runners, scope, triggers) and the contributor rule. Do not say which checks the ruleset requires. The ruleset can change without a commit, the current text already drifted from it, and GitHub shows "Required" on each check of a pull request.

- **`AGENTS.md:455`, change.** Replace the last sentence ("The required CI jobs run on Linux only; ... runs the whole suite on `windows-latest`.") with text that says:
  - The whole suite runs on Linux (`test (py3.11)` to `test (py3.14)`), on `windows-latest` (`test-windows (py3.13)`) and on `macos-15` (`test-macos (py3.13)`).
  - On macOS this includes `tests/test_codex_binary.py`, which checks the sandbox and the loopback network switch of the pinned Codex binary, but not external DNS.
  - Every job runs on pull requests, in the merge queue and on pushes to `main`. A failed run of any job is a regression, and the pull request is not ready to merge.
- **`CONTRIBUTING.md:165-175`, change.**
  - After "All automated checks must pass before a PR is eligible for merging", add: this covers every check of the CI workflow, also a check that GitHub does not enforce; GitHub can allow the merge of a pull request with such a red check, but do not merge it.
  - Replace "runs two jobs" with the list of the four jobs. Add `test-windows (py3.13)` (whole suite on `windows-latest`) and `test-macos (py3.13)` (whole suite on `macos-15`). Use the same words as `AGENTS.md`.
- **`README.md:119` and `README.md:123-125`, change.** Remove "The required CI checks run on Linux only" and "It is not a required check and does not run in the merge queue". Keep the rest of the Windows section. The reason for the fake Windows API stays true: the Linux jobs cannot call the Windows API.
- **`AGENTS.md:275-284` and `README.md:405`, no change.** [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96) edits these lines, so an edit here would cause a merge conflict.

### Components

- Reuse with no change: workflow triggers, permissions and concurrency (`ci.yml:7-18`). Jobs `checks`, `test` and `test-windows`. `uv.lock`. `.github/dependabot.yml`. Branch rulesets.
- Add: job `test-macos` in `ci.yml`.
- Change: `AGENTS.md:455`, `CONTRIBUTING.md:165-175`, `README.md:119` and `README.md:123-125`.
- Change only if the failure rule allows it: files under `tests/` or `src/`. See "Failure on a hosted run".

## Edge cases and invariants

### Invariants

These must stay true after the change:
- The names of the 6 required checks that `ci.yml` reports do not change: `checks (format, lint)`, `test (py3.11)` to `test (py3.14)`, and `test-windows (py3.13)`. A rename makes the ruleset wait for a check that never reports.
- The workflow `on:`, `permissions:` and `concurrency:` blocks do not change.
- Each `uses:` line in the new job has a full 40-character SHA that is the same as in `test-windows`.
- Nobody adds a skip, an `xfail`, `continue-on-error`, a retry loop or a sandbox change to make a red run green. A change to `tests/` or `src/` is allowed only to fix a cause that the logs show.
- A skip on macOS is valid only when its condition is a true property of macOS or of the runner: Windows only, Linux only, no `pi` executable, Claude Code managed settings present (`tests/test_claude_binary.py:31-38`), or a case-sensitive file system.

### Edge cases

- **Tests that need a case-insensitive file system.** `tests/test_harness_pi.py:1724-1731` and `tests/test_workspace_capture.py:3370-3378` skip on Linux. They run on macOS only if the runner disk is case-insensitive. This is the default of the macOS file system (inferred: APFS default), but their run on macOS is not yet verified. They are not in the acceptance rule, because their run depends on a property of the runner disk that the repository does not control. If they skip, the skip is valid, and the pull request text reports it.
- **pi isolation tests.** They need a `pi` executable, and CI installs none. They skip on Linux too (observed: 6 skips of `tests/test_pi_isolation.py` in run [48554480422](https://github.com/DataDog/airedale/actions/runs/48554480422)). This is valid on macOS.
- **Linux-only tests.** `tests/test_workspace_capture.py:292` and `:1684` skip on macOS. This is valid.
- **The case count changes on `main` before the run.** The Codex ID list comes from `--collect-only` on the tested merge commit, so it follows each change of the file. The total collected count is compared with the Linux `test (py3.13)` job of the same workflow run. It is 2804 on `cbb8b6b`.
- **[DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96) merges first.** The job then tests `openai-codex` 0.174.0 in place of 0.172.0 (observed pin: `uv.lock:675-676`). The criteria do not change.
- **A new push cancels a running macOS job.** This is the workflow-level concurrency rule (`ci.yml:16-18`). A cancelled attempt is not complete and does not count.
- **No macOS runner is free for some time.** The job waits in the queue. It is not in the ruleset, so GitHub does not stop merges. The contributor rule still applies, so the pull request waits for the result.
- **GitHub retires `macos-15`.** The job fails to start and shows red. GitHub announces such a change in advance in the runner-images repository. No retirement date is published (read 2026-12-10).

### Failure on a hosted run

An attempt is one run of the job: the first run or a re-run. A complete attempt reaches the end of the `Run tests` step.

**An attempt qualifies only when the job is green and its log has all the evidence of criteria 1 to 5 in "Success criteria".** This rule is the same for the first attempt and for the re-run. A green job without that evidence does not qualify, on either attempt. Each attempt that does not qualify stays as evidence: its URL and its failure type go into the pull request text. GitHub keeps the logs of earlier attempts.

The failure type comes from the logs, not from the name of the failed test:
- **Setup failure.** A step before `Run tests` fails: runner start, checkout, uv, Node or `uv sync`. The evidence is the failed step and its error lines.
- **Collection failure.** pytest reports errors while it collects the tests, for example `ERROR collecting`, before any test runs.
- **Launch failure.** A test fails because a child process did not start or did not complete its start: the Codex binary, `node`, `git`, `sandbox-exec` or an MCP stub. The evidence is the traceback or the captured output of the child process, for example a `FileNotFoundError`, a `PermissionError` or a sandbox error text.
- **Assertion failure.** The test ran, and an `assert` or a `pytest.raises` did not hold. The assertion shows what was wrong, not why. For example, `tests/test_codex_binary.py:367-369` checks that a tool result exists and that the probe server got the request or did not. A missing request does not show which part blocked it.
- **Timeout.** The job hits 30 minutes. With `-v`, the last log line has the ID of the test that was running.
- **Missing evidence.** The job is green, but a required `PASSED` line is not in the log. For example, a required test skipped or was not collected, or the command has no `-v`. The evidence is the list of missing IDs and the `SKIPPED` lines for them, if any.

```mermaid
flowchart TD
    FIRST["Attempt on the final pull request revision"] --> PASSED{"Green, and all<br/>acceptance evidence in the log?"}
    PASSED -->|yes| ACCEPT["Record head SHA, merge SHA,<br/>run URL and attempt number.<br/>Continue to review."]
    PASSED -->|no| TYPE["Record the attempt URL.<br/>Find the failure type from the logs."]
    TYPE --> RERUN["Re-run the job one time<br/>on the same revision"]
    RERUN --> PASSNOW{"Re-run green, and all<br/>acceptance evidence in the log?"}
    PASSNOW -->|yes| FLAKE["Accept the re-run.<br/>Report the failed attempt<br/>as a follow-up defect."]
    PASSNOW -->|"green, evidence missing"| HOLDEV["Hold the review.<br/>Report the missing IDs."]
    PASSNOW -->|red| CAUSE{"Do the logs show the cause?"}
    HOLDEV --> CAUSE
    CAUSE -->|"yes, in a test or in the job setup"| FIX["Fix that cause in this pull request,<br/>one commit for each cause"]
    CAUSE -->|"yes, in src"| ASK["Hold. Report the cause and the fix.<br/>Fix in this pull request<br/>after Romain approves the fix."]
    CAUSE -->|"no"| HOLD["Hold. Report the type, the failed tests,<br/>the log lines and cause: not known."]
    FIX --> FIRST
    ASK --> FIRST
```

- **One re-run.** One re-run on the same revision separates a failure that does not repeat from one that does. It costs a few minutes.
- **A re-run qualifies.** The re-run is green and its log has all the evidence. It meets the acceptance rule. The failed attempt stays as evidence, and a follow-up defect records it, with root cause "not known" unless the logs show it. Reason: the job is new, so a failure that does not repeat is data about the runner or a test, not a reason to hold the pull request.
- **A re-run is green but lacks evidence.** It does not qualify, and the review holds. Report the missing IDs and the `SKIPPED` lines for them, if any. Then apply the cause rules below. Reason: a green job does not prove that the named tests ran.
- **The cause is in a test or in the job setup.** Fix it in this pull request, in its own commit, with the cause in the commit message. Reason: the owner asked for the full suite on macOS in this pull request. A test that assumes Linux behavior where macOS is correct is a test defect. The fix must not hide the behavior that the test checks.
- **The cause is in `src/`.** Hold, and report the cause, the log lines and the proposed fix. Recommendation: fix it in this pull request after Romain approves the fix. Reason: a `src/` change alters product behavior, which this design does not describe.
- **The cause is not known.** Hold the pull request and report the type, the failed test IDs, the log lines and "cause: not known". Also propose one diagnostic step that can show the cause. Do not conclude that standard runners cannot run Seatbelt, and do not propose a paid runner. Reason: the public evidence shows Seatbelt working on standard `macos-15`, and the logs have not shown a different cause.
- After a fix, the final revision changes. The acceptance rule then applies to the new revision.

## Alternatives considered

- **Run only `tests/test_codex_binary.py` on macOS.** Rejected by the owner: the macOS job must run the whole suite, as the Linux and Windows jobs do. The macOS-only tests and the macOS capture code also need a CI run.
- **`macos-latest`.** Rejected. The label moves to a new macOS version on the GitHub schedule. It moved to macOS 26 in 2026, so a run can change result with no change in the repository.
- **`macos-26`.** Rejected for the first job. It is closer to the macOS 27.2.1 of the local check, but no public evidence was found for `sandbox-exec` on this hosted image. `macos-15` has such evidence.
- **An Intel label.** Rejected. Arm64 matches the local Mac check and current Mac hardware.
- **A larger runner such as `macos-15-xlarge`.** Rejected. It costs money for each minute ([GitHub billing docs](https://docs.github.com/en/actions/concepts/billing-and-usage), read 2026-12-10), and no evidence shows that the standard runner is not sufficient.
- **A Python matrix or Python 3.14.** Rejected. The Linux matrix covers the Python versions. More macOS versions add minutes and give no macOS-specific signal. Python 3.13 matches `test-windows`.
- **Keep `uv run pytest -rs` with no `-v`.** Rejected. `-rs` lists only skips. A test that is not collected or does not run has no line, so the log cannot show which tests passed.
- **A JUnit XML report uploaded as an artifact.** Rejected. It needs a new step with `actions/upload-artifact`, and each review needs a download. `-v` puts the same named results in the job log.
- **`-rA` in place of `-v`.** Rejected. It also prints the captured output of passing tests (inferred from the pytest `-r` docs), which makes the log much longer than `-v` does.
- **Run `checks` (format, lint, type check) on macOS too.** Rejected. `test-windows` does not run them, and `ruff` gives the same result on each OS. Pyright checks for the host OS when `pythonPlatform` is not set (observed: `pyproject.toml:83-85` does not set it), so it treats the `darwin` branch at `src/airedale/workspace_capture.py:880` as unreachable (inferred from pyright behavior). The macOS test run now executes that branch, which is the stronger check.
- **Skip the job in the merge queue with `if: github.event_name != 'merge_group'`.** Rejected. It would be different from every other job. It would also need a second edit before the job can become required.
- **A separate workflow file.** Rejected. It copies the triggers, permissions and concurrency, and the other test jobs are in `ci.yml`.
- **Add macOS to a matrix of `test-windows`.** Rejected. It changes the required check name `test-windows (py3.13)`, so the ruleset would wait for a check that never reports.
- **Run the job only when some paths change.** Rejected. Each change can break the suite on macOS, as on Linux. A per-job path filter also needs a new third-party action.
- **Fail the job on any skip.** Rejected. Some skips are valid on macOS (Windows-only and Linux-only tests, no `pi` executable). The reviewer compares the skip list with the Linux list.
- **Make the job a required check now.** Rejected. The job has no pass history, and rulesets are outside this change.
- **Use `continue-on-error: true`.** Rejected. The job would always be green and give no signal.
- **Say in `CONTRIBUTING.md` that a non-required check can be red at merge.** Rejected. The job runs the same suite as the required jobs, so a red run is a regression. Not enforced does not mean safe to ignore.
- **Keep the required-check claims in the docs and only correct them.** Rejected. The ruleset can change without a commit, so such text drifts again. It already drifted once.

## Assumptions and risks

- **Assumption: `sandbox-exec` works for the pinned Codex binary on a standard `macos-15` runner.** Inferred from the public job log of another project. Not verified for Airedale. Check: the first complete attempt. If false: the failure rule applies.
- **Assumption: the full suite can pass on macOS without a `src/` change.** Not verified: no record of a full macOS run exists. Check: the first complete attempt. If false: the failure rule applies, and a `src/` fix waits for Romain's approval.
- **Approval condition.** This design holds as written when one complete attempt on the final revision meets the acceptance rule. If a `src/` fix becomes necessary, Romain approves that fix before it goes into this pull request.
- **Risk: macOS path differences make tests fail.** For example, the temporary directory on macOS is under `/var`, which is a link to `/private/var` (inferred: macOS default). A test that compares a path with its resolved form can fail. Mitigation: the failure rule; the fix goes in the test only if macOS behavior is correct.
- **Risk: a flaky test makes the job red on unrelated pull requests.** Mitigation: the one-re-run rule and a follow-up defect for each failed attempt. The contributor rule makes the author look at each red run.
- **Risk: the docs drift again.** Mitigation: the docs describe only `ci.yml` and the contributor rule, which change in the same repository.
- **Risk: the org macOS runner queue delays the job.** Inferred: the org shares a limit on the number of macOS jobs that run at the same time, and the merge queue can build 5 entries at the same time (observed: ruleset `max_entries_to_build: 5`). Mitigation: none in this change. The data from the first runs shows the queue time.

## Success criteria

Each criterion starts with its check type in brackets:
- `[CI]` means the hosted GitHub Actions run shows it.
- `[API]` means a read-only `gh` command shows it.
- `[Review]` means a reviewer reads the diff, the job log or the pull request text.

Acceptance rule for the final pull request revision: criteria 1 to 5 hold in the log of one attempt of `test-macos (py3.13)` for that revision. The rule is the same for the first attempt and for a re-run. A green job that lacks any of this evidence does not qualify.

1. `[CI]` The attempt ran on `macos-15`, and its `Run tests` step passed.
2. `[CI]` The log has a `PASSED` line for each ID that `uv run pytest --collect-only -q tests/test_codex_binary.py` lists on the tested merge commit (20 on `cbb8b6b`), and no `SKIPPED` or `FAILED` line for that file. The lines for `tests/test_codex_binary.py::test_agent_turn_network_access[True]` and `tests/test_codex_binary.py::test_agent_turn_network_access[False]` are among them. Proves: all Codex binary cases ran and passed on macOS, both network cases included.
3. `[CI]` The same log has a `PASSED` line for `tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_decomposed_tracked_name_excluded` and for `tests/test_workspace_capture.py::TestGitExclusions::test_git_mode_unicode_macos`. Proves: the macOS-only tests ran and passed.
4. `[CI]` The collected count is the same as in the Linux `test (py3.13)` job of the same workflow run. Proves: macOS collects the same number of cases as Linux.
5. `[Review]` Each entry in the `-rs` list has a condition that is a true property of macOS or of the runner (see "Invariants"). Each entry that is not in the Linux `test (py3.13)` skip list of the same run is named in the pull request text. Proves: no test is skipped on macOS without a valid reason.
6. `[CI]` In the same workflow run, the 6 required checks that `ci.yml` reports pass. Proves: the change does not break the existing jobs.
7. `[API]` `gh api repos/DataDog/airedale/rules/branches/main` lists the same required status checks as on 2026-12-10 (`devflow/mergegate`, `verify LICENSE-3rdparty.csv`, and the 6 checks of `ci.yml`), and `test-macos (py3.13)` is not among them. Proves: the job is not a required check, and the existing check names still match.
8. `[Review]` The diff of `ci.yml` adds only the `test-macos` job. It is the same as `test-windows` except the job ID, the name, `runs-on: macos-15` and the `-v` flag. So it has the same full SHAs, Node 24, `uv sync --locked --prerelease=allow`, `uv run pytest -v -rs`, `timeout-minutes: 30`, no `if:` and no `continue-on-error`. Proves: the constraints and the invariants hold.
9. `[Review]` The diff adds no skip, `xfail` or retry. Each change under `tests/` or `src/`, if any, is in its own commit, names a cause that a linked failed attempt shows, and, for `src/`, has Romain's approval. Proves: no red result was hidden.
10. `[Review]` `AGENTS.md:455`, `CONTRIBUTING.md:165-175`, `README.md:119` and `README.md:123-125` describe the jobs and triggers of `ci.yml`. They say that the contributor rule covers every CI check, and they make no claim about which checks the ruleset requires. The diff does not touch `AGENTS.md:275-284` or `README.md:405`. Proves: the docs agree with the workflow and the ruleset, and the change does not conflict with [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96).
11. `[Review]` The pull request text gives, for the accepted attempt: the pull request head SHA, the tested merge SHA from the checkout log, the run URL and the attempt number. It also links each failed attempt with its failure type. Proves: the evidence is for the final revision, and no failed attempt is lost.
12. `[CI]` After the merge, the merge-queue run and the `push` run on `main` both show `test-macos (py3.13)` as passed. Proves: the job runs on all three events.

### Review requirements

- The Reviewer does the standard review of the pull request and checks criteria 1 to 11 on the current head SHA. For criteria 1 to 5, the Reviewer opens the job log of the accepted attempt. The pull request text is not enough. If the accepted attempt is a re-run, the Reviewer checks criteria 1 to 5 in the log of that re-run. If a green re-run lacks any of this evidence, the review holds.
- If the head SHA changes after the review, criteria 1 to 6 and 11 are checked again on the new head.
- The commits and the pull request text contain no internal tracker keys, tracker links or plan identifiers.
- Romain approves this design before the plan is written, approves each `src/` fix that the failure rule sends to him, and merges the pull request.
