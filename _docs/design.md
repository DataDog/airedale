# Design — revision 1

**Document tier:** Small. Reason: the change touches 4 source files (`config/experiment.py`, `cli.py`, `experiment.py`, `summary.py`), plus tests and documentation. It adds no dependency and changes no engine code. The tier contract for Medium and Large documents does not apply.

**Tracks:** [DataDog/airedale#33](https://github.com/DataDog/airedale/issues/33). Code facts are from `main` at `70deee5`, `ddtrace==4.17.2`, `openai-codex==0.171.0` and `claude-agent-sdk==0.2.187` (the versions in `uv.lock`).

## Brief

- **Outcome:** each agent run gets an optional wall-clock limit (`timeout_seconds` in TOML, `--run-timeout SECONDS` on the CLI). When the limit expires, Airedale cancels the run, the engine stops its subprocess, LLM Observability records a task error of type `RunTimeoutError` with a fixed safe text, and the next repetition starts (unless `--fail-fast` is set). The summary prints a timeout count for all repetitions.
- **First action for the implementer:** add `timeout_seconds` to the config loader (`src/airedale/config/experiment.py:252-271`, `:482-536`) with its tests. That step has no dependency on the other steps.
- **Main risk:** engine cleanup runs **after** the limit. A slot can stay busy for the limit plus the cleanup time of the engine (about 3 s for Codex, about 12 s for Pi, about 20 s for Claude). This design accepts that time and reports it, because a hard stop on cleanup would leave a subprocess half-closed.

## Decisions

Each decision has one selected choice and its reasons. No decision is open.

### 1. Where the timeout marker and the runner elapsed time go

**Selected:** the deadline code raises a new error `RunTimeoutError` (a subclass of `ExperimentTaskError`, so also a `RuntimeError`). Its message is a fixed text with numbers only: `run timed out: limit 600s, runner elapsed 612.4s`. `experiment_task` raises this error **as it is** (it does not go through `safe_error`). The local summary gets the count from a counter in the cell, not from the LLM Observability row.

Reasons:
- `ddtrace 4.17.2` sets `output=None` when the task raises (`ddtrace/llmobs/_experiment.py`, `_process_record`: `output_data = None` stays when the task raises). So a `timed_out` field in the row output is not possible on the task-error path.
- Returning a normal output with `timed_out: true` is rejected: ddtrace would not mark the row as an error, the experiment status would be `completed`, and `--fail-fast` would not stop (`_check_task_result_error` reads only `error.message`).
- The error type is visible in LLM Observability: ddtrace writes `error.type` as `<module>.<name>`, so the span shows `airedale.experiment.RunTimeoutError` (this format is documented in `AGENTS.md:722`).
- The message is safe: it holds only the configured limit and a time from `time.monotonic()`. No runner, provider or model text is in it. So it does not need `safe_error`, and `safe_error` would replace it with `RunTimeoutError at experiment.py:NNN`, which loses the limit and the elapsed time.
- `RunTimeoutError` is **not** a subclass of the built-in `TimeoutError`. Reason: an outer `asyncio.wait_for` or `asyncio.timeout` (for example in a caller script) must not take it for its own expiry.
- The error is raised outside any `except` block, so it has no `__cause__` and no `__context__`. The raw chain of the cancelled runner does not reach `error.stack` (the same rule as `safe_error`, `AGENTS.md:722`).

### 2. How the summary counts timeouts in all repetitions

**Selected:** each cell keeps 2 counters, `run_attempts` and `timeouts`. `experiment_task` adds 1 to `run_attempts` on each call. The deadline code adds 1 to `timeouts` when the deadline expired, before it raises. `ExperimentRunSummary` and `ExperimentSummary` carry both counters. `print_summary` prints a timeout block after the table only when the total of `timeouts` is more than 0.

Reasons:
- Verified result shape: `Experiment._build_result` returns `"rows": run_results[0].rows` (first repetition only) and `"runs": run_results` (all repetitions) (`ddtrace/llmobs/_experiment.py:2650-2655`). `src/airedale/experiment.py:305` reads `rows`, so a count from `rows` misses repetitions 2 and later.
- A count from `result["runs"]` rows is rejected: it must match the `error.type` string that ddtrace builds, and that format is internal to ddtrace. The counters count each repetition at the place where the timeout happens, so they do not depend on the row format.
- The counter for timeouts is updated in the deadline code, not in `experiment_task`. Reason: if workspace teardown raises a different error after the timeout, the run is still counted.
- Repetitions of one cell run in sequence (`experiment.run(jobs=1, ...)`, `experiment.py:295`), so the counters need no lock.
- A separate block, not a new table column, is selected. Reason: the `Runs` column counts only the first repetition today ([DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39)). A `Timeouts` column next to it could show `Runs 1, Timeouts 3`. The block prints `<timeouts> of <run_attempts> runs`, so it is correct now and stays correct when that issue is fixed.

Block format (printed after the table, only when there is at least 1 timeout):

```
  TIMEOUTS - runs stopped by the run timeout (all repetitions)
  anthropic/claude-sonnet-4-6 | baseline | say-hi: 1 of 3 runs (limit 600s)
  TOTAL: 1 of 3 runs
```

### 3. Default value, valid values and precedence

**Selected:**
- **Absent:** `timeout_seconds` absent everywhere means no limit (`None`). No numeric default.
- **Valid values:** a TOML integer or float that is finite and greater than 0. A boolean, a string, `0`, a negative number, `inf` and `nan` raise `ConfigError` (exit code 2).
- **Precedence:** `--run-timeout` > `[scenarios.<name>].timeout_seconds` > `[defaults].timeout_seconds` > no limit. `--run-timeout` applies to every selected scenario.
- **CLI validation:** `--run-timeout` uses an `argparse` type function with the same rules (finite, greater than 0). An invalid value is an `argparse` error (exit code 2).

Reasons:
- No default keeps the behavior of existing configs the same. The issue gives `600` only as an example, and no data shows a correct value for all tasks.
- `0` and `inf` are rejected because "no limit" already has one form (the key is absent). One form is easier to read and to test.
- A boolean is rejected explicitly because Python's `bool` is a subclass of `int`, so `timeout_seconds = true` would otherwise be read as 1 second.
- The scenario value wins over `[defaults]`, which is the same rule as the other scenario keys (`_parse_scenario`, `config/experiment.py:482-536`). The key is read with an `in` test, not with `or`, so that the value from the scenario is never replaced by the default.
- The CLI wins over the file, which is the same rule as `--runs` and `--judge-model` (`experiment.py:108-109`).
- There is no CLI value to remove a limit that the file sets. Reason: no use case is known; the user can remove the key from the file.

### 4. Cleanup time after the cancel, and the behavior of each engine

**Selected:** the limit bounds the work of the agent. The cleanup of the engine runs after the cancel and can make the total time longer than the limit. Airedale adds **no** outer limit on cleanup. The reported `runner elapsed` time includes the cleanup. No engine code changes; each engine gets a test that a deadline cancel stops it.

Reasons:
- `asyncio.timeout()` cancels the task one time. The `finally` blocks of the runner then run with no pending cancel, so their `await` calls complete. The `async with asyncio.timeout(...)` block exits only after the runner coroutine has finished its cleanup.
- An outer limit on cleanup is rejected: it can only abandon the cleanup coroutine, which leaves the subprocess running with no owner. That is the leak that this work must prevent. The Claude SDK makes the same choice (`claude_agent_sdk/_internal/query.py`, `close` docstring: bounding it "would only abandon a wedged transport half-closed").
- Each engine already bounds its own cleanup (verified in source):

| Engine | Cleanup on cancel | Worst case after the limit | Source |
|---|---|---|---|
| Codex | `async with self._codex_factory(config)` exits; `AsyncCodex.__aexit__` calls `close()`: close stdin, `terminate()`, `wait(timeout=2)`, `kill()` on failure, join 2 threads for 0.5 s each | about 3 s | `src/airedale/harness/codex.py:161`; `openai_codex/api.py:326`, `openai_codex/client.py:283-299` |
| Pi | `_finish_cleanup` runs `_cleanup_process` to the end and keeps the cancel: SIGTERM to the process group, wait 5 s, SIGKILL, wait 5 s, stderr drain 2 s | about 12 s | `src/airedale/harness/pi.py:232`, `:235`, `:952`, `:958-997`, `:1376-1399` |
| Claude | `finally: await client.disconnect()` (or `aclose()` of the stream); the SDK transport `close()` is shielded: 5 s for the write lock, 5 s graceful wait after stdin EOF, `terminate()` and 5 s, `kill()` and 5 s | about 20 s, plus a few seconds for each in-process MCP server | `src/airedale/harness/claude.py:223-227`, `:245-247`; `claude_agent_sdk/_internal/transport/subprocess_cli.py:917-1015` |

- No explicit Codex turn interrupt (`turn.interrupt()`) is added. Reason: `close()` stops the app-server process, which ends the turn. An interrupt is a request to that process; if the process is stuck, the request can also block, and it adds time before the stop.
- Claude keeps `except Exception` at `claude.py:248`, so a cancel does not write a `claude-run-*.log` report. Reason: a timeout is not a failure of the Claude CLI; the runner has no raw diagnostics to keep for it.
- The second Ctrl+C still force-quits (`experiment.py:130-142`), so a user can stop a long cleanup.

### 5. How the deadline code tells a timeout from other errors

**Selected:** the code is this shape, in `_task_body` (`experiment.py:221-234`), around the runner call only:

```python
started = time.monotonic()
try:
    async with asyncio.timeout(limit) as deadline:  # limit is None: no deadline
        result = await runner.run(...)
except Exception:
    if not deadline.expired():
        raise  # an inner TimeoutError or another runner error: same path as today
# Outside the handler (no raw __context__):
if deadline.expired():
    cell_stats.timeouts += 1
    raise RunTimeoutError(limit, time.monotonic() - started)
```

Reasons:
- `deadline.expired()` is true only when this deadline fired. A `TimeoutError` that the runner raises itself keeps `expired()` false, so it goes through `safe_error` as `ExperimentTaskError("TimeoutError at ...")` and is not counted. Verified on Python 3.11, 3.12 and 3.14.
- Ctrl+C cancels the matrix task (`experiment.py:142`). `asyncio.timeout` converts only its own cancel to `TimeoutError`, so an outside cancel stays a `CancelledError`. `except Exception` does not catch `CancelledError`, so it propagates as today. Verified on Python 3.11, 3.12 and 3.14.
- If a runner catches the cancel and returns a result, `expired()` is still true. Verified on Python 3.11, 3.12 and 3.14. The run is a timeout, because the result came after the limit and can be partial.
- If a runner raises another error while it unwinds from the cancel, the deadline still expired, so the run is a timeout. The cleanup error is dropped; its raw text does not reach ddtrace.
- The workspace setup and the judge are outside the deadline (the issue scope). `_annotate_experiment_usage` runs only after a successful run, as today.

## Constraints

1. Do not change how ddtrace receives other task errors: `safe_error` and `ExperimentTaskError` stay the same for every error that is not `RunTimeoutError` (`experiment.py:236-246`).
2. No raw text of a runner, a provider or a model may reach `RunTimeoutError`, a log line, a span tag, a row, the progress display or the summary.
3. A `CancelledError` from the outside (Ctrl+C) must stay a `CancelledError`. It must not be counted as a timeout.
4. No behavior change when `timeout_seconds` and `--run-timeout` are absent: same rows, same summary output, same exit codes.
5. The deadline covers `runner.run()` only. It does not cover workspace setup, MCP managed-server start or the judge.
6. Unit tests run offline (no network, no real provider, no real LLM Observability), as `AGENTS.md` section 8 requires. Tests that use the `ddtrace_experiment` fixture set `max_retries = 0` for timeout cases, because Airedale runs with 0 retries and the fixture default is 1 (`tests/conftest.py:214`).
7. Support Python 3.11 to 3.14 (`pyproject.toml:6`). `asyncio.timeout` and `Timeout.expired()` exist from 3.11.
8. No new dependency.

## Change list

<details>
<summary>Files and changes (for the plan)</summary>

1. `src/airedale/config/experiment.py`
   - Add `"timeout_seconds"` to `_SCENARIO_KEYS` (`:252`) and `_DEFAULTS_KEYS` (`:263`).
   - Add `timeout_seconds: float | None = None` to `ScenarioConfig` (`:155`).
   - Add a helper `_parse_timeout_seconds(value, where) -> float` with the rules of decision 3. Use it for `[defaults]` (message prefix `[defaults]`) and in `_parse_scenario` (`:482`, message prefix `Scenario '<name>'`).
2. `src/airedale/cli.py`
   - Add `--run-timeout SECONDS` next to `--fail-fast` (`:94-99`), with a type function `_positive_seconds`. Help text: `wall-clock limit for each agent run, in seconds; overrides timeout_seconds in the config`.
   - Pass `run_timeout=args.run_timeout` to `run_experiments` (`:131-146`).
3. `src/airedale/experiment.py`
   - Add `class RunTimeoutError(ExperimentTaskError)` with `__init__(self, limit: float, elapsed: float)` that builds the fixed message.
   - Add `run_timeout: float | None = None` to `run_experiments` (`:69-83`). Pass the effective limit (`run_timeout if run_timeout is not None else scenario.timeout_seconds`) to `_run_cell`.
   - In `_run_cell`: a small `_CellStats` dataclass (`run_attempts`, `timeouts`); the deadline code of decision 5 in `_task_body`; in `experiment_task`, add 1 to `run_attempts`, and raise a `RunTimeoutError` as it is (`safe = caught if isinstance(caught, RunTimeoutError) else safe_error(caught, ExperimentTaskError)`).
   - On timeout, send a progress line: `timed out after <limit>s (runner elapsed <n>s): <model> / <scenario> / <task>`.
   - Add `run_attempts`, `timeouts` and `timeout_seconds` to `ExperimentRunSummary` (`:58-66`) and copy them in `_to_experiment_summaries` (`:374-389`).
   - Dry run (`_print_matrix`, `:392-397`): add `[timeout=<n>s]` to a line when the cell has a limit.
4. `src/airedale/summary.py`
   - Add `run_attempts: int = 0`, `timeouts: int = 0` and `timeout_seconds: float | None = None` to `ExperimentSummary`.
   - In `print_summary`, print the block of decision 2 after the table when the total of `timeouts` is more than 0.
5. Documentation
   - `README.md:256` and `:272`: a `timeout_seconds` row in both tables.
   - `README.md:554` and `AGENTS.md:655`: the `--run-timeout SECONDS` line.
   - `AGENTS.md:209`: add `timeout_seconds` to the list of `[defaults]` keys.
   - `AGENTS.md:722` (errors that reach ddtrace): 1 sentence on `RunTimeoutError` (fixed text, not wrapped, `error.type` is `airedale.experiment.RunTimeoutError`).
   - `README.md`: 1 short paragraph that says a slot can stay busy for the limit plus the engine cleanup time (table of decision 4).

</details>

## Acceptance criteria

Tags (in square brackets) say what kind of check proves each item:
- `[unit]`: a pytest test with in-process fakes only.
- `[integration]`: a pytest test that runs real library code end to end: the real ddtrace `Experiment.run` on the `ddtrace_experiment` fake service, or a real subprocess (the fake pi script).
- `[docs]`: a review check of the documentation.
- `[ci]`: a command that must pass.

Configuration and CLI:
- [ ] `[unit]` `timeout_seconds` absent everywhere gives `ScenarioConfig.timeout_seconds is None` (`tests/test_config_experiment.py`).
- [ ] `[unit]` `[defaults].timeout_seconds = 600` applies to a scenario without the key; a scenario value `30` wins over it; integer and float values are accepted.
- [ ] `[unit]` `0`, `-1`, `true`, `"600"`, `inf` and `nan` raise `ConfigError`, in `[defaults]` and in a scenario, and the message names the place and the key.
- [ ] `[unit]` `--run-timeout 30` parses to `30.0`; absent gives `None`; `0`, `-1`, `abc`, `inf` and `nan` exit with code 2 (`tests/test_cli.py`).
- [ ] `[unit]` `main` passes `run_timeout` to `run_experiments` (monkeypatched `run_experiments`).
- [ ] `[unit]` the effective limit is `--run-timeout` when set, else the scenario value, else `None`.
- [ ] `[unit]` `--dry-run` shows `[timeout=<n>s]` for a cell with a limit and no tag for a cell without one.

Deadline and reporting (new file `tests/test_experiment_timeout.py`, with `run_cell` and `ddtrace_experiment`; the `run_cell` fixture gets `runs` and `timeout_seconds` parameters):
- [ ] `[integration]` **trigger:** a runner that waits forever, limit 0.2 s: the row has `output is None`, `error.type == "airedale.experiment.RunTimeoutError"` and `error.message` matches `^run timed out: limit 0\.2s, runner elapsed \d+\.\ds$`; the runner saw a `CancelledError` and its `finally` ran; `timeouts == 1`, `run_attempts == 1`.
- [ ] `[integration]` **no trigger:** a fast runner with limit 5 s passes with no error and `timeouts == 0`.
- [ ] `[integration]` **no limit:** a fast runner with no limit passes, and the summary output has no timeout block.
- [ ] `[integration]` **later repetition:** `runs = 3`, repetition 2 waits forever, repetitions 1 and 3 pass: `len(result["runs"]) == 3`, repetition 3 ran, the row of repetition 2 has the `RunTimeoutError` type, `timeouts == 1`, `run_attempts == 3`, and `print_summary` prints `1 of 3 runs`.
- [ ] `[integration]` **continue on timeout:** without `--fail-fast`, the cell returns a summary after the timeout.
- [ ] `[integration]` **fail-fast:** with `fail_fast=True`, the run raises, and the error text has the `RunTimeoutError` fixed text.
- [ ] `[integration]` **inner timeout:** a runner that raises `TimeoutError` before the limit gives `ExperimentTaskError` with `TimeoutError at <file>:<line>` and `timeouts == 0`.
- [ ] `[integration]` **outside cancel:** cancelling the cell task before the limit raises `CancelledError`, not `RunTimeoutError`, and `timeouts == 0`.
- [ ] `[integration]` **swallowed cancel:** a runner that catches the cancel and returns a result still gives `RunTimeoutError`.
- [ ] `[integration]` **no raw text:** a runner that raises `ValueError(<marker>)` while it unwinds from the cancel gives `RunTimeoutError`, and the marker is absent from `everything_that_ddtrace_has(...)` (the helper in `tests/test_experiment_errors.py`) and from the progress lines.
- [ ] `[unit]` `print_summary` prints the timeout block only when the total of timeouts is more than 0, with the cell line, the limit and the total line.

Engine cancel (a deadline around the real runner code):
- [ ] `[unit]` **Claude:** with the real `ClaudeSDKClient` on the fake transport of `tests/test_harness_claude.py:287` and a read that never ends, `asyncio.timeout(0.2)` around `runner.run(...)` raises `TimeoutError`; the transport `close()` ran 1 time; no `claude-run-*.log` file is written. The same for the `query()` path (the stream is closed).
- [ ] `[unit]` **Codex:** with a fake `codex_factory` whose `thread.run` never ends, `asyncio.timeout(0.2)` around `runner.run(...)` raises `TimeoutError`, and the fake context manager `__aexit__` ran 1 time (`tests/test_harness_codex.py`).
- [ ] `[integration]` **Pi:** with the fake pi script and `FAKE_PI_HANG=1` (`tests/test_harness_pi.py:2213`), `PI_TERMINATE_GRACE_SECONDS = 0.5` and `asyncio.timeout(0.5)` around `runner._run_agent(...)`: `TimeoutError` is raised, the agent directory is removed, and the fake pi process is gone (`os.kill(pid, 0)` raises `ProcessLookupError`; the fake script records its pid).

Documentation and checks:
- [ ] `[docs]` README and `AGENTS.md` have the key, the flag, the precedence, and the cleanup time note.
- [ ] `[ci]` `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest` pass.
- [ ] `[ci]` existing tests pass with no change to their expected values (constraint 4).

## Review requirements

- The reviewer checks that `RunTimeoutError` is raised outside an `except` block and that its text holds only numbers (constraint 2).
- The reviewer checks that `experiment_task` still sends every other error through `safe_error` (constraint 1).
- The reviewer checks that `asyncio.timeout` wraps only `runner.run()` (constraint 5).
- The reviewer runs the new timeout tests on Python 3.11 and 3.14 at least (`uv run --python 3.11 pytest tests/test_experiment_timeout.py` and the same with `3.14`), because cancel behavior changed between versions.
- The reviewer checks that the timeout tests use `max_retries = 0` (constraint 6).
- The reviewer checks that no Pi engine test became slower than 10 s (the cleanup constants are patched).

## Risks

| Risk | Effect | How the design reduces it |
|---|---|---|
| Engine cleanup is longer than expected | A slot stays busy after the limit | Decision 4 table gives the bounds; `runner elapsed` shows the real time; the second Ctrl+C still force-quits |
| Codex stops only the app-server process, not its child processes | A tool command started by Codex can stay alive | Out of scope (also true for a normal end today); see Follow-up |
| A future SDK version does not clean up on cancel | A subprocess leaks after a timeout | The Claude and Codex cancel tests fail if the close call stops running |
| ddtrace changes `error.type` format | LLM Observability shows another type name | The local count does not use it (decision 2); the trigger test asserts the type and fails on a change |
| The fixture default `max_retries = 1` retries a timeout in tests | Tests count 2 attempts | Constraint 6: timeout tests set `max_retries = 0` |

## Out of scope

- Keep and print the summaries of finished cells on Ctrl+C (optional item 5 of [DataDog/airedale#33](https://github.com/DataDog/airedale/issues/33)).
- Fix the `Runs`, token and latency columns for repetitions 2 and later ([DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39)).
- Local per-run JSON records ([DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36)) and CI exit codes for timeouts ([DataDog/airedale#44](https://github.com/DataDog/airedale/issues/44)). A timeout without `--fail-fast` keeps exit code 0, as other task errors do today.
- A timeout for workspace setup or for the judge.

## Evidence

- ddtrace result shape and task-error path: `.venv/lib/python3.12/site-packages/ddtrace/llmobs/_experiment.py` (version 4.17.2): `_build_result` at `:2650-2655`, `_process_record` at `:2724-2839`, `_check_task_result_error` at `:2841-2850`.
- Codex SDK close: `openai_codex/api.py:326-358`, `openai_codex/client.py:283-299` (version 0.171.0).
- Claude SDK close: `claude_agent_sdk/_internal/transport/subprocess_cli.py:917-1015`, `claude_agent_sdk/_internal/query.py:1204-1237`, `claude_agent_sdk/client.py:607-621` (version 0.2.187).
- `asyncio.timeout` behavior (swallowed cancel gives `expired() == True`; inner `TimeoutError` gives `expired() == False`; outside cancel stays `CancelledError`): a probe script run with `uv run --python 3.11`, `3.12` and `3.14`.
