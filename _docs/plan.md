# Plan: per-engine scenario limits, CI recipe, and `--min-score` exit gate

## Execution brief

**Outcome.** One PR ([DataDog/airedale#77](https://github.com/DataDog/airedale/pull/77)) that delivers the approved design in `_docs/design.md`:
- a managed MCP server stops its whole process group, also when startup fails or is cancelled;
- all cells end before the workspaces and the managed servers close;
- a first Ctrl+C at any time gives exit `130` on all platforms, each cell finishes its cleanup first, and a second Ctrl+C still force-quits;
- the `--min-score X` gate uses the scores of all repetitions and exits `3` when it fails;
- `README.md` and `AGENTS.md` document the engine limits, the exit codes, and a CI recipe.

**Scope and exclusions.** No change to `src/airedale/harness/codex.py` (DataDog/airedale#31 owns it), to `src/airedale/summary.py`, or to `ExperimentRunSummary.rows` (DataDog/airedale#39 owns them). No change to `LICENSE-3rdparty.csv`: its check is red for a reason outside this PR. No new workflow file in `.github/workflows`.

**Order.** The steps go from the lowest layer to the highest: the server cleanup first, then the cell cleanup, then the interrupt rule that relies on both, then the scores and the gate, then the docs. Each step ends with 1 `jj` commit with the subject given in the step, and with `uv run pytest` green, so work can stop and resume after any step. Expected time: about 9 hours in total; each step gives its own estimate.

**First action.** In `src/airedale/mcp.py`, put the part of `ManagedMcpServer.__aenter__` after the process start in a `try` block, then write the first test in `tests/test_mcp.py` (step 1).

## Starting conditions

- Verified (`gh pr view 77 --repo DataDog/airedale`): the PR is a draft on branch `romain.marcadier/min-score-ci`, based on `main` at `70deee5`, and it contains only `_docs/design.md`.
- Verified (`uv.lock`, `pyproject.toml`): `ddtrace` 4.17.2, `openai-codex` 0.171.0, `ruff` 0.17.6; Python `>=3.11,<3.15`, so `BaseExceptionGroup` exists on all supported versions.
- Verified (`CONTRIBUTING.md:174-179`, `README.md:105-111`, `.github/workflows/ci.yml:22-84`): CI runs `ruff format --check`, `ruff check --no-fix`, `pyright`, and `pytest` on Linux for Python 3.11 to 3.14 (required), and `pytest` on Windows for Python 3.13 (not required; a failure is a regression). `ruff format --check` also checks Python blocks in Markdown files (the first version of `_docs/design.md` failed it).
- Verified (local run with Python 3.14.7): `signal.raise_signal(signal.SIGINT)` runs a Python-level handler before it returns, and `loop.call_soon_threadsafe` from that handler cancels a pending `gather` in the event loop.
- Verified (local run): with `asyncio.gather`, a cell that raises `asyncio.CancelledError` ends the gather at once while the other cell still runs; a `finally` block that cancels and awaits all cell tasks makes the other cell finish its cleanup before the shared teardown.
- Verified (local runs with Python 3.12.9 and 3.14.7, during the plan review): after `matrix_task.cancel()`, the gather ends when the first cell has ended, and a second `cancel()` in the `finally` block stops a slower cell in its cleanup; with the `task.cancelling() == 0` check, both cells finish their cleanup before the teardown.
- Verified (local run during the plan review): with only the SIGINT handler of `asyncio.run` (the Windows path of `main`), a SIGINT followed by a startup error before the next `await` gives that error, so the CLI exits `1`, not `130`.
- Verified (CPython `asyncio/proactor_events.py`, `BaseProactorEventLoop.__init__`): the Windows event loop calls `signal.set_wakeup_fd` in the main thread, so a Python-level SIGINT handler wakes it, and `loop.call_soon_threadsafe` works there.
- Verified (`src/airedale/harness/pi.py:1376-1396`, `:1452-1461`): the pi runner already signals its process group with `os.killpg(process.pid, sig)` after the leader exited; the new `_signal_group` uses the same call.
- Verified (`tests/test_experiment.py:266-286`, `:313-346`): the `_spy` helper and the `asyncio.run(run_experiments(...))` tests show how to replace `managed_servers`, `enable_llmobs`, and the dataset with fakes.
- Verified (GitHub Actions job 142561773006): the `LICENSE-3rdparty` check fails because the `docstring-parser` author metadata changed; this PR does not cause it and does not fix it.
- Assumed: the Linux CI runners have an init process that reaps orphan processes. If not, `_terminate` waits up to about 6 seconds more for a zombie, and the tests still pass, because they check with a file lock, not with `kill(pid, 0)`.
- Unknown: whether the recipe `pyproject.toml` resolves without `[tool.uv] prerelease = "allow"` → step 9 runs `uv lock` on the pushed head and adds the setting only if `uv lock` fails because of a pre-release.
- Unknown: the exact line numbers after the earlier steps → each step names the functions to change; the line numbers in this plan are for `main` at `70deee5`.

## Steps

1. **A managed server stops its whole process group (about 1.5 hours)** — in `src/airedale/mcp.py`, change `ManagedMcpServer.__aenter__` (`try` block around the pipe readers and the health wait, `except (Exception, asyncio.CancelledError)`, `await asyncio.shield(self._terminate())`, raise again), `_signal_group` (`os.killpg(process.pid, sig)` also after the launcher exited; `ProcessLookupError` = empty group), and `_terminate` (SIGTERM, then `_wait_stopped` for the launcher and the group, then SIGKILL only if a member is still alive, then a bounded wait and a warning), and add `_wait_stopped`; add the class `TestManagedMcpServerStartupCleanup` in `tests/test_mcp.py` (skipped on Windows) with `test_health_timeout_stops_and_reaps_the_process`, `test_cancel_during_health_wait_stops_and_reaps_the_process`, `test_process_that_exits_during_startup_raises_as_before`, `test_child_of_an_exited_launcher_is_stopped`, and `test_child_that_ignores_sigterm_is_killed`, as described in section 5.1 of the design → `uv run pytest tests/test_mcp.py` → expect all tests to pass, also the existing `test_terminate_does_not_hang_on_flooding_child`; commit `fix(mcp): stop the whole process group of a managed server`.
   Proves: a managed server that times out, or is cancelled, during startup has its process stopped and reaped, and the error propagates.
   Proves: the child of a launcher that exited is stopped, and a child that ignores SIGTERM is stopped with SIGKILL.
   Proves: `ManagedMcpServer.__aenter__` does not catch `KeyboardInterrupt` (the Reviewer reads the `except` clause).

2. **All cells end before the cleanup (about 0.5 hours)** — in `run_experiments` (`src/airedale/experiment.py:150-177`), keep `cell_tasks`, set `matrix_task = asyncio.gather(*cell_tasks)`, and add the `finally` block inside the `async with` block that cancels each cell task with `not task.done() and task.cancelling() == 0` (never a second cancel), then awaits all cell tasks; add the class `TestCellCleanup` in `tests/test_experiment.py` with `test_a_cell_that_cancels_itself_waits_for_the_other_cells` and `test_a_fail_fast_error_waits_for_the_other_cells` (all platforms) → `uv run pytest tests/test_experiment.py -k TestCellCleanup` → expect the order list `["cell 2 cleanup", "teardown"]` in both tests, and the same `ExperimentTaskError` in the second test (the first test checks only the order here; step 3 adds the check that the run raises `EvaluationInterrupted`); commit `fix(experiment): wait for all cells before the cleanup`.
   Proves: all cells end before the shared teardown, when 1 cell cancels itself and when 1 cell fails with `--fail-fast`; the `--fail-fast` error is unchanged.

3. **Each first Ctrl+C exits `130` (about 2.5 hours)** — in `src/airedale/experiment.py`, add `EvaluationInterrupted` and `_is_force_quit`, replace `loop.add_signal_handler` with the Python-level handler (`_on_sigint`, `_stop_matrix`), installed on all platforms (no `sys.platform` check), add the check before the matrix and the check in `_bounded`, add the outer `except BaseException` with the force-quit check and the `Error after the interrupt: <summary>` line, restore the previous handler in the `finally` block, and raise `EvaluationInterrupted` when `shutdown_requested or matrix_cancelled`; in `src/airedale/cli.py:130-157`, catch `EvaluationInterrupted` and return `130`; add the class `TestInterrupts` in `tests/test_experiment.py` (not skipped on any platform) with `test_sigint_during_startup_skips_the_matrix`, `test_sigint_then_startup_error_is_an_interrupt`, `test_startup_error_without_sigint_propagates`, `test_sigint_during_the_matrix`, `test_no_new_cell_after_a_request`, `test_previous_handler_is_restored`, `test_a_cell_that_cancels_itself_is_an_interrupt`, `test_sigint_in_the_last_cell`, `test_sigint_during_cleanup`, `test_sigint_then_cancellation_group_is_an_interrupt`, `test_awaited_cleanup_of_each_cell_completes`, `test_force_quit_after_sigint_is_raised_again` (2 cases: `KeyboardInterrupt`, and a group that holds one), and `test_is_force_quit`; add `TestMinScoreGate::test_interrupt_exits_130` (2 cases: with and without `--min-score`) in `tests/test_cli.py` → `uv run pytest tests/test_experiment.py tests/test_cli.py` → expect all tests to pass, in the tests with a marker text `stderr` has the exception type but not the marker, and in `test_awaited_cleanup_of_each_cell_completes` the list has "cell 1 cleanup" and "cell 2 cleanup" before "teardown"; to check that this test can fail, remove the `cancelling()` check for 1 run → expect the test to fail ("cell 2 cleanup" is missing), then restore the check; commit `fix(cli): exit 130 for each interrupt`.
   Proves: an interrupted run exits `130`, with and without `--min-score`.
   Proves: a SIGINT during startup, also when startup returns without an `await`, stops the run before any cell starts, and cleanup runs.
   Proves: a SIGINT followed by a startup error gives `EvaluationInterrupted`, and `stderr` has no raw error text; a startup error without SIGINT propagates as before.
   Proves: a SIGINT during the matrix cancels it, and no new cell starts after the request; cleanup runs.
   Proves: after a SIGINT, each cell finishes its awaited cleanup before the shared teardown, because no cell gets a second cancel.
   Proves: a SIGINT during the last cell, which returns before the cancel runs, and a SIGINT during cleanup each give `EvaluationInterrupted`.
   Proves: a SIGINT followed by a `BaseExceptionGroup` that holds a cancellation gives `EvaluationInterrupted`, and a force-quit (`KeyboardInterrupt`, or a group that holds one) leaves `asyncio.run` unchanged.
   Proves: the previous SIGINT handler is restored after the run.

4. **The scores of all repetitions are collected (about 0.5 hours)** — in `_run_cell` (`src/airedale/experiment.py:250-306`), keep the evaluator in a local variable, add `_collect_scores(result, evaluator_name)`, and set the new field `ExperimentRunSummary.scores`; do not change the `rows=` line; add the class `TestCollectScores` in `tests/test_experiment.py` with `test_reads_every_run`, `test_missing_values_give_none`, and `test_no_runs_gives_no_entries` → `uv run pytest tests/test_experiment.py -k TestCollectScores` → expect 1 entry per repetition over 2 runs, `None` for a task error, an evaluation error, `None`, `True`, and `nan`, and no entries for a result without `runs` (and with `rows`); commit `feat(experiment): collect the scores of all repetitions`.
   Proves: `_collect_scores` reads `result["runs"]` and never reads `result["rows"]`.

5. **The `--min-score` gate sets the exit code (about 1.5 hours)** — add `src/airedale/score_gate.py` (`CellScore`, `check_scores`, `format_report`); in `src/airedale/cli.py`, add `--min-score` with a type function (finite float in `[0, 1]`, else `argparse.ArgumentTypeError`), and run the gate after the URL lines when the flag is set and it is not a dry run; add `tests/test_score_gate.py` (`test_pass`, `test_fail`, `test_missing`, `test_empty`, `test_report_lines`) and, in `tests/test_cli.py`, `TestMinScoreParser` (`test_default_is_none`; `test_accepts_bounds` with `0`, `0.8`, `1`; `test_rejects_values` with `-0.1`, `1.1`, `nan`, `inf`, `abc`) and `TestMinScoreGate` (`test_no_flag_keeps_exit_0`, `test_all_cells_pass`, `test_one_cell_below`, `test_uses_all_repetitions`, `test_mean_of_all_repetitions_passes`, `test_exact_threshold_passes`, `test_missing_score_fails`, `test_no_cell_fails`, `test_dry_run_skips_the_gate`) → `uv run pytest tests/test_cli.py tests/test_score_gate.py` → expect all tests to pass: `[0.9, 0.3]` with `0.8` exits `3`, `[1.0, 0.6]` and `[0.8, 0.8, 0.8]` exit `0`, a `None` score and an empty list exit `3`, a dry run exits `0`, and the rejected values raise `SystemExit` with code `2`; commit `feat(cli): add --min-score exit gate`.
   Proves: `--min-score` accepts only finite values in `[0, 1]`; other values exit `2`.
   Proves: without `--min-score`, the exit codes `0`, `1`, and `2` do not change for completed runs (the new no-flag test, and the existing `tests/test_cli.py` tests).
   Proves: with `--min-score`, the gate uses the scores of all repetitions; a missing score, a task error, or an empty matrix makes it exit `3`; `--dry-run` with `--min-score` exits `0`.

6. **The docs match the code (about 1.5 hours)** — edit `README.md` and `AGENTS.md` as listed in sections 2.4 and 2.5 of the design: the engine table "Engine support for scenario limits", the links from the `[defaults]` and scenario tables, the CLI reference line and the exit code table, the "Run in CI" section with its 8 subsections, and the `AGENTS.md` comments, bullets, module lines, and CLI contract → compare each cell of the engine table with `claude.py:283-294` and `:1048-1053`, `codex.py:159-183`, `pi.py:98-100`, `:199`, and `:836-841`, and `base.py:469`; run `grep -n "uv run --frozen airedale" README.md` and `grep -nE '^\s*airedale ' README.md` → expect each command in "Run in CI" to start with `uv run --frozen airedale`, and no bare `airedale` command in that section; run `grep -nE '\b130\b|exit 3|\b3\b.*gate' README.md AGENTS.md` → expect the same 5 exit codes and the same gate and interrupt rules in both files; commit `docs: document engine limits, exit codes, and a CI recipe`.
   Proves: the README engine table matches the cited code lines.
   Proves: `README.md` and `AGENTS.md` list the same 5 exit codes, the same gate rules, and the same interrupt rules.
   Proves: the "Run in CI" section has the 8 subsections of the design, with the 30-minute and 2-hour cache times, and each command starts with `uv run --frozen airedale`.

7. **The full local check passes, and the scope holds (about 15 minutes)** — run `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright`, and `uv run pytest` → expect all 4 to pass; run `jj diff --from 70deee5 --stat src/airedale/harness/codex.py src/airedale/summary.py` → expect no changed file; run `jj diff --from 70deee5 --git src/airedale/experiment.py | grep -nE '^[-+].*rows='` → expect no match; run the internal tracker key check of the PR description rules on `README.md`, `AGENTS.md`, `src`, `tests`, the PR title, and the PR description → expect no match.
   Proves: `ExperimentRunSummary.rows` and the summary table do not change, and `codex.py` does not change.
   Proves: the repository files and the PR text contain no internal tracker keys or URLs.

8. **CI runs on the pushed head (about 5 minutes, without waiting for the result)** — `jj git push` for the PR branch, then read the head SHA with `gh pr view 77 --repo DataDog/airedale --json headRefOid` → expect the `CI` workflow to start on that SHA; the Reviewer checks its result. Expect `checks (format, lint)`, `test (py3.11)` to `test (py3.14)`, and `test-windows (py3.13)` to pass, and `LICENSE-3rdparty` to stay red for the known reason.
   Proves: `ruff format`, `ruff check`, `pyright`, and `pytest` pass on all supported Python versions, including the Python blocks in Markdown files.
   Proves: the SIGINT tests of `tests/test_experiment.py` pass in the Windows CI job, so exit `130` holds on Windows too.

9. **The CI recipe installs the pushed head (about 15 minutes)** — in an empty temporary directory outside the repository, write the recipe `pyproject.toml` from `README.md` with the head SHA of step 8 (GitHub has this commit, so `uv` can fetch it) → `uv lock`, then `uv run --frozen airedale --help` → expect a lock file, and help text that lists `--min-score`. If `uv lock` fails because a dependency is a pre-release, add `[tool.uv] prerelease = "allow"` with its comment to the README recipe, commit, run step 7 again, push, read the new head SHA, and run this step again with the new SHA. Write the result in 1 line of the PR description, with the SHA that passed ("Recipe check: `uv lock` and `uv run --frozen airedale --help` passed at <SHA>"); that SHA must be the PR head.
   Proves: the recipe `pyproject.toml` resolves with `uv lock` on the pushed PR head, and `uv run --frozen airedale --help` works.

10. **End to end, the installed CLI gives the documented exit codes (about 10 minutes)** — in the recipe directory of step 9, write a minimal `experiment.toml` (the content of `write_experiment_toml` in `tests/test_cli.py:21-35`) → run `uv run --frozen airedale experiment.toml --dry-run --min-score 0.8; echo $?`, `uv run --frozen airedale experiment.toml --dry-run --min-score 1.5; echo $?`, and `uv run --frozen airedale experiment.toml --dry-run --min-score nan; echo $?` → expect `0`, then `2` with an argparse error that names `--min-score`, then `2`; write the 3 results and the SHA in the PR description.
   Proves: the console script installed from the pushed head uses the new flag rules from end to end.

## Safe stop and recovery

**What must stay true.** After each step, `uv run pytest` passes, and the step has its own commit, so the branch is always in a working state. `main` does not change. The PR stays a draft until the Reviewer reports it ready.

**When to stop.** Stop and send the issue back to design if one of these facts appears, because each one changes the behavior or the risk of the approved design:
- a SIGINT test is flaky on a CI Python version (for example, the handler does not run before `signal.raise_signal` returns);
- the Windows CI job fails because of the new signal or process code (the design then needs a decision: a fix for Windows, or a documented platform limit);
- the existing `test_terminate_does_not_hang_on_flooding_child` needs a change to pass;
- `asyncio.gather` with the `finally` block changes the `--fail-fast` error that the CLI prints.

**How to resume.** Read the last commit subject on the branch (`jj log`), and start at the next step. The test class names in each step show which state is reached.

**Last reversible point.** All steps are reversible until the merge: the change is a draft PR, with no live system and no data migration. `jj abandon` or a new commit can undo any step.

**Forward recovery.** N/A — nothing is deployed and no step is irreversible; a defect found after merge is fixed by a new PR.
