# Plan: make Codex wait for each scenario MCP server before the first model request

## Execution brief

- **Goal.** Implement the approved design (`_docs/design.md`, `SHA-256` `8b1843d87f728308b983e7f75f87f90133ab79e32c80a26530cb37a8c5886ac8`) on the draft PR [DataDog/airedale#90](https://github.com/DataDog/airedale/pull/90), branch `romain.marcadier/codex-required-mcp-startup`. The change adds `mcp_servers.<name>.required=true` to the Codex overrides of each scenario MCP server.
- **First action.** Step 1: save the load-loop script and run it on the unchanged branch. It takes about 6 minutes, and it shows whether this machine reproduces the race (the `tool_search` mismatch).
- **Riskiest step.** Step 1. The load check of the design counts only when at least 3 of 24 loop runs on the unchanged code show the `tool_search` mismatch. Other failures do not count. If this machine cannot reach 3, the plan stops (see Safe stop and recovery).
- **Shape of the work.** Three `jj` commits: the fix with its tests, the README text, and the removal of the planning documents. Each commit passes its own tests. No new file. No dependency change.
- **CI.** The Implementer does not wait for CI. Step 8 pushes and reports the head and the current check state. The Reviewer checks the Linux CI result for that head in the PR readiness audit, because `devflow/mergegate` waits for a human and a wait for all checks would block the turn.
- **Where each design success criterion is proved.** The design tags its checks: `[unit]` runs with the fake Codex client and no binary, `[real-binary]` runs the pinned Codex binary offline, `[load]` repeats real-binary tests under CPU load, `[suite]` runs the CI commands, and `[docs]` is a read of the changed text.

| Design success criterion | Step |
|--------------------------|------|
| `[unit]` the override text for stdio, http and a quoted name | 3 |
| `[unit]` the runner sends the key with a server, and no key without one | 3 |
| `[real-binary]` slow server is in the first request | 2 (fails without the fix), 3 (passes) |
| `[real-binary]` broken server fails before a model request | 2 (fails without the fix), 3 (passes) |
| `[real-binary]` the 6 cases of `test_declared_tools_match_report` pass, assertion unchanged | 3 |
| `[load]` at least 3 of 24 runs with the `tool_search` mismatch without the fix; both cases pass in all 24 runs with it | 1, 4 |
| `[suite]` no new failure compared with `main` | 1 (baseline), 6 (local); Linux CI: the Reviewer PR readiness audit for the head of step 8 |
| `[docs]` README and `codex.py` docstring | 3 (docstring), 5 (README) |

## Starting conditions

- Verified: `main` is at `ae71a3e`, and its CI run is green (`git log -1 origin/main`, `gh run list --repo DataDog/airedale --branch main --limit 3`, 2026-12-09).
- Verified: [DataDog/airedale#90](https://github.com/DataDog/airedale/pull/90) is a draft against `main`, head `63c264c`, and holds only `_docs/design.md` with the `SHA-256` above (`gh pr view 90 --json isDraft,headRefOid,files`, `git show FETCH_HEAD:_docs/design.md | shasum -a 256`, 2026-12-09). Before step 2, the branch adds only `_docs/design.md` and `_docs/plan.md` to `main`, so its code is the code of `main`.
- Verified: the Codex pin is `openai-codex==0.172.0` (`pyproject.toml:26`).
- Verified: `McpServerSpec.to_codex_config_overrides` is at `src/airedale/mcp.py:135-152`, with the http branch at lines 139-144 and the stdio branch at lines 145-151. Its only caller is `src/airedale/harness/codex.py:531`.
- Verified: `test_run_uses_plan` expects 7 overrides for a runner with no MCP server (`tests/test_harness_codex.py:596-601`). `_run_fake` calls `_run_agent` directly, so the unit tests start no MCP server (`tests/test_harness_codex.py:144-153`).
- Verified: the pytest IDs of the two MCP cases are `test_declared_tools_match_report[allowed4-True]` and `test_declared_tools_match_report[None-True]` (`uv run pytest tests/test_codex_binary.py --collect-only -q`, 2026-12-09).
- Verified: on 18 CPUs with 36 busy processes, 7 of 24 load-loop runs on the unchanged code showed the `tool_search` mismatch, and the other 17 passed both cases. With `required=true`, all 24 runs passed both cases (design probes, macOS, 2026-12-09). The classifier of the step 1 script gives `race=7 pass=17 other=0` and `race=0 pass=24 other=0` on those logs. Each loop took about 6 minutes.
- Verified: in a race run, the log of the loop has `FAILED tests/test_codex_binary.py::test_declared_tools_match_report[allowed4-True]`, the summary `1 failed, 1 passed`, and the assertion diff `Extra items in the right set:` with only `'tool_search'` (`tests/test_codex_binary.py:223-230`; design probe logs, 2026-12-09).
- Verified: on [DataDog/airedale#90](https://github.com/DataDog/airedale/pull/90), `devflow/mergegate` is `IN_PROGRESS` and waits for human approval, while the other checks of the head are green (`gh pr view 90 --json headRefOid,statusCheckRollup`, 2026-12-09).
- Verified: in an experiment, the row and the `--fail-fast` error of a Codex MCP startup failure show only `InternalRpcError at client.py:384`, with no server name. `experiment_task` replaces each ordinary error with its type and place (`src/airedale/experiment.py:545-556`, `safe_error` in `src/airedale/safe_log.py:94-121`; probe with a broken server, 2026-12-09). The design says that the experiment records the Codex error, but it does not say that the row shows only this summary. Step 5 writes the README text to match the summary. The error that `CodexRunner.run` raises still has the full Codex message with the server name (same probe). The `agent` span of the runner records that raw error (`AGENTS.md:838`, repository documentation, not run here).
- Verified: `test_agent_turn_network_access[True]` fails on `main` in the agent runtime of the design probes, and passes in CI (2026-12-09). Step 1 records the failures of the Implementer environment.
- Unknown: whether `main` moved after `ae71a3e`. Read-only check: `git log -1 origin/main`. If it moved, merge `main` into the branch before step 1. The line numbers of this list can then move; the steps also name each function and test, so use the names.
- Unknown: whether the Implementer checkout is a `jj` repository. Read-only check: `jj workspace root`. If it fails, run `jj git init --colocate` before the first commit.
- Assumed: the Implementer machine reproduces the race with 2 busy processes for each CPU. If false, step 1 raises the load.

## Steps

### Measure the unchanged code

1. **Record the baseline on the unchanged code.** In the checkout of `romain.marcadier/codex-required-mcp-startup`, before any code change, run `uv sync --locked --prerelease=allow`. Save the script below as `load-loop.sh` outside the repository (for example in the parent directory of the checkout); do not commit it. The script stops only the busy processes that it started. It keeps the logs of each load level in `../load-logs/<label>-x<factor>/`; do not delete them. It sorts each run into one of three kinds: `race` (only `[allowed4-True]` failed, and the diff misses only `tool_search`), `pass` (both cases passed) and `other` (any other result, for example a setup error or another failure). Run `uv run pytest -rs -p no:cacheprovider > ../baseline-suite.txt 2>&1; tail -15 ../baseline-suite.txt` (about 3 minutes), then `bash ../load-loop.sh main` (about 6 minutes) → expect the suite summary to list the failures of this environment (keep `../baseline-suite.txt` for step 6), and expect the loop to print `main: race=N pass=P other=O of 24 runs` with N of 3 or more. Only N counts. For each `other` run, the script prints the log path: read the log and write the cause in the hand-off. If N is less than 3, run `BUSY_FACTOR=4 bash ../load-loop.sh main`, then `BUSY_FACTOR=8` if N is still less than 3, and keep the first factor that gives N of 3 or more for step 4.
   Proves: the load loop reproduces the race itself on this machine, not only some failure, so a clean result in step 4 shows the fix (first half of the design `[load]` criterion). Step 6 has a baseline for the `[suite]` criterion.

```bash
#!/usr/bin/env bash
# Usage: from the repository root, BUSY_FACTOR=<n> bash ../load-loop.sh <label>
# A run counts as "race" only for the expected tool_search mismatch.
set -u
label=$1
factor=${BUSY_FACTOR:-2}
logs="../load-logs/${label}-x${factor}"
mkdir -p "$logs"
pids=()
trap 'kill "${pids[@]}" 2>/dev/null; wait 2>/dev/null' EXIT
busy=$(( $(python3 -c 'import os; print(os.cpu_count())') * factor ))
for _ in $(seq "$busy"); do python3 -c 'while True: pass' & pids+=($!); done
for i in $(seq 24); do
  uv run --frozen pytest -q -p no:cacheprovider \
    "tests/test_codex_binary.py::test_declared_tools_match_report[allowed4-True]" \
    "tests/test_codex_binary.py::test_declared_tools_match_report[None-True]" \
    > "$logs/run_$i.log" 2>&1
done
python3 - "$logs" "$label" "$busy" <<'PY'
import pathlib, re, sys

logs, label, busy = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
race_case = "tests/test_codex_binary.py::test_declared_tools_match_report[allowed4-True]"
result = {"race": [], "pass": [], "other": []}
for log in sorted(logs.glob("run_*.log"), key=lambda p: int(p.stem.split("_")[1])):
    text = log.read_text(encoding="utf-8", errors="replace")
    summary = next((l for l in reversed(text.splitlines()) if re.search(r"\d+ (passed|failed|errors?)\b", l)), "")
    counts = {kind.rstrip("s"): int(n) for n, kind in re.findall(r"(\d+) (passed|failed|errors?)\b", summary)}
    failed = re.findall(r"^FAILED (\S+)", text, re.M)
    only_tool_search = re.search(r"Extra items in the right set:\nE\s+'tool_search'\n(?!E\s+')", text)
    if counts == {"passed": 2}:
        kind = "pass"
    elif (
        counts == {"failed": 1, "passed": 1}
        and failed == [race_case]
        and only_tool_search
        and "Extra items in the left set" not in text
    ):
        kind = "race"
    else:
        kind = "other"
    result[kind].append(log.name)
print(f"{label}: race={len(result['race'])} pass={len(result['pass'])} other={len(result['other'])} "
      f"of {sum(map(len, result.values()))} runs, {busy} busy processes, logs in {logs}")
for name in result["other"]:
    print(f"other: {logs / name}")
PY
```

### Write the tests first

2. **Add the slow-server and broken-server tests.** Make these changes, and do not change `src/` yet:
   - `tests/support/codex_fake_mcp.py`: read an optional `--startup-delay <seconds>` argument with `argparse` (default `0`) and sleep that long before `server.run()`. The existing callers pass no argument, so they do not change.
   - `tests/test_codex_binary.py`, `run_binary`: add the keyword `mcp_args: tuple[str, ...] | None = None`. When it is set together with `mcp=True`, the `echo` server runs `sys.executable` with `mcp_args` in place of the path of the fake server.
   - Add `test_slow_mcp_server_reaches_first_request`: `run_binary(tmp_path, fake_responses, allowed=[], mcp=True, mcp_args=(<path of codex_fake_mcp.py>, "--startup-delay", "2.5"))`. Assert that the tool names of `requests[0]["tools"]` equal `set(runner._effective_builtin_tools())` and contain `tool_search`.
   - Add `test_broken_mcp_server_fails_before_model_request`: `run_binary(tmp_path, fake_responses, allowed=[], mcp=True, mcp_args=("-c", "raise SystemExit(3)"))` inside `pytest.raises(CodexError, match="required MCP servers failed to initialize")` (`from openai_codex.errors import CodexError`). Assert that `"echo"` is in the error text and that `fake_responses[0].requests == []`.

   Run `uv run pytest tests/test_codex_binary.py -q -p no:cacheprovider -k "slow_mcp_server or broken_mcp_server"` → expect `2 failed`: the slow-server test shows `tool_search` missing from the first request, and the broken-server test shows `DID NOT RAISE`.
   Proves: both new tests detect the defect without CPU load, because they fail on the unchanged code.

### Make the change

3. **Require each scenario server.** In `McpServerSpec.to_codex_config_overrides` (`src/airedale/mcp.py:135-152`), append `f"{key_prefix}.required=true"` in the http branch and in the stdio branch. The unsupported-type error does not change. In the method docstring and in the MCP paragraph of the `src/airedale/harness/codex.py` module docstring (`codex.py:31-36`), say that each scenario server is required, so Codex waits for it and refuses to create the thread when it does not start. Add these unit tests:
   - `tests/test_mcp.py`, class `TestToCodexConfigOverrides`: a stdio spec named `tools` gives `mcp_servers.tools.required=true`; an http spec named `apm` gives `mcp_servers.apm.required=true`; an http spec named `my server` gives `mcp_servers."my server".required=true`.
   - `tests/test_harness_codex.py`, class `TestCodexToolPlan`: a `CodexRunner` with `mcp_servers=[McpServerSpec(name="echo", command="python")]`, run with `_run_fake`, sends `mcp_servers.echo.required=true` in `fake_codex.config.config_overrides`. In `test_run_uses_plan`, also assert that no override contains `.required=`, and keep the count of 7.

   Run `uv run pytest tests/test_mcp.py tests/test_harness_codex.py tests/test_codex_binary.py -rs -p no:cacheprovider` → expect every test to pass, except the tests of these files that also failed in step 1. Expect the two tests of step 2 and all 6 cases of `test_declared_tools_match_report` to pass. Commit `fix(codex): require scenario MCP servers at startup`, with a body that says why: Codex leaves out an optional server that is not ready after 1,000 ms, and a run without its scenario tools must fail and not give a score. Then run `jj diff --git -r @- tests/test_codex_binary.py` → expect no changed line inside `test_declared_tools_match_report`.
   Proves: both design `[unit]` criteria, the three design `[real-binary]` criteria, and the `codex.py` docstring part of the `[docs]` criterion.
4. **Run the load loop on the change.** Run `BUSY_FACTOR=<factor of step 1> bash ../load-loop.sh change` (about 6 minutes) → expect `change: race=0 pass=24 other=0 of 24 runs`: both cases pass in each of the 24 runs.
   Proves: second half of the design `[load]` criterion: the race does not occur under the load that reproduced it in step 1, and no other failure takes its place.

### Document the rule

5. **Write the README paragraph.** In `README.md`, section "MCP server fields", add the paragraph below after the field table (`README.md:432`) and before `#### Task fields`. Commit `docs(codex): describe the MCP server startup rule` → run `grep -n "MCP server startup" README.md` and read the paragraph → expect one match, and expect the paragraph to say: Codex waits for each scenario MCP server; 30 seconds is the Codex default for each startup step, not a limit on the total wait; a server that does not start fails the run before the first model request; a shorter `timeout_seconds` gives a run timeout that does not name the server.
   Proves: the README part of the design `[docs]` criterion, with a text that matches the experiment row (see Starting conditions).

```markdown
**MCP server startup.** For Codex runs, Airedale marks each scenario MCP server
as required (`required = true`), so Codex waits for each server to start before
the first model request. The Codex default startup timeout is 30 seconds for
each startup step (start, `initialize`, `tools/list`). It is not a limit on the
total wait. If a server does not start, the run fails before the model gets the
task. As for other runner errors, the experiment row and the `--fail-fast` error
show only the type and the place of the error (for example
`InternalRpcError at client.py:<line>`); the error that the runner raises in the
process, and the `agent` span of the run, keep the Codex message with the server
name. If `timeout_seconds` ends the run first, the run fails with a run timeout,
which does not name the server. Claude runs also wait for their MCP servers
(15 seconds) and fail if a server does not connect.
```

6. **Run the local checks.** Run `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest -rs -p no:cacheprovider` (about 4 minutes in total) → expect the first three to pass, and expect the failed tests of pytest to be the same list as in `../baseline-suite.txt`, with at least 6 more passed tests than in step 1.
   Proves: the design `[suite]` criterion on this machine: no new failure compared with `main`.

### Remove the design and plan files

7. **Remove the planning documents.** Remove `_docs/design.md` and `_docs/plan.md` in one commit `chore: remove the planning documents` → run `jj diff --stat -r @-` → expect only the two removed files in that commit. Do not push it alone: step 8 pushes it.
   Proves: the merged PR holds only the product change, and the CI that step 8 starts runs on the final head.

### Push the final head

8. **Push the final head and report its check state.** Run `jj bookmark set romain.marcadier/codex-required-mcp-startup -r @-`, then `jj git push -b romain.marcadier/codex-required-mcp-startup`. Run `jj log -r @- --no-graph -T commit_id` and `gh pr view 90 --json headRefOid,files,statusCheckRollup --jq '{head: .headRefOid, files: [.files[].path], checks: [.statusCheckRollup[] | {name: (.name // .context), state: ([.conclusion, .state, .status] | map(select(. != null and . != "")) | first)}]}'` → expect `head` to equal the local commit ID; expect `files` to be exactly `README.md`, `src/airedale/harness/codex.py`, `src/airedale/mcp.py`, `tests/support/codex_fake_mcp.py`, `tests/test_codex_binary.py`, `tests/test_harness_codex.py` and `tests/test_mcp.py`, with no `_docs/` file; and expect `checks` to list the checks of that head, each with its current state (some can still be pending). Put the head and the `checks` list in the hand-off, without a wait (no `gh pr checks --watch`).
   Proves: the PR head is the head that steps 3 to 6 proved, with only the product files. The Linux result of the new real-binary tests (the design probes ran on macOS only) and the rest of the design `[suite]` criterion in CI are checked by the Reviewer in the PR readiness audit for this head. If `checks` already shows a failed check that this PR causes, fix it in a new commit and run this step again: the reported head must be the head of the PR.
9. **Update the PR description.** Keep the title `fix(codex): require scenario MCP servers at startup`. Write why before what: the 1,000 ms grace of Codex, the missing `tool_search`, and the runs that gave a score without their tools; then the change, and the behavior change for a server that does not start. Add the two load-loop results of steps 1 and 4. Run `gh pr edit 90 --body-file <file>`, then `gh pr view 90 --json body,headRefOid` → expect both load-loop results in the body, the same head as step 8, no private issue key and no `Stacking` heading.
   Proves: the PR tells the reviewer the behavior change and the load result, and the proved head of step 8 does not change.

## Safe stop and recovery

- **Safe stop points.** Stop only between steps. Steps 1 and 2 make no commit. After step 3, each commit passes its own tests. The PR stays a draft, so a stop leaves `main` unchanged. A stop after step 7 and before step 8 leaves one unpushed commit only.
- **Undo a step.** `jj abandon <change id>` of the step commit. The previous step stays valid.
- **Signed commits.** `jj git push` signs the commits. If signing fails, do not push unsigned commits: stop and report to the Delivery Lead.
- **Step 1 gives `race` below 3 with `BUSY_FACTOR=8`.** Stop before step 2 and report to the Delivery Lead with the three loop results, the log directories and the CPU count. The design `[load]` criterion then cannot be met on this machine, and only an owner of the design can accept another proof.
- **A step-2 test passes on the unchanged code.** Stop and report to the Delivery Lead with the test output. The design premise (Codex leaves out a server that starts after 1,000 ms, and continues when a server exits) is then false for this machine, and the fix needs a new decision.
- **A step-2 test still fails after step 3.** Check that the unit test of step 3 shows `mcp_servers.echo.required=true`. If it does and the binary test still fails, stop and report to the Delivery Lead with the output: the pinned Codex does not behave as the design observed.
- **Step 4 has a `race` run.** Stop and report to the Delivery Lead with the logs of `../load-logs/change-x<factor>/`: the fix does not remove the race.
- **An existing test fails after a step.** Fix the code, not the assertion. The only allowed test changes are the ones in steps 2 and 3.
- **Step 1 or step 4 has `other` runs.** They do not count as the race. Read each log that the script names, and write the cause in the hand-off. In step 4, any `other` run fails the criterion: if the cause is the environment (for example a setup error that also occurs in step 1), run step 4 once more with the label `change-retry` (so the first logs stay); if `pass=24` is still not reached, stop and report to the Delivery Lead with the logs.
- **A red check that this PR did not cause** (for example a test that also fails on `main`). Do not fix it here. Report it to the Delivery Lead as a follow-up with the job link.
- **The Codex pin changes on `main` during the work.** Do not change pins in this PR. Merge `main` into the branch, then run steps 2 to 4 and 6 again, because the fix depends on the Codex startup rules of the pin.
