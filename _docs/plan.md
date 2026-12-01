# Plan — revision 2

### Changes from revision 1
- Pi cancel test: the test now starts `runner._run_agent(...)` first, waits for the fake pi record, and only then arms the deadline. In revision 1 the test waited for the record before the run started, but only the running fake pi writes that record, so the wait could never end.
- Pi process check: `assert not _pid_alive(pid)` with the existing helper (`tests/test_harness_pi.py:2828-2846`) replaces `os.kill(pid, 0)`. On Windows, `os.kill(pid, 0)` ends a live process. This plan check replaces the `os.kill` wording of the same design criterion; the intent ("the fake pi process is gone") does not change.
- The "no raw text" timeout test moves into `tests/test_experiment_errors.py`, next to `everything_that_ddtrace_has`. Reason: no test module in this repo imports another test module, and `tests/` is not a package.
- The outside-cancel test now checks the experiment spans for the `RunTimeoutError` type, not a spy on `__init__`. Reason: this is simpler and reads the same data as the other tests.
- Review comments on the draft PR: see "Open review comments on the draft PR" below. The design decisions do not change.

**Document tier:** Small. This is the same tier as the approved `_docs/design.md`: 4 source files, tests and documentation, no new dependency and no engine code change. The contract for Medium and Large documents does not apply.

**Base:** `main` at `70deee5`. The work goes on the branch of draft PR [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78), and `_docs/design.md` is already on that branch.

## Brief

- **Outcome:** this plan implements the approved design (`_docs/design.md`, revision 1) in 6 steps. Each step is 1 commit with its own tests. Every acceptance criterion of the design maps to 1 named test and 1 command (see "Acceptance criteria map").
- **First action:** step 1 adds `timeout_seconds` to `src/airedale/config/experiment.py` and its tests. Run it with `uv run pytest tests/test_config_experiment.py -k timeout`.
- **Main risk:** cancel behavior differs between Python versions. Step 6 runs the new timeout tests on Python 3.11 and 3.14 to control this risk.

## Goal

Add an optional wall-clock limit for each agent run (`timeout_seconds` in TOML, `--run-timeout SECONDS` on the CLI). Stop a run when its limit expires, report it as a safe `RunTimeoutError` task error, and count the timeouts in all repetitions. The design is `_docs/design.md`, revision 1, and it is approved.

## Approach

The plan follows the 5 decisions of the approved design. It does not change them:

1. **Marker:** `RunTimeoutError(ExperimentTaskError)` with the fixed text `run timed out: limit <n>s, runner elapsed <n.n>s`. The error is raised outside an `except` block and does not go through `safe_error`.
2. **Count:** each cell keeps 2 counters (`run_attempts`, `timeouts`), and the summary prints a separate timeout block.
3. **Values:** no limit when the key is unset. A valid value is finite and greater than 0, and a boolean is not valid. `--run-timeout` wins over the scenario value, which wins over `[defaults]`.
4. **Cleanup:** cleanup runs after the limit, and there is no outer cap. The engine code does not change, and each of the 3 engines gets a cancel test.
5. **Classification:** `Timeout.expired()` decides whether the run timed out. `except Exception` lets an outside `CancelledError` propagate.

**Clarification of design constraint 2 (no raw text).** Constraint 2 covers what this change owns: the `RunTimeoutError` text, the experiment task error that ddtrace records (row, span tags, status, `--fail-fast` error), the progress lines and the summary. It does not cover the child spans that a runner makes before the cancel reaches `experiment_task`. Examples are the `@agent` span of `DecoratorSpanAgentRunner` and the native ddtrace Claude spans. These spans can still record a cleanup error, and this is the known limit in `AGENTS.md:722` ("Not covered"). The "no raw text" test uses a fake runner with no child spans. So it proves the experiment task-error path only, and it proves nothing about child spans. It does not change a decision. Step 5 adds 1 sentence about it to `AGENTS.md`.

