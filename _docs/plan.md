# Plan: wait for the MCP record before pi stops in the pi isolation test

## Execution brief

- **Outcome:** `tests/test_pi_isolation.py` keeps pi's RPC stdin open until the `bash` response and a complete `mcp-env.json` line are there. The stub `tests/support/env_record_mcp.py` gets the control handshake of the approved design, so the test can stop it and can prove that it has ended. In the end, the pull request changes only these two files.
- **Delivery:** three commits on the bookmark of the draft pull request DataDog/airedale#91 (`romain.marcadier/pi-mcp-record-wait`), on top of the `_docs/` commits:
  1. `test(support): add a control handshake to the env record stub`
  2. `test(pi): add record reader and stub control tests`
  3. `test(pi): wait for the MCP env record before closing RPC stdin`

  Each commit has a body that says why, wrapped at 72 columns (`AGENTS.md` section 8).
- **Who runs what:** the Implementer runs steps 1 to 12. The Reviewer runs step 13 in the pull request readiness check, after the push; nobody waits for CI in a loop. Step 14 runs when the workflow removes the `_docs/` files.
- **Riskiest step:** step 5 (the reproduction with the old flow). It must fail, and it depends on the speed of the machine. Its recovery is in "Safe stop and recovery".
- **Time:** about 2 hours of work, plus about 25 minutes of local test runs (the full suite took 4 to 8 minutes in the agent sandbox, and the load loop about 5 minutes).

## Starting conditions