**Open review comments on the draft PR.** There are 3 comments, and each one has an action:
- [Child spans can still record a cleanup error](https://github.com/DataDog/airedale/pull/78#discussion_r4752521529): the clarification above answers it, and step 5 adds the `AGENTS.md` sentence. The Implementer replies on the thread with the commit of step 5.
- [Use `_pid_alive`, not `os.kill(pid, 0)`](https://github.com/DataDog/airedale/pull/78#discussion_r4752732148): fixed in step 5 and in the Pi test of the "Tests" section. The Implementer replies on the thread with the commit of step 5.
- [The PR has only the design and plan, so it does not deliver the timeout yet](https://github.com/DataDog/airedale/pull/78#discussion_r4752732079): this is expected at this stage. Steps 1 to 5 add the implementation to the same PR, and the workflow step "Remove the design and plan files" removes `_docs/`. The Implementer replies on the thread with the head SHA after step 5. No plan change is necessary.

Rejected alternatives (the design gives the full reasons):
- **A `timed_out` field in the row output:** rejected, because ddtrace sets `output=None` when a task raises.
- **A count from `result["runs"]` rows:** rejected, because it depends on the internal `error.type` format of ddtrace.
- **An outer cap on cleanup:** rejected, because it would leave a subprocess with no owner.
- **An explicit Codex `turn.interrupt()`:** rejected, because a stuck process can also block that request.

## Steps

Each step is 1 commit. Use `jj commit -m "<subject>" -m "<body>"`, as `AGENTS.md` section 8 says. Run the command of the step before the commit.

### Step 1: configuration key

Commit subject: `feat(config): add timeout_seconds for each agent run`

- `src/airedale/config/experiment.py:155` (`ScenarioConfig`): add the field `timeout_seconds: float | None = None` after `harness`.
- `src/airedale/config/experiment.py:252` and `:263`: add `"timeout_seconds"` to `_SCENARIO_KEYS` and to `_DEFAULTS_KEYS`.
- New helper next to `_parse_scenario` (`:482`): `_parse_timeout_seconds(value: object, where: str) -> float`. It raises `ConfigError(f"{where} timeout_seconds must be a finite number greater than 0")` for a `bool`, for a value that is not an `int` or a `float`, and for a value that is `<= 0`, `inf` or `nan`. Otherwise it returns `float(value)`.
- `load_experiment` (after `:609`, where `defaults.setdefault` is called): when `"timeout_seconds" in defaults`, validate it with `where="[defaults]"`.
- `_parse_scenario` (`:482-545`): read the value with an `in` test (`config["timeout_seconds"] if "timeout_seconds" in config else defaults.get("timeout_seconds")`), not with `or`. Validate a scenario value with `where=f"Scenario '{name}'"`, and pass it to `ScenarioConfig(...)` (`:532`).
- Tests: a new class `TestTimeoutSeconds` in `tests/test_config_experiment.py` (it uses `write_toml` and `MINIMAL`, `:25-41`).

Command: `uv run pytest tests/test_config_experiment.py -k TestTimeoutSeconds`

### Step 2: CLI flag

Commit subject: `feat(cli): add --run-timeout to override timeout_seconds`

- `src/airedale/cli.py`: add the type function `_positive_seconds(text: str) -> float`. It raises `argparse.ArgumentTypeError("must be a finite number greater than 0")` for a value that is not a number, `<= 0`, `inf` or `nan`.
- `src/airedale/cli.py:94-99`: after `--fail-fast`, add `parser.add_argument("--run-timeout", type=_positive_seconds, default=None, metavar="SECONDS", help="wall-clock limit for each agent run, in seconds; overrides timeout_seconds in the config")`.
- `src/airedale/cli.py:132-146`: pass `run_timeout=args.run_timeout` to `run_experiments`.
- `src/airedale/experiment.py:69-83`: add the parameter `run_timeout: float | None = None`. In this step, the parameter is accepted and not used yet, so the CLI test can pass.
- Tests: add to `TestBuildArgParser` in `tests/test_cli.py:43`, and add a new test function for `main`.

Command: `uv run pytest tests/test_cli.py -k run_timeout`

### Step 3: deadline, error and counters

Commit subject: `feat(experiment): stop an agent run at its wall-clock limit`

- `src/airedale/experiment.py:47-54` (after `ExperimentTaskError`): add `class RunTimeoutError(ExperimentTaskError)` with `__init__(self, limit: float, elapsed: float)`. It calls `super().__init__(f"run timed out: limit {limit:g}s, runner elapsed {elapsed:.1f}s")` and keeps `self.limit` and `self.elapsed`.
- Add a function `_effective_timeout(scenario: ScenarioConfig, run_timeout: float | None) -> float | None` that returns `run_timeout if run_timeout is not None else scenario.timeout_seconds`.
- Add a dataclass `_CellStats` with the fields `run_attempts: int = 0` and `timeouts: int = 0`.
- `run_experiments` (`:155-167`, `_bounded`): pass `timeout_seconds=_effective_timeout(cell[1], run_timeout)` to `_run_cell`.
- `_run_cell` (`:192`): add the parameter `timeout_seconds: float | None = None`, and create `stats = _CellStats()`.
- `_task_body` (`:221-234`): put the deadline code of design decision 5 around `runner.run(...)` only:
  - `started = time.monotonic()` before the `try`.
  - `async with asyncio.timeout(timeout_seconds) as deadline:` around the runner call.
  - `except Exception:` re-raises when `not deadline.expired()`.
  - After the `try` block and outside the handler: if `deadline.expired()`, compute `elapsed`, add 1 to `stats.timeouts`, send the progress line `timed out after <limit>s (runner elapsed <n>s): <model> / <scenario> / <task>`, and raise `RunTimeoutError(timeout_seconds, elapsed)`.
  - Keep `_annotate_experiment_usage` after the workspace block, as today.
- `experiment_task` (`:236-246`): add 1 to `stats.run_attempts` as the first line. Replace `safe = safe_error(caught, ExperimentTaskError)` with `safe = caught if isinstance(caught, RunTimeoutError) else safe_error(caught, ExperimentTaskError)`.
- `ExperimentRunSummary` (`:58-66`): add `run_attempts: int = 0`, `timeouts: int = 0` and `timeout_seconds: float | None = None`, and fill them in the `return` of `_run_cell` (`:299-306`).
- Add `import time` to the imports (`:19-24`).
- `tests/conftest.py:308` (`run_cell` fixture): add the keyword parameters `runs: int = 1` and `timeout_seconds: float | None = None`, and pass them to `_run_cell`. Existing callers do not change.
- Tests: the new file `tests/test_experiment_timeout.py`, with the license header of `AGENTS.md` (year 2026). It defines its own small runners (a stuck runner, a passing runner). It does not import from another test module. The only exception is the "no raw text" test, which goes into `tests/test_experiment_errors.py` (see "Tests"). Each test sets `ddtrace_experiment.max_retries = 0` (design constraint 6). Each test that can hang is bounded with `asyncio.wait_for(..., timeout=20)`, so a regression fails and does not hang.

Command: `uv run pytest tests/test_experiment_timeout.py tests/test_experiment_errors.py`

### Step 4: summary and dry run

Commit subject: `feat(summary): report timed-out runs for all repetitions`

- `src/airedale/summary.py:22-33` (`ExperimentSummary`): add `run_attempts: int = 0`, `timeouts: int = 0` and `timeout_seconds: float | None = None`.
- `src/airedale/summary.py` `print_summary` (`:114-165`): after the TOTAL row and before the closing `sep` line, when the total of `timeouts` is more than 0, print the block of design decision 2:
  - the header line `  TIMEOUTS - runs stopped by the run timeout (all repetitions)`,
  - 1 line for each cell with `timeouts > 0`: `  <model> | <scenario> | <task>: <timeouts> of <run_attempts> runs (limit <n>s)`,
  - the total line `  TOTAL: <timeouts> of <run_attempts> runs`. Its total of `run_attempts` counts all cells.
- `src/airedale/experiment.py:374-389` (`_to_experiment_summaries`): copy the 3 new fields.
- `src/airedale/experiment.py:392-397` (`_print_matrix`): it gets the effective limit for each cell. Change its argument to the list of `(model, scenario, task)` and add a `run_timeout` parameter, then call `_effective_timeout`. Add ` [timeout=<n>s]` after the harness tag when the limit is not `None`. Update the call at `:102`.
- Tests: add a class `TestTimeoutSummary` to `tests/test_experiment_timeout.py`, and add the dry-run tests to `tests/test_cli.py` (`TestMainDryRun`, `:137`).

Command: `uv run pytest tests/test_experiment_timeout.py tests/test_cli.py`

### Step 5: engine cancel tests and documentation

Commit subject: `test(harness): cover cancel at the run deadline for each engine`

- `tests/test_harness_claude.py`: add a class `TestClaudeDeadlineCancel`. It uses a subclass of `_FakeTransport` (`:238`) whose `write` answers `initialize` and then never puts `_END`. The subclass counts the calls to `close()` (`:277`). It also covers the client path and the `query()` path (`_claude_runner`, `:287`, `path=1` and `path=2`).
- `tests/test_harness_codex.py`: add a class `TestCodexDeadlineCancel`. It uses a fake `codex_factory` (the `CodexRunner` argument, `src/airedale/harness/codex.py:117`). The factory returns an async context manager that counts `__aexit__`. `thread_start` returns a thread whose `run` waits on an `asyncio.Event` that is never set.
- `tests/test_harness_pi.py:2182` (the `FAKE_PI` script): add `"pid": os.getpid()` to the JSON record. The fake pi writes this record before it hangs (`:2181-2187`, then `:2213`). Add a test to `TestProcessLifecycle` (`:2849`) next to `test_cancellation_stops_pi_and_removes_agent_dir` (`:2886`). Use `_pid_alive` (`:2828-2846`) for the process check, never `os.kill(pid, 0)`.
- Documentation (in the same commit, because the tests prove the cleanup times that the documents state):
  - `README.md:256` and `:272`: add a `timeout_seconds` row to each table. The type is `number` and the text is: `Wall-clock limit for each agent run, in seconds (> 0). Unset = no limit.`
  - `README.md:554` and `AGENTS.md:655`: add the line `--run-timeout SECONDS    wall-clock limit for each agent run; overrides timeout_seconds`.
  - `AGENTS.md:209`: add `timeout_seconds` to the list of `[defaults]` keys.
  - `AGENTS.md:722`: add 1 sentence. `RunTimeoutError` has a fixed text with numbers only and is not wrapped, and its `error.type` is `airedale.experiment.RunTimeoutError`. Child spans of the runner can still record a cleanup error (the existing "Not covered" limit).
  - `README.md`, near the CLI block: add 1 paragraph that says a slot can stay busy for the limit plus the cleanup time of the engine (about 3 s for Codex, 12 s for Pi, 20 s for Claude), and that a second Ctrl+C force-quits.

Command: `uv run pytest tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py -k "deadline or Deadline"`

### Step 6: full checks

No commit. If a check fails, fix it in the commit of the step that caused the failure (`jj squash --into <change>`).

Commands (all must pass):

```
uv run ruff format --check .
uv run ruff check --no-fix .
uv run pyright
uv run pytest
uv run --python 3.11 pytest tests/test_experiment_timeout.py tests/test_experiment_errors.py tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py -k "timeout or deadline or Deadline or Timeout or cleanup_error"
uv run --python 3.14 pytest tests/test_experiment_timeout.py tests/test_experiment_errors.py tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py -k "timeout or deadline or Deadline or Timeout or cleanup_error"
```

After the review, the workflow step "Remove the design and plan files" removes `_docs/design.md` and `_docs/plan.md` from the PR branch.

## Tests

The test names are the names to use. Tags (in square brackets) say what kind of check it is, with the same meaning as in the design:
- `[unit]`: in-process fakes only.
- `[integration]`: real library code end to end, which is the real ddtrace `Experiment.run` on the `ddtrace_experiment` fake service, or a real subprocess (the fake pi script).
- `[docs]`: a review check of the documentation.
- `[ci]`: a command that must pass.

<details>
<summary>Test bodies, short form</summary>

`tests/test_config_experiment.py`, class `TestTimeoutSeconds`:
- `test_absent_is_none`: with `MINIMAL`, the field is `None`.
- `test_defaults_value_applies`: `[defaults] timeout_seconds = 600` gives `600.0` for the scenario.
- `test_scenario_value_wins_over_defaults`: defaults `600` and scenario `30` give `30.0`.
- `test_int_and_float_accepted`: parametrized `600` and `0.5`.
- `test_invalid_value_in_defaults_is_rejected`: parametrized `0`, `-1`, `true`, `"600"`, `inf`, `nan`. It expects `ConfigError` and the text `[defaults] timeout_seconds`.
- `test_invalid_value_in_scenario_is_rejected`: the same values, with the text `Scenario 'default' timeout_seconds`.

`tests/test_cli.py`:
- `TestBuildArgParser.test_run_timeout_flag`: `--run-timeout 30` gives `30.0`.
- `TestBuildArgParser.test_run_timeout_default_none`.
- `TestBuildArgParser.test_run_timeout_invalid_exits_2`: parametrized `0`, `-1`, `abc`, `inf`, `nan`, with `pytest.raises(SystemExit)` and code `2`.
- `test_main_passes_run_timeout`: monkeypatch `airedale.experiment.run_experiments` with an async fake that records its keyword arguments, then call `main([...,"--run-timeout","30"])` and assert `run_timeout == 30.0`.
- `TestMainDryRun.test_dry_run_shows_timeout_tag`: the config sets `timeout_seconds = 600` on 1 scenario, and the output has `[timeout=600s]` on that line only.
- `TestMainDryRun.test_dry_run_cli_timeout_overrides`: with `--run-timeout 5`, every line has `[timeout=5s]`.

`tests/test_experiment_timeout.py` (`[integration]` unless marked):
- `test_effective_timeout_precedence` `[unit]`: CLI value, else scenario value, else `None`.
- `test_deadline_cancels_a_stuck_run`: the runner waits on an `asyncio.Event` and sets a `finally` flag. Limit 0.2 s. Assertions: `row["output"] is None`; `row["error"]["type"] == "airedale.experiment.RunTimeoutError"`; `re.fullmatch(r"run timed out: limit 0\.2s, runner elapsed \d+\.\ds", row["error"]["message"])`; the flag is set; `summary.timeouts == 1`; `summary.run_attempts == 1`.
- `test_fast_run_is_not_stopped`: a passing runner (local to the file, the same as `PassingRunner` in `tests/test_experiment_errors.py:45`), limit 5 s. Assertions: no error and `timeouts == 0`.
- `test_no_limit_runs_normally`: the passing runner, no limit. Assertions: no error and `timeouts == 0`.
- `test_timeout_in_a_later_repetition_is_counted`: `runs=3`. The runner factory counts the attempts, and attempt 2 waits forever. Assertions: `ddtrace_experiment.spans` has 3 experiment spans (1 for each run); `span.get_tag("error.type")` of span 2 is `airedale.experiment.RunTimeoutError`; spans 1 and 3 have no `error.type`; `timeouts == 1`; `run_attempts == 3`.
- `test_run_continues_after_timeout_without_fail_fast`: `fail_fast=False`. `_run_cell` returns a summary and does not raise.
- `test_fail_fast_stops_on_timeout`: `fail_fast=True`. `pytest.raises(Exception)`, and `str(error)` has `run timed out: limit 0.2s`.
- `test_inner_timeout_error_is_not_a_run_timeout`: the runner raises `TimeoutError` at once, and the limit is 5 s. Assertions: `error.type` ends with `ExperimentTaskError`; the message matches `TimeoutError at \S+:\d+`; `timeouts == 0`.
- `test_outside_cancel_stays_a_cancel`: start `_run_cell` as a task with a stuck runner and a 5 s limit, cancel it after 0.1 s, then `pytest.raises(asyncio.CancelledError)`. No span in `ddtrace_experiment.spans` has `error.type` equal to `airedale.experiment.RunTimeoutError`.
- `test_swallowed_cancel_is_still_a_timeout`: the runner catches `CancelledError` and returns a `HarnessResult`. Assertion: the row has the `RunTimeoutError` type.
- `test_cleanup_error_text_does_not_reach_ddtrace`: **in `tests/test_experiment_errors.py`**, not in the new file, so that it uses `TASK_MARKER`, `experiment_summary_record` and `everything_that_ddtrace_has` (`:29`, `:66-90`) with no import between test modules. Use `run_cell(..., timeout_seconds=0.2)`, and set `ddtrace_experiment.max_retries = 0`. The runner raises `ValueError(marker)` in its `except CancelledError` (with `marker = TASK_MARKER` in a variable, as the module docstring requires). Assertions: the row has the `RunTimeoutError` type, the summary record exists, and `TASK_MARKER` is not in `everything_that_ddtrace_has(...)`. The test docstring states the limit: the runner has no child spans.
- `test_progress_line_on_timeout` `[unit]`: a `ProgressReporter` spy receives the `timed out after 0.2s` line, and the line has no marker.
- `TestTimeoutSummary.test_block_printed_only_with_timeouts` `[unit]`: use `capsys` with `ExperimentSummary(timeouts=0)`, and expect no `TIMEOUTS` text.
- `TestTimeoutSummary.test_block_lines` `[unit]`: 2 cells (1 of 3 and 0 of 3). The output has the header, only the line of the first cell with `1 of 3 runs (limit 600s)`, and `TOTAL: 1 of 6 runs`.

Engine tests:
- `TestClaudeDeadlineCancel.test_client_path_closes_transport_at_deadline` `[unit]`: `pytest.raises(TimeoutError)` around `async with asyncio.timeout(0.2): await runner.run(...)`. Assertions: `transport.close_calls == 1`, and no `claude-run-*.log` file in `AIREDALE_OUTPUT_DIR`.
- `TestClaudeDeadlineCancel.test_query_path_closes_stream_at_deadline` `[unit]`: the same with `path=1`.
- `TestCodexDeadlineCancel.test_deadline_exits_codex_context` `[unit]`: `pytest.raises(TimeoutError)` and `exit_calls == 1`.
- `TestProcessLifecycle.test_deadline_stops_pi_and_removes_agent_dir` `[integration]`: `FAKE_PI_HANG=1` and `PI_TERMINATE_GRACE_SECONDS = 0.5`. The order is important: only the running fake pi writes the record, so the run must start before the test waits for the record. The deadline is a real `asyncio.timeout`, created with no limit and armed after the record exists:

  ```python
  async def scenario():
      deadline = asyncio.timeout(None)

      async def run():
          async with deadline:
              await runner._run_agent(model=MODEL, system_prompt="S", user_prompt="Q", trace_headers={}, progress=None)

      task = asyncio.create_task(run())  # 1. start the run
      for _ in range(100):  # 2. wait until the fake pi wrote its record
          await asyncio.sleep(0.05)
          if record.exists():
              break
      assert record.exists()
      deadline.reschedule(asyncio.get_running_loop().time() + 0.5)  # 3. arm the deadline
      with pytest.raises(TimeoutError):
          await task

  asyncio.run(asyncio.wait_for(scenario(), timeout=20))
  seen = json.loads(record.read_text())
  assert not Path(seen["agent_dir"]).exists()
  assert not _pid_alive(seen["pid"])  # never os.kill(pid, 0): on Windows it ends the process
  ```

</details>

## Acceptance criteria map

Each row is 1 acceptance criterion from `_docs/design.md`, in the same order. "Command" is the command that runs the check.

| Design criterion | Check | Command |
|---|---|---|
| `[unit]` absent gives `None` | `TestTimeoutSeconds::test_absent_is_none` | `uv run pytest tests/test_config_experiment.py -k TestTimeoutSeconds` |
| `[unit]` defaults apply, scenario wins, int and float | `test_defaults_value_applies`, `test_scenario_value_wins_over_defaults`, `test_int_and_float_accepted` | same |
| `[unit]` invalid values rejected with place and key | `test_invalid_value_in_defaults_is_rejected`, `test_invalid_value_in_scenario_is_rejected` | same |
| `[unit]` `--run-timeout` parse, default, invalid exits 2 | `TestBuildArgParser::test_run_timeout_flag`, `test_run_timeout_default_none`, `test_run_timeout_invalid_exits_2` | `uv run pytest tests/test_cli.py -k run_timeout` |
| `[unit]` `main` passes `run_timeout` | `test_main_passes_run_timeout` | same |
| `[unit]` effective limit precedence | `test_effective_timeout_precedence` | `uv run pytest tests/test_experiment_timeout.py -k precedence` |
| `[unit]` dry run shows `[timeout=<n>s]` | `TestMainDryRun::test_dry_run_shows_timeout_tag`, `test_dry_run_cli_timeout_overrides` | `uv run pytest tests/test_cli.py -k dry_run` |
| `[integration]` trigger | `test_deadline_cancels_a_stuck_run` | `uv run pytest tests/test_experiment_timeout.py` |
| `[integration]` no trigger | `test_fast_run_is_not_stopped` | same |
| `[integration]` no limit | `test_no_limit_runs_normally` and `TestTimeoutSummary::test_block_printed_only_with_timeouts` | same |
| `[integration]` later repetition | `test_timeout_in_a_later_repetition_is_counted` and `TestTimeoutSummary::test_block_lines` | same |
| `[integration]` continue on timeout | `test_run_continues_after_timeout_without_fail_fast` | same |
| `[integration]` fail-fast | `test_fail_fast_stops_on_timeout` | same |
| `[integration]` inner timeout | `test_inner_timeout_error_is_not_a_run_timeout` | same |
| `[integration]` outside cancel | `test_outside_cancel_stays_a_cancel` | same |
| `[integration]` swallowed cancel | `test_swallowed_cancel_is_still_a_timeout` | same |
| `[integration]` no raw text (task-error path, see the clarification of constraint 2) | `tests/test_experiment_errors.py::test_cleanup_error_text_does_not_reach_ddtrace`, `test_progress_line_on_timeout` | `uv run pytest tests/test_experiment_errors.py tests/test_experiment_timeout.py -k "cleanup_error or progress_line"` |
| `[unit]` summary block only with timeouts | `TestTimeoutSummary::test_block_printed_only_with_timeouts`, `test_block_lines` | `uv run pytest tests/test_experiment_timeout.py -k TestTimeoutSummary` |
| `[unit]` Claude cancel | `TestClaudeDeadlineCancel::test_client_path_closes_transport_at_deadline`, `test_query_path_closes_stream_at_deadline` | `uv run pytest tests/test_harness_claude.py -k Deadline` |
| `[unit]` Codex cancel | `TestCodexDeadlineCancel::test_deadline_exits_codex_context` | `uv run pytest tests/test_harness_codex.py -k Deadline` |
| `[integration]` Pi cancel (the process check uses `_pid_alive`) | `TestProcessLifecycle::test_deadline_stops_pi_and_removes_agent_dir` | `uv run pytest tests/test_harness_pi.py -k deadline` |
| `[docs]` README and `AGENTS.md` | Reviewer reads the step 5 documentation list | `rg -n "timeout_seconds\|--run-timeout\|RunTimeoutError" README.md AGENTS.md` |
| `[ci]` ruff, pyright, pytest | Step 6 commands | the step 6 block |
| `[ci]` existing tests pass with no changed expected values | `uv run pytest`, plus the reviewer checks that the diff changes no existing assertion | `jj diff --from main -- tests/ \| rg '^-\s+assert'` prints nothing |

Design review requirements map to the same checks: the error is raised outside a handler (`test_cleanup_error_text_does_not_reach_ddtrace` and code review of `_task_body`). Other errors still go through `safe_error` (the existing `tests/test_experiment_errors.py`). The deadline wraps only `runner.run()` (code review). Python 3.11 and 3.14 (step 6). `max_retries = 0` (code review of `tests/test_experiment_timeout.py`). Pi test time is 10 s or less (`uv run pytest tests/test_harness_pi.py -k deadline --durations=5`).

## Risks

| Risk | Step that reduces it |
|---|---|
| Cancel behavior differs between Python 3.11 and 3.14 | Step 6 runs the timeout tests on both versions |
| A timeout test hangs the suite | Step 3 and step 5 tests are bounded with `asyncio.wait_for(..., 20)` |
| The `run_cell` fixture default (`max_retries = 1`) retries a timeout | Step 3: each timeout test sets `max_retries = 0` |
| A change to `_print_matrix` breaks existing dry-run output | Step 4 adds the tag only when a limit is set, and the existing `TestMainDryRun` tests must pass unchanged |
| The "no raw text" test is read as a guarantee for child spans | The clarification of constraint 2, the test docstring, and the `AGENTS.md` sentence in step 5 state the limit |
| A timed-out cell is not counted when workspace teardown fails | Step 3 adds 1 to `timeouts` in `_task_body` before it raises (design decision 2) |

## Out of scope

- Summaries of finished cells on Ctrl+C.
- Correct `Runs`, token and latency columns for all repetitions ([DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39)).
- Local JSON records for each run ([DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36)) and CI exit codes ([DataDog/airedale#44](https://github.com/DataDog/airedale/issues/44)).
- A limit for workspace setup or the judge.
- Stopping the child processes of the Codex app-server.
- Removing raw text from runner child spans (the existing "Not covered" limit).