- Verified (issue comment, 2026-12-09): Romain approved the design. The approved file is `_docs/design.md` on head `42f0da8` of DataDog/airedale#91, `SHA-256` `41d2e11811fe919ab5f82c05a1e614b576a1115fbf46da5184cd026dda9452cf`.
- Verified (`gh pr view 91`, 2026-12-09): the pull request is a draft, base `main`, head branch `romain.marcadier/pi-mcp-record-wait`. It changes only `_docs/design.md`. It has no review comments from Romain.
- Verified (`gh api repos/DataDog/airedale/commits/main`, 2026-12-09): `main` is `ae71a3e`, the base of the design line references.
- Verified (`pi --version`, 2026-12-09, runtime host): pi `1.8.0`, and `node` is installed.
- Verified (runtime host, `ae71a3e`, `UV_PROJECT_ENVIRONMENT` outside the repository): `uv run pytest tests/test_pi_isolation.py` gives 4 passed. `ruff format --check`, `ruff check --no-fix` and `pyright` pass.
- Verified as an observation (same run; the cause of each failure is not verified): the full suite in the agent sandbox gave 6 failed and 87 errors. The 87 errors are in `tests/test_workspace_capture.py` and give the message "git does not apply GIT_CONFIG_GLOBAL and GIT_CONFIG_NOSYSTEM" (a `git` shim is first on `PATH` in the sandbox). The 6 failures are 5 tests in `tests/test_experiment_capture.py` and `tests/test_codex_binary.py::test_agent_turn_network_access[True]`. With the real `git` first on `PATH`, the two capture files still gave 3 failures. So the local full-suite check compares with a baseline (step 2), and CI (step 13) is the reference for a clean full suite.
- Verified (`.github/workflows/ci.yml` and the checks of DataDog/airedale#91, 2026-12-09): the CI workflow has the jobs `checks (format, lint)`, `test (py3.11)` to `test (py3.14)` and `test-windows (py3.13)`; they run `uv run pytest -rs` and do not install pi. The check `devflow/mergegate` is a separate approval gate. It stayed pending on the documents head while all the CI jobs passed.
- Verified (2026-12-09, documents head `42f0da8`, CI run `48294241973`): `gh run view --log` fails in the agent sandbox ("creating cache directory"), and `gh api --allow-escape-sequences repos/DataDog/airedale/actions/jobs/<job id>/logs` gets the log. The logs give `2623 passed, 11 skipped` on each Linux job, `2287 passed, 347 skipped` on Windows, and 3 skips of `tests/test_pi_isolation.py` on each job.
- Verified (`pyproject.toml:72`): ruff selects `E`, so the stub imports after the handshake need `# noqa: E402`.
- Verified (Planner runs, 2026-12-09): in the agent sandbox, loopback sockets, `pgrep` and `uv run` work; `ps` does not.
- Assumed: the Implementer runs on the same host with the same pi. Step 1 checks this.
- Unknown: whether `main` changed after `ae71a3e`. Step 1 checks this, read-only.

## Steps

1. **Check the starting state.** Run `jj workspace root`, `pi --version`, `gh pr view 91 --repo DataDog/airedale --json isDraft,headRefName,headRefOid,files` and `gh api repos/DataDog/airedale/compare/ae71a3e...main --jq '[.files[].filename]'` → expect a jj workspace path, `1.8.0`, a draft whose files are only under `_docs/`, and a compare list that contains neither `tests/test_pi_isolation.py` nor `tests/support/env_record_mcp.py`. Write the `headRefOid` value in the pull request description as "documents head" (step 13 uses it). Then run `jj new romain.marcadier/pi-mcp-record-wait -m "wip: wait for the MCP env record in the pi isolation test"` → expect an empty working-copy change on top of the bookmark.
   Proves: the plan starts from the approved design and from the code that the design cites.

2. **Record the local baseline.** On the starting change, run `uv run pytest -q -rfE --tb=no -p no:cacheprovider > ../baseline.txt 2>&1`, then `grep -E '^(FAILED|ERROR) ' ../baseline.txt | sed 's/ - .*//' | sort > ../baseline-ids.txt` → expect a summary line (6 failed and 87 errors were observed; another count is not a problem if the host changed), and no line for `tests/test_pi_isolation.py` in `../baseline-ids.txt`.
   Proves: a later local failure that is not in this list comes from the change.

3. **Change the stub.** In `tests/support/env_record_mcp.py`, add the `argparse` command line (positional record path; `--control HOST:PORT:TOKEN:REPLY`, `--sleep-before-ready`, `--sleep-before-record`). With `--control`: sleep before ready, connect with a 5 s timeout, send the token, read one line with a 5 s deadline, and call `os._exit(0)` on any result other than the reply. Then start the daemon watchdog thread (read until the end of data or an `OSError`, then take the record lock and call `os._exit(0)`). Only then import `mcp` (`# noqa: E402`), sleep before the record, and write the record while the record lock is held. Run `uv run pytest -q -rs -p no:cacheprovider tests/test_claude_binary.py tests/test_codex_binary.py` → expect the same failed and skipped tests as in step 2 for these files (on the runtime host: `test_agent_turn_network_access[True]` failed and 3 skips), because these tests call the stub with the record path only. Then `jj commit -m` with the first commit message of the brief and a body.
   Proves: with only the record path, the stub behaves as before (design invariant).

4. **Add the record reader, the stub control and their tests.** In `tests/test_pi_isolation.py`, add the record reader, the stub control helper (loopback listener on `127.0.0.1` port 0, token and reply from `secrets.token_hex`, accept and answer, stop with the states "not connected", "exited with pi", "stopped by the test" and "still running") and these tests, which do not use `needs_pi`:
   - `test_record_reader_*`: an absent file, an empty file, a last line without a newline, and a last line that is not JSON give no record; one and two complete lines give the last record.
   - `test_stub_control_stops_a_slow_start`: start the stub with `subprocess.Popen` and `--sleep-before-record 30`, wait for the token, stop the control.
   - `test_stub_control_late_stub_ends`: close the listener, then start the stub with `--sleep-before-ready 1`.
   - `test_stub_control_port_in_use[echo]` and `[silent]`: close the listener, bind another listener to the same port, start the stub with the old `--control` value; the other listener sends the token back, or sends nothing.

   Run `uv run pytest tests/test_pi_isolation.py -k "record_reader or stub_control" -v -p no:cacheprovider` → expect all selected tests passed: "stopped by the test" with the `Popen` process ended in 5 s with status 0; the late stub and both port-in-use cases ended with status 0 in 10 s, and the other listener got the token; no record file in any stub control case; the `[silent]` case takes about 5 s. Then run `uv run pytest tests/test_pi_isolation.py -k "record_reader or stub_control" --collect-only -q -p no:cacheprovider | grep -c '::'` → expect a number, the count of new tests without pi; write it in the pull request description as "new tests without pi" (step 13 uses it). Then `jj commit -m` with the second commit message.
   Proves: the record reader rule, the stop of a connected stub, and that a late stub or a stub on a reused port cannot write a record (the design unit criteria, local part).

5. **Reproduce the race with the old flow (not committed).** In the working copy, change only the stub arguments of the current `test_shell_and_mcp_receive_filtered_environment` to `(stub, str(record), "--sleep-before-record", "1.5")`. Run `uv run pytest -q -p no:cacheprovider "tests/test_pi_isolation.py::test_shell_and_mcp_receive_filtered_environment" 2>&1 | tee ../repro-old-flow.txt` → expect `1 failed` and a `FileNotFoundError` for `mcp-env.json` at the record read. Then run `jj restore` and `jj diff` → expect an empty diff.
   Proves: the slow-start variant fails with the old flow (first half of the reproduction criterion).

6. **Replace the flow and add the live tests.** In `tests/test_pi_isolation.py`, add the module constants for the bounds (wait 30 s, exit 30 s, stub stop 5 s) and the run helper of the design: `Popen` with stdout and stderr in `tmp_path / "pi-io"`, the request written and stdin kept open, 10 ms polls, the response selected by `type == "response"` and `id == "env"`, the stdin close, the kill through `Popen.kill()` after the exit bound, the stub control stop, the record read only after that, cleanup in `finally`, and the diagnostics text. Rewrite `test_shell_and_mcp_receive_filtered_environment` with `--control` and the parameters `fast-start` (`--sleep-before-record 0`) and `slow-start` (`--sleep-before-record 1.5`). Keep the isolation assertion lines unchanged. Add `test_forced_shutdown_stops_the_stub[ready-now]` and `[ready-late]` (`needs_pi`, skipped when `os.name == "nt"`, `--sleep-before-ready 0` or `1`, `--sleep-before-record 30`; the run helper waits for the token, sends `SIGSTOP` to pi with `Popen.send_signal` before the stdin close, exit bound 1 s through `monkeypatch`). Run `uv run pytest tests/test_pi_isolation.py -v -p no:cacheprovider` → expect every test passed, including `[fast-start]`, `[slow-start]`, `[ready-now]` and `[ready-late]`, and no skip. The forced tests assert the stub token, the kill of pi, the text "pi did not exit within 1 s after the stdin close; killed", the state "stopped by the test" and no record file. Then `jj commit -m` with the third commit message.
   Proves: the live integration criterion, the forced-shutdown proof, and that the slow-start variant passes with the new flow (second half of the reproduction criterion).

7. **Run the slow-start check under load.** From the repository root, make a run directory that only this check uses, then run 30 times under one busy process for each CPU core:

   ```bash
   # Resolved with `pwd -P`, because pytest resolves `--basetemp` and the stub command line has that form.
   export RUN_DIR="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/airedale-pi-isolation.XXXXXX")" && pwd -P)"
   echo "$RUN_DIR"
   uv run python - <<'EOF'
   import os, subprocess, sys
   run_dir = os.environ["RUN_DIR"]
   # Each worker ends by itself after 900 s, also when this script is killed.
   busy = "import time\nend = time.monotonic() + 900\nwhile time.monotonic() < end:\n    pass\n"
   workers = [subprocess.Popen([sys.executable, "-c", busy]) for _ in range(os.cpu_count() or 1)]
   fails = 0
   try:
       for i in range(30):
           with open(f"{run_dir}/load-{i}.txt", "w") as out:
               result = subprocess.run(
                   [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp", f"{run_dir}/load-{i}",
                    "tests/test_pi_isolation.py::test_shell_and_mcp_receive_filtered_environment"],
                   stdout=out, stderr=subprocess.STDOUT,
               )
           fails += result.returncode != 0
   finally:
       for worker in workers:
           worker.kill()  # Popen polls first, so it signals only its own child that is not reaped
       for worker in workers:
           worker.wait()
   print(f"failures={fails}")
   EOF
   ```

   → expect `failures=0`, and `2 passed` in each `$RUN_DIR/load-*.txt` file. The loop takes about 5 minutes.
   Proves: the reproduction criterion "30 runs of both variants under CPU load give 0 failures".

8. **Check for a stub that stays.** In the same shell, run the whole file once more with the run directory: `uv run pytest -q -p no:cacheprovider --basetemp "$RUN_DIR/file" tests/test_pi_isolation.py` → expect every test passed. Run `find "$RUN_DIR/file" -name mcp-env.json | head -1` → expect a path that starts with the value of `$RUN_DIR`. This is the record path that the stub gets on its command line, so it shows that the next check can match a stub. Then run `pgrep -fl -- "$RUN_DIR"; echo "exit=$?"` → expect no process line and `exit=1`. Only the stubs of steps 7 and 8 have a path under `$RUN_DIR`, so this check does not see other runs.
   Proves: no stub process stays after the local runs, including the forced shutdown and stub control tests.

9. **Run the full local checks.** Run `uv run ruff format --check .`, `uv run ruff check --no-fix .` and `uv run pyright` → expect "already formatted", "All checks passed!" and `0 errors`. Then run the step 2 commands again with `../after.txt` and `../after-ids.txt`, and run `comm -13 ../baseline-ids.txt ../after-ids.txt` → expect no output (no new failure or error) and no `tests/test_pi_isolation.py` line in `../after-ids.txt`.
   Proves: the lint, format, type and suite criterion on the local host (step 13 gives the CI result).

10. **Check the scope of the code changes.** Run `jj diff --from main@origin --to @- --name-only | grep -v '^_docs/'` → expect exactly `tests/support/env_record_mcp.py` and `tests/test_pi_isolation.py` (the `_docs/` files stay until step 14). Run `grep -nE 'assert "PATH" in output|assert_hidden\(output, markers\)|assert_hidden\(mcp_record, markers\)' tests/test_pi_isolation.py` → expect one line for each of the three assertions. Run `grep -nE 'os\.kill|killpg|TerminateProcess|pkill' tests/test_pi_isolation.py tests/support/env_record_mcp.py` → expect no output.
    Proves: the code changes stay in the two files, the isolation assertions are unchanged, and no code signals a process by a PID read from a file or by a name.

11. **Push.** Run `jj bookmark set romain.marcadier/pi-mcp-record-wait -r @-` and `jj git push -b romain.marcadier/pi-mcp-record-wait`, then `gh pr view 91 --repo DataDog/airedale --json headRefOid --jq .headRefOid` and `jj log -r @- --no-graph -T commit_id` → expect a successful push and the same commit id from both commands. Do not wait for CI.
    Proves: the pull request head is the commit that steps 6 to 10 checked.

12. **Put the local evidence in the pull request description.** Add to the description of DataDog/airedale#91 three lines: `old flow: <the FileNotFoundError line of ../repro-old-flow.txt>`, `load: failures=0 in 30 runs`, and `leak check: no stub process`, next to the "documents head" and "new tests without pi" values from steps 1 and 4. Run `gh pr view 91 --repo DataDog/airedale --json body --jq .body | grep -cE 'FileNotFoundError|failures=0|no stub process'` → expect `3`.
    Proves: the review requirement that the reproduction results are in the pull request description.

13. **Read the CI result (Reviewer, pull request readiness check).** Get the named jobs of the implementation head, without `devflow/mergegate`: `gh pr view 91 --repo DataDog/airedale --json headRefOid,statusCheckRollup --jq '.headRefOid, (.statusCheckRollup[] | select(.name == "checks (format, lint)" or (.name | test("^test(-windows)? \\(py3\\.1[1-4]\\)$"))) | [.name, .conclusion, .detailsUrl] | @tsv)'` → expect the head of step 11 and `SUCCESS` for all six jobs. If a job is not finished, the result is "pending": report it, and do the check again in a later readiness check. Then define this function and run it for the run id in the `detailsUrl` of the implementation head, and for the CI run of the documents head (`gh run list --repo DataDog/airedale --workflow CI --commit <documents head> --json databaseId --jq '.[0].databaseId'`):

    ```bash
    summarize() {  # $1 = CI run id, $2 = output directory
      mkdir -p "$2"
      gh run view "$1" --repo DataDog/airedale --json jobs \
        --jq '.jobs[] | select(.name | test("^test")) | [.databaseId, .name] | @tsv' |
      while IFS=$'\t' read -r job name; do
        gh api --allow-escape-sequences "repos/DataDog/airedale/actions/jobs/$job/logs" > "$2/$job.log"
        fetch=$?
        summary=$(grep -aE '=+ .*passed.* in [0-9.]+s' "$2/$job.log" | tail -1 | sed 's/^[^ ]* //')
        skips=$(awk -F'[][]' '/SKIPPED \[[0-9]+\] tests[\/\\]test_pi_isolation\.py/ {s += $2} END {print s + 0}' "$2/$job.log")
        echo "$name | fetch exit=$fetch | $summary | test_pi_isolation skips=$skips"
      done
    }
    ```

    → expect, for each of the five test jobs of both runs, `fetch exit=0` and a summary line. A missing summary line or a fetch exit other than 0 is "no result", not a pass. For each test job, expect the passed count of the implementation head to be the passed count of the documents head plus "new tests without pi" from the pull request description, and `test_pi_isolation skips=6` (3 before) on the implementation head. If a count is different, compare the `SKIPPED` lines of the two logs to find the cause before the check is a pass.
    Proves: the record reader and stub control tests ran and passed in CI on Linux and on Windows (design unit criteria, CI part), and the CI checks for format, lint, types and the full suite pass.

14. **Check the final file list (when the workflow removes the `_docs/` files).** After the commit that removes `_docs/design.md` and `_docs/plan.md` is pushed, run `gh pr view 91 --repo DataDog/airedale --json headRefOid,files --jq '.headRefOid, ([.files[].path] | sort)'`, with no filter → expect the pushed head, and exactly `["tests/support/env_record_mcp.py","tests/test_pi_isolation.py"]` with no other path. GitHub computes this list against the merge base, so a later change of `main` does not change it.
    Proves: the design criterion "the diff changes only `tests/test_pi_isolation.py` and `tests/support/env_record_mcp.py`" for the final pull request.

## Safe stop and recovery

- After steps 3, 4 and 6, the new commit passes its own checks, so the work can stop there with a consistent bookmark. Do not push before steps 9 and 10 pass.
- Step 1 finds pi absent or not `1.8.0`: do steps 2 to 4 (they do not need pi), then stop and report to the Delivery Lead, because steps 5 to 8 need Pi 1.8.0.
- Step 1 finds a change in `main` to one of the two files: stop before step 3 and report, because the line references of the approved design may be wrong.
- Step 3 or 4 changes the result of a Claude or Codex test: stop and fix the stub so that it behaves as before with the record path only. Do not change those two test files (design exclusion).
- Step 5 passes instead of failing: run it 2 more times. If it never fails, restore the working copy, stop, and report the machine and the times, because the slow-start variant then does not prove the fix on this machine (design risk). Do not change the 1.5 s value without a design change.
- Step 5 interrupted: run `jj restore` and check that `jj diff` is empty before step 6.
- Step 6 or step 7 fails: keep the diagnostics text from the output, do not raise a bound, and report it with the time waited. The bounds change only on data.
- Step 7 interrupted: the script stops its own workers in `finally`. If the script itself was killed, each worker ends by itself within 900 s. Do not stop processes by name.
- Step 8 finds a process line: wait 15 s (the design bound for a stub that has not connected is its 1 s sleep plus 10 s) and run the `pgrep` command again. If the line is still there, it is a cleanup defect: do not kill the process, report its `pgrep` line to the Delivery Lead, and fix the run helper or the stub before step 9.
- Step 13 gives "no result" for a log: run the `gh api` command again once. If it still fails, report "no result" with the error. Do not count it as a pass.
- Step 13 finds a failed job for a test that this pull request changes: this is review feedback on this pull request, so the Implementer fixes it in a new commit, and steps 9 to 13 run again. If the fix needs another mechanism than the design's handshake, stop and report to the Delivery Lead.
- Step 13 finds a failed job for a test that this pull request does not change, and the same test fails on `main`: write it as follow-up work, and do not fix it here.
- Step 14 shows another path: stop and report it before the pull request leaves draft.
