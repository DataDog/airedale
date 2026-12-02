# Per-engine scenario limits, CI recipe, and `--min-score` exit gate

## 1. Problem statement and why it matters

Airedale runs a `model × scenario × task` matrix and scores each run. Two problems stop users from trusting the results and from using Airedale in CI.

### 1.1 The scenario limits do not work the same way on each engine, and the docs do not show it in one place

A scenario has 3 limits: `allowed_builtin_tools`, `max_turns`, and `effort`. On `main` (`0a25ea0`, after DataDog/airedale#82 for [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31)), all 3 engines apply them, but each engine does it in its own way:

| Limit | Claude (`anthropic/` models) | Codex (`openai/` models) | Pi (`harness = "pi"`) |
|---|---|---|---|
| `allowed_builtin_tools` | The tools are pre-approved under the `dontAsk` permission mode (`src/airedale/harness/claude.py:283`). | Each Codex tool group that the list does not allow is turned off; `apply_patch` cannot be removed, and `request_user_input` is always off (`codex.py:140-168`). | The list becomes `--tools`. |
| `max_turns` | SDK `max_turns` (`claude.py:292`). | Codex counts model requests from usage updates, interrupts the turn above the cap, and the run fails (`codex.py:181-230`, `:336-338`). | The runner counts `turn_start` events and stops pi above the cap (`pi.py:98-100`). |
| `effort` | `low`, `medium`, `high`, `xhigh`, `max`; another value makes the run fail (`claude.py:1048-1053`). | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`; another value makes the run fail; Codex can change a value that the model does not support (`codex.py:88`, `:123-128`). | Sent as `--thinking`: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; another value logs a warning, and pi uses its default (`pi.py:199`, `:836-841`). |

The README describes the Codex rules in the rows of the `[defaults]` and scenario tables and in "Codex built-in tools" (`README.md:256-291`). It does not give the effort values of Claude and pi, and it has no place that compares the 3 engines.

**Why it matters.** The main use of Airedale is to compare providers. The same value of a limit does not mean the same thing on each engine (for example, `max_turns = 64` counts model requests on Codex and turns on Claude and pi, and `effort = "off"` is valid only for pi). Users who do not see this can read a difference that comes from the limits as a difference between the models.

### 1.2 The CLI cannot be used as a CI gate

A CI job needs an exit code that fails when quality drops. Today:

1. **The exit code ignores the scores.** Since DataDog/airedale#79 (`e2b6d18`), the summary table counts all repetitions and shows a Score, a Pass count, and an Errors count for each cell (`src/airedale/summary.py:53-83`, `:166-221`). But after `run_experiments` returns, `src/airedale/cli.py:163` always returns `0`, whatever the table shows. Without `--fail-fast`, a run where tasks fail also exits `0` (`src/airedale/experiment.py:330`).
2. **A partial result can look complete.** `_collect_rows` reads `result["runs"]`, and it falls back to the top-level `result["rows"]` when `runs` is absent or empty (`experiment.py:71-85`). ddtrace fills the top-level `rows` with the first repetition only (ddtrace `_build_result`). A gate that counts only the rows it gets could then pass a cell on 1 of 3 repetitions.
3. **A Ctrl+C can exit `0`.** A first Ctrl+C during the matrix discards the results and returns normally, so the CLI exits `0` (`experiment.py:219-221`). A Ctrl+C during startup (workspaces and managed MCP servers) is lost: the handler only cancels `matrix_task`, which does not exist yet (`experiment.py:165-177`, `:208`). The matrix then runs, and the CLI exits `0`.
4. **The cleanup can be incomplete.** This happens with or without a Ctrl+C:
   - When a managed MCP server does not become healthy in time, `ManagedMcpServer.__aenter__` raises (`src/airedale/mcp.py:983-985`) but does not stop the process that it started (`mcp.py:951`). `managed_servers` registers the teardown only after `__aenter__` returns (`mcp.py:1068-1070`), so `__aexit__` does not run. The same is true when `__aenter__` is cancelled.
   - `_terminate` signals the process group only while the launcher process runs (`mcp.py:1044-1049`). When the launcher already exited (for example a wrapper that starts the real server and exits), or when it stops on SIGTERM but a child ignores SIGTERM, the children in the group get no signal (or no SIGKILL), and they stay alive.
   - When one cell ends the matrix early (an error with `--fail-fast`, or a cancel of that cell only), `asyncio.gather` gives the error at once but does not stop the other cells (`experiment.py:208-210`). Those cells can still run while the workspaces and the managed servers are removed.
5. **There is no CI recipe.** The README does not explain the runner network, the secrets, the credential cache times, or the exit codes (`README.md:560` lists only `0`, `1`, `2`).

**Why it matters.** Without a score-based exit code, a CI job cannot block a regression. A gate that reads only the first repetition, or that exits `0` after a cancelled job, gives a false pass. A false pass is worse than no gate, because users then trust a broken result. A server process that stays alive after a failed or cancelled run can keep its port, so the next run on the same CI runner can fail or connect to the old server. A cell that still runs while its workspace is removed can fail in ways that hide the real error.

### 1.3 Scope

In scope:
- Docs for the 3 limits on each engine, in `README.md` and `AGENTS.md`.
- A CI recipe in `README.md`.
- An opt-in `--min-score` flag that uses the scores of all repetitions, and an interrupt exit code that is always `130`.
- A complete cleanup: no cell runs, and no process of a managed MCP server stays alive, when `run_experiments` ends. This includes a server that fails or is cancelled during startup, and the children of a launcher that already exited.

Not in scope:
- Changes to the Codex engine (`src/airedale/harness/codex.py`). DataDog/airedale#82 delivered them for [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31) (see section 3.1).
- Changes to `_collect_rows`, the summary table, its columns, or its rules. DataDog/airedale#79 delivered them for [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39), and the gate reuses them as they are (see section 2.2).
- A non-zero exit code by default when tasks fail and `--min-score` is not set (see section 3.4).
- A CI workflow file in this repository's `.github/workflows`. The recipe is an example in `README.md`.

## 2. Proposed solution

### 2.1 Overview

The CLI gets 1 new flag, `--min-score X`. When it is set, the CLI compares the mean score of each cell, over all repetitions, with `X`. The SIGINT handling changes, so that any first Ctrl+C while the run is in progress gives exit `130`, and the cleanup is complete: all cells end before the workspaces and servers close, and a managed MCP server stops its whole process group. The docs get 1 table for the engine limits and 1 CI section.

```mermaid
flowchart TD
    start([airedale CONFIG ...]) --> load{Config and flags valid?}
    load -- no --> exit2[exit 2]
    load -- yes --> run[run_experiments]
    run -- "Ctrl+C during the run" --> exit130[exit 130]
    run -- "runtime error, or the first error with --fail-fast" --> exit1[exit 1]
    run -- summaries --> gate{"--min-score set, and not --dry-run?"}
    gate -- no --> exit0[exit 0]
    gate -- yes --> cells{"At least 1 cell, and each cell has no missing score and a mean >= X?"}
    cells -- yes --> exit0b[exit 0]
    cells -- no --> exit3[exit 3]
```

Exit codes after this change:

| Code | Meaning |
|---|---|
| `0` | Success. With `--min-score`: each cell mean is `>= X`, and no score is missing. |
| `1` | Runtime error (also the first error with `--fail-fast`). |
| `2` | Configuration error or a bad flag value. |
| `3` | The `--min-score` gate failed: a cell mean is below `X`, a score is missing, or no cell ran. |
| `130` | Interrupted: a first Ctrl+C while the run was in progress, also during cleanup. |

### 2.2 Score gate

**Flag.** `--min-score X`, where `X` is a finite float in `[0, 1]`, both ends included. A type function in `cli.py` refuses any other value (`-0.1`, `1.5`, `nan`, `inf`, `abc`) with `argparse.ArgumentTypeError`, so argparse exits `2`. The default is "not set": then the gate does not run, and the exit codes for completed runs do not change.

**Data source: the same rows and the same rules as the summary table.** Since `e2b6d18`, `_run_cell` collects the rows of all repetitions with `_collect_rows` (`src/airedale/experiment.py:71-101`) into `ExperimentRunSummary.rows`, with a `row_warning` when a run or a row cannot be read. `ExperimentSummary.add_row` (`src/airedale/summary.py:53-83`) then puts each row in 1 of 2 groups, and these groups fill the Score, Pass, and Errors columns of the table:
- a **score**: no task error, an evaluation named `rubric_score` or `decisions_rubric_score` without an error, and a `value` that is a number in `[0, 1]` (`bool` is not a number here);
- an **error**: any other row (a task error, an absent evaluation, an evaluation error, or a value that is not a number in `[0, 1]`).

The gate does not read `result` again and does not classify the rows itself. It calls `_to_experiment_summaries` (`experiment.py:411-425`, unchanged) to get the same `ExperimentSummary` objects as the table. The name stays private: other modules of the package already import private helpers (for example `src/airedale/scoring/decisions.py:16`), and a rename would change the tests of `e2b6d18` for no gain. So the gate and the table always use the same rows and the same rules. For the gate, an error row is a missing score.

**Expected rows.** `_collect_rows` reads the top-level `rows` when `runs` is absent or empty (`experiment.py:74-85`). That list can hold only the first repetition. To avoid a false pass from such a partial result, `_run_cell` writes a new field, `ExperimentRunSummary.expected_rows`, with the number of repetitions of the cell (`runs`; each cell uses a dataset view with 1 record, `dataset_for_task`). The gate fails a cell that has fewer counted rows than `expected_rows`. `_collect_rows`, `rows`, `row_warning`, and `src/airedale/summary.py` do not change.

**Rules.**

| Case | Result |
|---|---|
| Each cell has no row warning, `expected_rows` counted rows, no error row, and a mean `>= X - 1e-9` | Exit `0`. |
| A cell mean is below `X` | Exit `3`. |
| A cell has 1 or more error rows (missing scores; this includes task errors) | Exit `3`. |
| A cell has a row warning (a run or a row could not be read) | Exit `3`. |
| A cell has fewer counted rows than `expected_rows` (for example, only the top-level `rows` of a partial result) | Exit `3`. |
| The matrix has no cells (the filters select nothing) | Exit `3`. |
| `--dry-run` | Exit `0`. The gate does not run, because no cell runs. |
| `--fail-fast` and an error | Exit `1`, as today. The gate does not run. |

The tolerance `1e-9` exists because a mean such as `(0.8 + 0.8 + 0.8) / 3` can be a little below `0.8` in float math. The `>=` comparison matches the rubric `pass_threshold` rule (`score >= threshold`, `src/airedale/scoring/rubric.py:167`).

**How the gate reads the table.** The Score column is the mean of the score rows only: it leaves out the error rows (`summary.py:216`). The gate uses the same mean, but it also needs 0 error rows. So a cell can show a good Score and still fail the gate; the Errors column then shows why. Example: 3 repetitions with values `0.9`, a task error, and `0.9` show `Score 0.90` and `Errors 1`, and the gate reports `1 of 3 repetitions have no score`.

**Report.** The gate writes lines to `stderr`, with the prefix `score gate:`: 1 line for each failed cell, then 1 result line. `stdout` keeps only the experiment URLs.

```text
score gate: FAIL anthropic/claude-sonnet-4-6 / default / task1: mean 0.60 < 0.80 (3 scored)
score gate: FAIL openai/gpt-4.1 / default / task1: 1 of 3 repetitions have no score
score gate: FAIL openai/gpt-4.1 / strict / task1: 1 of 3 repetitions were counted
score gate: FAIL openai/gpt-4.1 / strict / task2: row warning: 1 of 3 runs has an unsupported shape and was not counted
score gate: 4 of 6 cells failed (min score 0.80)
```

On success: `score gate: all 6 cells passed (min score 0.80)`. With no cell: `score gate: no cell ran; --min-score needs scores`.

**Interfaces.** In `src/airedale/experiment.py`:

```python
class EvaluationInterrupted(Exception):
    """The matrix run was interrupted (first Ctrl+C); cleanup is complete."""


@dataclass
class ExperimentRunSummary:
    # The existing fields (`rows`, `row_warning`, ...) stay as they are.
    expected_rows: int = 0  # The repetitions of the cell (`runs`); `_run_cell` sets it.
```

In a new module, `src/airedale/score_gate.py`:

```python
@dataclass(frozen=True)
class CellScore:
    model: str
    scenario: str
    task: str
    mean: float | None  # Mean of the score rows; None when there is none
    scored: int  # Score rows
    errors: int  # Error rows (missing scores)
    counted: int  # All rows (`ExperimentSummary.num_runs`)
    expected: int  # `ExperimentRunSummary.expected_rows`
    warning: str | None  # `ExperimentRunSummary.row_warning`
    passed: bool


def check_scores(summaries: Sequence[ExperimentRunSummary], min_score: float) -> list[CellScore]: ...


def format_report(results: Sequence[CellScore], min_score: float) -> list[str]: ...
```

A cell passes when `warning is None`, `counted >= expected`, `errors == 0`, `scored > 0`, and `mean >= min_score - 1e-9`.

In `src/airedale/cli.py`, `main`:

```python
def main(argv: list[str] | None = None) -> int:
    # Argument parsing and config loading do not change.
    try:
        summaries = asyncio.run(run_experiments(config, gateway=gateway))  # The other arguments do not change.
    except EvaluationInterrupted:
        return 130  # `run_experiments` already wrote the interrupt message.
    # The other `except` clauses and the URL lines do not change.
    if args.min_score is not None and not args.dry_run:
        results = check_scores(summaries, args.min_score)
        for line in format_report(results, args.min_score):
            print(line, file=sys.stderr)
        if not results or not all(result.passed for result in results):
            return 3
    return 0
```

### 2.3 Interrupt handling and cleanup

**Goal.** A first Ctrl+C at any time while `run_experiments` runs gives exit `130`. No cell starts after it. The cleanup is complete: all cells end before the workspaces and the managed MCP servers close, and no server process stays alive. A second Ctrl+C still force-quits.

**Rule.** A request counts as soon as the handler records it. The exit code does not depend on whether a cancel succeeded, on how far the run got, or on the type of the error that follows: when `shutdown_requested` is true at the end of `run_experiments`, the run is interrupted, and the results are discarded. This rule also covers these 3 cases:
- A Ctrl+C during the last cell, when the cell returns before the event loop handles the request. Then the matrix completes normally, but the run is still interrupted.
- A Ctrl+C during cleanup, after the matrix finished.
- A Ctrl+C, then an error of any type, also a `BaseExceptionGroup` that holds a cancellation. The runners keep such groups (`src/airedale/safe_log.py:136`), and ddtrace raises them with `--fail-fast` (`tests/test_experiment_errors.py:319-342`). The only exception is a force-quit (see "Errors after a request").

**Mechanism.** `run_experiments` replaces `loop.add_signal_handler` with a Python-level SIGINT handler (`signal.signal`). This is the same pattern that `asyncio.Runner` uses for its own SIGINT handler. CPython runs a Python-level handler in the main thread, between 2 bytecode instructions, soon after the signal. So the handler sets its flag before the next check in the code runs. With `loop.add_signal_handler`, the callback is only queued, so a check can run before it. The handler is installed on all platforms, also on Windows, where `loop.add_signal_handler` does not exist (see section 3.5).

The handler does only 3 things, all safe in a signal handler:
1. It sets `shutdown_requested = True`.
2. It restores `signal.default_int_handler`, so a second Ctrl+C raises `KeyboardInterrupt` (force-quit, exit `130`).
3. It calls `loop.call_soon_threadsafe(_stop_matrix)`. `_stop_matrix` runs in the event loop: it writes the existing message ("Interrupt received - cancelling in-flight runs ..."), and sets the event `stop_requested`. It does not cancel anything itself: `_stop_cells` does that, with its grace periods.

**No new work after a request.** `run_experiments` checks `shutdown_requested` at 2 points. These checks stop new work; they do not decide the exit code (the rule above does).
1. **After startup, before the matrix.** Inside the `async with` block, before the cell tasks are created. When the flag is set, no matrix is created.
2. **At the start of each cell.** In `_bounded`, after the semaphore is acquired and before `_run_cell`. When the flag is set, the cell raises `asyncio.CancelledError`, so it does not start.

The second check closes the gap where a signal comes just after the first check: `_bounded` runs only after a new function entry, and the handler runs at the latest there.

**All cells end before the cleanup.** `run_experiments` keeps the task of each cell (`cell_tasks`, made with `asyncio.create_task(..., name="<model> / <scenario> / <task>")`), and `matrix_task` is `asyncio.gather(*cell_tasks)`. `asyncio.gather` gives the first error of a cell at once and does not stop the other cells; this is also true when one cell is cancelled alone.

**The wait on the cells ends on the first of 2 events.** `run_experiments` does not `await matrix_task`. It waits with `asyncio.wait({matrix_task, stop_wait}, return_when=FIRST_COMPLETED)`, where `stop_wait` waits for the event `stop_requested`. So the wait ends when the matrix ends (normally, with the first error of a cell, or when a cell cancels itself), or at once after a Ctrl+C. When the matrix ended, `matrix_task.result()` gives the summaries, or raises the same error as `await matrix_task` would. This is necessary because a cancelled gather ends only when all its cells end: with `matrix_task.cancel()`, 1 cell that catches every cancel kept `await matrix_task` open forever, and `_stop_cells` never started (reproduced on Python 3.12 and 3.14 with a real SIGINT). A done callback (`_read_outcome`) reads the error of the gather, also when nobody reads its result.

**Then `_stop_cells` stops the cells.** A `finally` block, inside the `async with` block, calls `_stop_cells(cell_tasks)` before the workspaces and servers close. `_stop_cells` has 3 phases:
1. **1 cancel for each cell that has none.** It cancels each cell task that still runs **and has no cancel request yet** (`not task.done() and task.cancelling() == 0`). After a Ctrl+C, nothing has cancelled a cell before this point, so each running cell gets exactly 1 cancel here, and its cleanup starts. The `cancelling()` check also keeps this rule when other code already cancelled a cell: a second cancel at this time would stop a slower cell in the middle of its own cleanup (a local check with 2 cells, on Python 3.12 and 3.14, showed exactly this).
2. **A grace period for the cleanup of each cell.** It waits for the cells that still run, up to `CELL_CLEANUP_GRACE_SECONDS` (30 seconds), with `asyncio.wait(pending, timeout=...)`. This wait does not cancel anything. A cell that ends its cleanup in this time is never cancelled again.
3. **1 more cancel, then go on.** A cell that still runs after the grace period has caught its cancel without stopping (it caught `CancelledError` and did not raise it again, so `task.cancelling()` stays `1` and `task.done()` stays false). `_stop_cells` writes a warning with the names of these cells, cancels each of them 1 more time, and waits again, up to `CELL_CLEANUP_GRACE_SECONDS`. If a cell still runs after that, `_stop_cells` writes a second warning and returns, so the shared cleanup goes on. `run_experiments` never waits longer than 2 grace periods (60 seconds) for the cells.

Then `_stop_cells` reads the error of each cell that ended with one (`task.exception()`), so that `asyncio` does not log "exception was never retrieved". This applies on every path out of the matrix: a normal end (all tasks are done, so there is no wait), a Ctrl+C, a cell that cancels itself, and the first error with `--fail-fast`.

**Why 30 seconds.** The longest bounded cleanup in a cell is the stop of pi: 2 times `PI_TERMINATE_GRACE_SECONDS` (5 seconds) and `PI_STDERR_DRAIN_SECONDS` (2 seconds), so 12 seconds (`src/airedale/harness/pi.py:232-235`). 30 seconds leaves time for the removal of the workspace and for the status call of ddtrace after that. It is the same value as `MANAGED_MCP_HEALTH_TIMEOUT_SECONDS` (`mcp.py:46`).

**The limit.** A cell that catches every cancel and never ends is a defect of that cell. `run_experiments` does not wait for it after the second grace period, and it writes a warning. But `asyncio.run` waits for all tasks when it closes the loop, so the process can still wait for that cell; the second Ctrl+C force-quits it, as today. The cells of Airedale raise `CancelledError` again after their cleanup: `experiment_task` keeps a cancellation as it is (`src/airedale/safe_log.py:94-116`), and `tests/test_experiment_errors.py:379-414` checks that a cancelled real cell (with the real ddtrace experiment) raises `CancelledError`. So this limit applies only to a defect in a library.

**Errors after a request.** After a recorded request, any `BaseException` that leaves the `async with` block counts as an interrupt, not as a runtime error. Examples: a managed MCP server that times out during startup (`src/airedale/mcp.py:964-985`), or a `BaseExceptionGroup` that holds a cancellation. After cleanup, `run_experiments` writes 1 line, `Error after the interrupt: <summary>`, where `<summary>` is `exception_summary(error)` (types and place only, never the raw text, `src/airedale/safe_log.py:33`). A force-quit is not changed: `KeyboardInterrupt`, `SystemExit`, and a group that holds one of them are raised again (`error.subgroup((KeyboardInterrupt, SystemExit))` is not `None` for such a group). Without a recorded request, errors propagate as today.

**End of the run.** When `shutdown_requested` is true, or when the matrix was cancelled without a recorded request (for example, a cell that cancels itself), `run_experiments` writes "Evaluation interrupted; partial results discarded." as today, then raises `EvaluationInterrupted` instead of `return summaries` (`experiment.py:219-221`). The `finally` block restores the SIGINT handler that was there before.

```python
async def run_experiments(config: ExperimentConfig) -> list[ExperimentRunSummary]:
    # Only the interrupt and cleanup parts are shown. The other parts do not change.
    loop = asyncio.get_running_loop()
    summaries: list[ExperimentRunSummary] = []
    shutdown_requested = False
    matrix_cancelled = False
    stop_requested = asyncio.Event()  # Set in the event loop after the first Ctrl+C.

    def _stop_matrix() -> None:
        # Runs in the event loop, so it can write to stderr and set the event safely.
        print("\nInterrupt received - cancelling in-flight runs ...", file=sys.stderr, flush=True)
        stop_requested.set()  # Ends the wait on the cells; `_stop_cells` then cancels them.

    def _on_sigint(signum: int, frame: FrameType | None) -> None:
        nonlocal shutdown_requested
        shutdown_requested = True
        signal.signal(signal.SIGINT, signal.default_int_handler)  # A second Ctrl+C force-quits.
        loop.call_soon_threadsafe(_stop_matrix)

    async def _bounded(cell: Cell) -> ExperimentRunSummary:
        async with semaphore:
            if shutdown_requested:
                raise asyncio.CancelledError  # The request came before this cell started.
            return await _run_cell(cell)

    handler_installed = False
    previous_handler = None
    with contextlib.suppress(ValueError):  # Not the main thread: no handler, as today.
        previous_handler = signal.signal(signal.SIGINT, _on_sigint)
        handler_installed = True
    try:
        try:
            async with WorkspaceManager(config_dir=config.config_dir), managed_servers(managed_specs):
                if not shutdown_requested:  # A request during startup: the matrix does not start.
                    cell_tasks = [asyncio.create_task(_bounded(cell), name=_cell_name(cell)) for cell in matrix]
                    matrix_task = asyncio.gather(*cell_tasks)
                    matrix_task.add_done_callback(_read_outcome)  # Its error is read, also when nobody awaits it.
                    stop_wait = asyncio.create_task(stop_requested.wait())
                    try:
                        # The matrix or a Ctrl+C, whichever comes first. A cell that catches its cancel
                        # cannot keep this wait open, because nothing here waits for the cells to end.
                        await asyncio.wait({matrix_task, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
                        if matrix_task.done():
                            summaries = list(matrix_task.result())  # Raises the first error, as `await` does.
                    except asyncio.CancelledError:
                        matrix_cancelled = True
                    finally:
                        stop_wait.cancel()
                        # `gather` does not stop the other cells when 1 cell fails or is cancelled alone.
                        await _stop_cells(cell_tasks)
        except BaseException as error:
            if not shutdown_requested or _is_force_quit(error):
                raise
            print(f"Error after the interrupt: {exception_summary(error)}", file=sys.stderr, flush=True)
    finally:
        if handler_installed:
            signal.signal(signal.SIGINT, previous_handler)
        progress.stop()
    if shutdown_requested or matrix_cancelled:  # Not "was the cancel successful?": see the rule above.
        print("Evaluation interrupted; partial results discarded.", file=sys.stderr, flush=True)
        raise EvaluationInterrupted
    return summaries


def _read_outcome(future: asyncio.Future[list[ExperimentRunSummary]]) -> None:
    """Read the error of the gather, so that `asyncio` does not log "exception was never retrieved"."""
    if not future.cancelled():
        future.exception()


def _is_force_quit(error: BaseException) -> bool:
    """Return true for a second Ctrl+C (or an exit request), also inside an exception group."""
    if isinstance(error, BaseExceptionGroup):
        return error.subgroup((KeyboardInterrupt, SystemExit)) is not None
    return isinstance(error, (KeyboardInterrupt, SystemExit))


CELL_CLEANUP_GRACE_SECONDS = 30.0


async def _stop_cells(cell_tasks: list[asyncio.Task[ExperimentRunSummary]]) -> None:
    """Stop all cells before the shared cleanup: 1 cancel, a grace period, 1 more cancel, a grace period."""
    for task in cell_tasks:
        if not task.done() and task.cancelling() == 0:  # Never a second cancel during the cleanup of a cell.
            task.cancel()
    pending = {task for task in cell_tasks if not task.done()}
    if pending:
        _, pending = await asyncio.wait(pending, timeout=CELL_CLEANUP_GRACE_SECONDS)
    if pending:  # These cells caught their cancel and did not stop.
        _warn(f"{_names(pending)} did not stop {CELL_CLEANUP_GRACE_SECONDS:g}s after the cancel; cancelling again")
        for task in pending:
            task.cancel()
        _, pending = await asyncio.wait(pending, timeout=CELL_CLEANUP_GRACE_SECONDS)
    if pending:
        _warn(f"{_names(pending)} still run; the cleanup goes on without them")
    for task in cell_tasks:
        if task.done() and not task.cancelled():
            task.exception()  # Mark the error as read; `gather` or the caller reports it.
```

**Cleanup of a managed server that fails to start.** `ManagedMcpServer.__aenter__` puts the part after the process start in a `try` block: the start of the pipe readers and the health wait (`mcp.py:962-985`). On `Exception` or `asyncio.CancelledError`, it runs `await asyncio.shield(self._terminate())`, then raises the same error again. `KeyboardInterrupt` (force-quit) is not caught, so a force-quit stays fast, as today.

**Stop the whole process group.** The server starts in its own session (`preexec_fn=os.setsid`, `mcp.py:957`), so its process group ID is the PID of the launcher. `_signal_group` sends the signal to that group with `os.killpg(process.pid, sig)`, also after the launcher exited, because its children can still be in the group. This is the pattern that `pi.py` already uses (`src/airedale/harness/pi.py:1376-1396`, `:1452-1461`). `ProcessLookupError` means that the group is empty, so there is nothing to stop. `_terminate` then waits until the launcher is reaped **and** the group is empty (`os.killpg(process.pid, 0)` raises `ProcessLookupError`), not only until the launcher exits:
1. SIGTERM to the group.
2. Wait up to `MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS` (3 seconds) for the launcher and the group.
3. If a process is still alive: SIGKILL to the group, then wait up to the same time again. If a process is still alive after that, log a warning and continue, so cleanup never hangs.
4. Stop the pipe readers, as today.

On Windows, there are no process groups, so `_signal_group` and `_terminate` do not change (`process.terminate`, then `process.kill`).

```python
class ManagedMcpServer:
    async def __aenter__(self) -> ManagedMcpServer:
        # The checks and the process start do not change (`mcp.py:933-959`).
        try:
            self._start_draining()
            await self._wait_until_healthy()  # The health loop of `mcp.py:964-985`, moved without change.
        except (Exception, asyncio.CancelledError):
            # `__aexit__` does not run when `__aenter__` raises, so stop the owned process here.
            await asyncio.shield(self._terminate())
            raise
        return self

    async def _terminate(self) -> None:
        process = self.process
        if process is None:
            return
        try:
            self._signal_group(signal.SIGTERM, fallback=process.terminate)
            if await self._wait_stopped(MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS):
                return
            logger.warning("MCP server %s did not terminate gracefully, forcing kill", self.spec.name)
            self._signal_group(signal.SIGKILL, fallback=process.kill)
            if not await self._wait_stopped(MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS):
                logger.warning("MCP server %s: a process is still alive after SIGKILL", self.spec.name)
        finally:
            await self._stop_draining()

    async def _wait_stopped(self, timeout: float) -> bool:
        """Wait until the launcher is reaped and its process group is empty; return false at the timeout."""
        ...
```

**Behavior at each time of the first Ctrl+C:**

| When | What happens | Exit |
|---|---|---|
| Before the handler is installed (LLM Observability setup, dataset creation) | The handler of `asyncio.run` cancels the main task, and `asyncio.run` raises `KeyboardInterrupt` (`cli.py:147-151`). No change. | `130` |
| During startup | The flag is set. Startup finishes. The matrix does not start. Cleanup runs. | `130` |
| During startup, and startup then fails | The server that failed stops its whole process group. The other servers and the workspaces are cleaned up. 1 line with the error types and place. | `130` |
| While cells run | The wait on the cells ends at once. `_stop_cells` cancels each cell 1 time. Cells that wait for the semaphore do not start. All cells end (a cell that catches its cancel gets 1 more cancel after the grace period; a cell that catches every cancel is left after 2 grace periods, with a warning), then cleanup runs. | `130` |
| While cells run, and a cell then raises a group that holds a cancellation | All cells end, then cleanup runs. 1 line with the error types and place. | `130` |
| During the last cell, which returns before the cancel runs | The matrix completes, but the request was recorded, so the results are discarded. Cleanup runs. | `130` |
| After the matrix finished, during cleanup | The request was recorded, so the results are discarded. Cleanup finishes. | `130` |
| Second Ctrl+C, at any time | `KeyboardInterrupt` (force-quit), also when it is inside a group. No change. | `130` |
| Windows | The same handler and the same rules as on Linux and macOS. The SIGINT tests also run in the Windows CI job. | `130` |

Without a Ctrl+C, the cleanup changes too: with `--fail-fast`, the other cells are cancelled and end before cleanup (the exit is still `1`), and a server that fails to start, or that has children in its group, is stopped completely.

### 2.4 Per-engine documentation

`README.md` gets 1 table, "Engine support for scenario limits". It is the single source for the 3 limits on each engine. The other places link to it, and `AGENTS.md` has the same facts in its contract style.

<details>
<summary>README.md changes</summary>

1. **`[defaults]` table (`README.md:256-260`).**
   - `max_turns` row: "Default outer agent loop cap (default `64`). Each engine counts it in its own way: see [Engine support for scenario limits](#engine-support-for-scenario-limits)." This replaces the Codex note in the row, because the new table has it.
   - `effort` row: "Reasoning effort hint (default `"medium"`). The valid values depend on the engine: see [Engine support for scenario limits](#engine-support-for-scenario-limits)." This replaces the list of Codex values in the row, for the same reason.
   - `allowed_builtin_tools` row: add the same link.
2. **Scenario fields table (`README.md:271-273`).** In the 3 rows, replace the Codex notes with the same link. Keep the pi text of the `allowed_builtin_tools` row.
3. **New subsection after the scenario fields table and before "Codex built-in tools" (`README.md:277`): `#### Engine support for scenario limits`.** "Codex built-in tools" stays as it is, and the new table links to it.

   | Field | Claude (`anthropic/` models, native) | Codex (`openai/` models, native) | Pi (`harness = "pi"`) |
   |---|---|---|---|
   | `allowed_builtin_tools` | The tools are pre-approved under the `dontAsk` permission mode; other built-in tools cannot run. Omitted = the full Claude built-in set. | Each Codex tool group that the list does not allow is turned off (see [Codex built-in tools](#codex-built-in-tools)). `apply_patch` cannot be removed (the read-only sandbox and denied approvals prevent writes), and `request_user_input` is always off. | The list becomes `--tools` (Claude names are mapped to pi names). |
   | `max_turns` | Counts SDK turns (SDK `max_turns`). | Counts model requests from usage updates, interrupts the turn above the cap, and the run fails. The count needs usage in each response, so it is not an exact request limit. | Counts `turn_start` events; the runner stops pi above the cap. |
   | `effort` | Values: `low`, `medium`, `high`, `xhigh`, `max`. Another value makes the run fail. | Values: `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`. Another value makes the run fail. Codex can change a value that the model does not support. | Sent as `--thinking`. Values: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`. Another value logs a warning, and pi uses its default. |

   Then 1 paragraph: "The same value does not mean the same thing on each engine: `max_turns` counts SDK turns, model requests, or pi turns, and each engine accepts its own effort values. Compare the scores of different engines with care."
4. **CLI reference (`README.md:556-578`).**
   - Add the line `--min-score X  exit 3 when a cell's mean score (all repetitions) is below X (0 to 1)`.
   - Replace `Exit codes: 0 success, 1 runtime error, 2 configuration error.` with the exit code table from section 2.1, and 1 paragraph on the gate rules (mean per cell over all repetitions; the gate uses the same rows and rules as the Score and Errors columns of the summary table; an error row, a summary warning, fewer rows than repetitions, or no cell fails the gate; `--fail-fast` exits `1` first, a Ctrl+C at any time during the run exits `130`).

</details>

<details>
<summary>AGENTS.md changes</summary>

1. **`AGENTS.md:141`** (`[defaults]` example comment): the `max_turns` comment becomes "outer agent loop cap (each engine counts it in its own way)". The `effort` comment (`AGENTS.md:142`, "checked and sent by each engine") already matches the code and stays.
2. **`AGENTS.md:209-227`** (notes): keep the Codex text of DataDog/airedale#82. Add 1 bullet, "Engine support for `max_turns` and `effort`": Claude uses SDK turns and accepts `low`/`medium`/`high`/`xhigh`/`max` (another value raises); Codex counts model requests and accepts `none` to `ultra` (another value raises); pi counts `turn_start` events and maps effort to `--thinking` (another value logs a warning). Add the rule: "When you change how an engine applies `allowed_builtin_tools`, `max_turns` or `effort`, update this bullet and the README table 'Engine support for scenario limits'."
3. **`AGENTS.md:390-396`** (pi and Codex notes): keep them; they already match the code.
4. **`AGENTS.md:458-509`** (module layout): add `score_gate.py  --min-score gate: same rows and rules as summary.py; mean per cell, 0 errors, all repetitions counted`.
5. **`AGENTS.md:646-668`** (CLI contract): add the `--min-score X` line. Replace "Exit non-zero on config errors or when `--fail-fast` and a cell fails." with the exit code table and the gate rules. Add the interrupt rule: "The SIGINT handler is a Python-level handler that records each request. A request stops the matrix before it starts, and stops each cell before it starts. The handler is installed on all platforms. A recorded request always gives exit `130`, also when the cancel came too late, when the request came during cleanup, or when an error of any type follows (a force-quit stays a force-quit). All cell tasks are cancelled and awaited before the workspaces and the managed servers close."
6. **`AGENTS.md:476`** (module layout, `mcp.py`): add "stops the whole process group of a managed server (also after the launcher exited, and also when startup fails or is cancelled)".

</details>

### 2.5 CI recipe

A new `README.md` section, `## Run in CI`, goes after "CLI reference" and before "Contributing".

**Install model.** The CI repository is a small uv project. Its `pyproject.toml` depends on `airedale @ git+https://github.com/DataDog/airedale@<commit>`, and it has a committed `uv.lock`. The workflow runs `uv sync --frozen`, then `uv run --frozen airedale ...`. `uv sync` does not put `.venv/bin` on `PATH`, so a bare `airedale` is not found on a clean runner; `uv run` runs the console script from the synced environment. `--frozen` uses `uv.lock` as it is, so each CI run uses the same versions of Airedale, the engine SDKs, and the bundled CLIs, and scores from different runs are comparable. Airedale is not on PyPI yet (`README.md:126`), so a Git dependency at a fixed commit is the install path that works today.

<details>
<summary>"Run in CI" subsections, in this order</summary>

1. **Runner.** The runner must reach the private AI gateway (for example a self-hosted runner in the right network). The `claude-agent-sdk` wheel bundles the Claude Code CLI, and `openai-codex-cli-bin` bundles the Codex CLI, so `uv sync` installs both. Pi is not bundled: install it, or set `AIREDALE_PI_COMMAND`, only for `harness = "pi"`.
2. **Project.** The `pyproject.toml` and the committed `uv.lock` from the install model above, and why `uv.lock` matters.
3. **Secrets.** Store `DD_API_KEY`, `DD_APP_KEY`, and the gateway key as CI secrets. In `gateway.toml`, use `api_key_env = "<VAR>"`, or a `credentials_helper` that never prompts (no browser, no TTY).
4. **Credential cache.** Airedale caches the helper token for 30 minutes (judge and Codex, `src/airedale/gateway.py:28`). Claude Code runs the helper again after 2 hours (`CLAUDE_CODE_API_KEY_HELPER_TTL_MS`, `claude.py:80`). The token must stay valid for the full cache time.
5. **Command.** `uv run --frozen airedale experiment.toml --gateway-config gateway.toml --no-progress --jobs 4 --min-score 0.8`, and why `uv run` is necessary. `--no-progress` keeps the CI log readable. `--jobs N` sets the number of agent runs at the same time.
6. **Threshold.** The rubric marks one run as `pass` at a score of `0.8` (`pass_threshold`). `--min-score 0.8` uses the same value for the mean of each cell.
7. **Exit codes.** Link to the CLI reference table. A CI step can retry on `1`. It must not retry on `2` or `3`. A cancelled job exits `130`.
8. **Example GitHub Actions workflow.** A short YAML file: `runs-on` set to a self-hosted label placeholder, `actions/checkout`, `astral-sh/setup-uv`, a `uv sync --frozen` step, then the command from subsection 5 with the 3 secrets in `env`. A note says that the CI of this repository does not run the example.

</details>

### 2.6 Files that change

1. `src/airedale/cli.py:94-99`: add `--min-score` and its type function.
2. `src/airedale/cli.py:130-163`: catch `EvaluationInterrupted` (exit `130`), and run the gate.
3. `src/airedale/experiment.py:160-224`: the interrupt handling, the cell tasks, `_stop_cells`, `CELL_CLEANUP_GRACE_SECONDS`, and `_is_force_quit` in section 2.3.
4. `src/airedale/experiment.py:58-68` and `:335-343`: the `expected_rows` field, set to `runs` in `_run_cell`. `_collect_rows`, `_to_experiment_summaries`, `rows=`, and `row_warning=` do not change.
5. `src/airedale/score_gate.py`: new module. It uses `_to_experiment_summaries` and `ExperimentSummary` as they are.
6. `src/airedale/mcp.py:933-1054`: the startup cleanup of `ManagedMcpServer.__aenter__`, `_terminate`, `_signal_group`, and the new `_wait_stopped` in section 2.3.
7. `README.md`, `AGENTS.md`: sections 2.4 and 2.5.
8. Tests: section 5.1.

## 3. Alternatives considered

### 3.1 Codex `effort` and `max_turns`: fix them here, or leave them to the Codex engine work

**Chosen:** this change does not touch `src/airedale/harness/codex.py`. The Codex controls are the work of [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31), which DataDog/airedale#82 delivered on `main` (`0a25ea0`). This change documents them in the engine table, next to Claude and pi.

**Discarded: add the 1-line `effort` pass-through here.** It would split the Codex behavior across 2 PRs, and DataDog/airedale#31 also needed the turn cap (`thread.turn()` and `interrupt()`), the effort check, and the tool controls. DataDog/airedale#82 now does all of them in 1 change.

**Discarded: add a Codex `max_turns` warning here.** DataDog/airedale#82 added a real cap, so a warning would be wrong.

### 3.2 Exit code for a failed gate

**Chosen:** `3`.

**Discarded: `1`.** `1` already means "runtime error". With `1`, a CI step cannot tell "the scores are low" from "Airedale crashed", so it cannot retry only on crashes.

**Discarded: `2`.** `2` means a configuration error or a bad flag, which a retry does not fix. A low score is a different result.

### 3.3 Score aggregation

**Chosen:** the mean of each cell over all its repetitions; each cell must pass.

**Discarded: a separate score reader for the gate, from `result["runs"]` (the plan before `e2b6d18`).** `main` now reads all repetitions in `_collect_rows`, and `ExperimentSummary.add_row` puts each row in the score or the error group. A second reader with its own rules can disagree with the table (for example, about a value out of `[0, 1]`). A user could then see a good table and a failed gate, with no reason in the table.

**Discarded: trust the rows that `_collect_rows` gives, without `expected_rows`.** When `runs` is absent or empty, the top-level `rows` can hold only the first repetition. Scores `[0.9, 0.3]` would then pass a `0.8` gate on `0.9` alone.

**Discarded: use the Score column as it is.** It leaves out the error rows, so a cell where 2 of 3 runs fail can show a good Score. The gate needs 0 error rows in addition to the mean.

**Discarded: 1 mean over the whole matrix.** One bad cell is hidden by good cells.

**Discarded: each single repetition must pass.** Model output varies between runs. Repetitions exist to average this noise, so a check of each run fails too often for the same quality.

**Discarded: the rubric `assessment` (`pass` / `fail`) instead of the score.** The assessment uses a fixed threshold of `0.8`. A user cannot select a different threshold, and the mean of the scores gives more information than a count of passes.

### 3.4 Missing scores and task errors

**Chosen:** with `--min-score`, an error row of the summary table (a missing score, which includes a task error) fails the cell, a cell with fewer rows than repetitions or with a row warning fails, and no cell fails the gate. Without the flag, nothing changes. The Errors column of the table counts the same rows, so the table shows the reason.

**Discarded: skip missing scores and compute the mean of the rest.** A cell where 2 of 3 runs crash can then pass on 1 good run. The gate must not pass on data that it does not have.

**Discarded: count a missing score as `0`.** The result is the same "fail" in most cases, but the report then hides the cause. The report says "no score" instead.

**Discarded: use the evaluator score of a run with a task error.** The score of a failed task does not measure an answer of the agent.

**Discarded: exit non-zero on task errors without the flag.** This changes the default for all users. `--fail-fast` already exists to fail on the first error. A separate change can decide this default.

**Discarded: exit `0` for an empty matrix.** In CI, a typo in `--task` or `--model` then passes in silence.

### 3.5 Interrupt handling

**Chosen:** a Python-level SIGINT handler on all platforms that sets a flag at once; a check before the matrix and at the start of each cell; a recorded request always gives exit `130`; errors of any type after a request count as interrupts, except a force-quit; all cells end before the cleanup; and a managed server stops its whole process group, also when it fails or is cancelled during startup.

**Discarded: keep `loop.add_signal_handler` and add `await asyncio.sleep(0)` before the check.** The loop runs the queued signal callback after the task that waits in `sleep(0)` resumes, so the check can still run first. More `sleep(0)` calls do not make the order certain.

**Discarded: decide the exit code by whether the matrix was cancelled.** A Ctrl+C during the last cell can come too late: the cell returns, the gather completes, and `matrix_task.cancel()` returns `False`. The run then exits `0` (or `3`) after a Ctrl+C. The recorded request is the fact that the user asked to stop, so the design uses it.

**Discarded: keep the results when the Ctrl+C comes after the matrix finished.** It needs a precise "matrix finished" time, and a request that comes near that time can fall on either side. 1 rule ("a recorded request gives `130`") has no such window. The cost is small: a user who presses Ctrl+C during the last seconds of cleanup does not get the summary of a complete run.

**Discarded: cancel the startup at once (cancel the main task).** Startup then needs its own task, as the matrix has, or a cancel of the main task that must be undone with `uncancel()` before `EvaluationInterrupted` is raised. Both make the change larger. The gain is only a faster stop during a startup that is usually short, and a second Ctrl+C still force-quits.

**Discarded: leave the startup leak of a managed server to a separate change.** The interrupt design promises a complete cleanup. When a server times out after a Ctrl+C, that promise is false without the fix. The fix is small (1 `try` block in 1 method), and it uses the tested `_terminate`.

**Discarded: run the cells in an `asyncio.TaskGroup`.** A task group also stops the other cells when 1 cell fails. But it wraps the error in an `ExceptionGroup`, so the first error with `--fail-fast` reaches the CLI as "unhandled errors in a TaskGroup". This changes the `--fail-fast` output, and the CLI must unwrap the group. Also, a task group does not stop the other cells when 1 cell is cancelled alone. The `finally` block with `cell_tasks` keeps the `--fail-fast` error as it is and covers both cases.

**Discarded: catch only `Exception` after a request.** A `BaseExceptionGroup` that holds a cancellation is not an `Exception`. It then reaches the CLI, which catches only `Exception`, and the process ends with a traceback, not `130`.

**Discarded: catch all `BaseException` after a request, without the force-quit check.** A second Ctrl+C must still force-quit. Without the check, a `KeyboardInterrupt` (or a group that holds one) becomes a normal interrupt, and the run waits for the complete cleanup.

**Discarded: keep `_terminate` and `_signal_group` as they are.** They signal the group only while the launcher runs, and they wait only for the launcher (`mcp.py:1023-1054`). A child of a launcher that exited, or a child that ignores SIGTERM after the launcher stopped, stays alive and can keep the port.

**Discarded: find the group with `os.getpgid(process.pid)`.** After the launcher is reaped, its PID no longer exists, so the call fails, and the group gets no signal. The group ID is the launcher PID (`os.setsid`), so the code uses `process.pid`, as `pi.py` does.

**Discarded: always send SIGKILL to the group after the grace period, as `pi.py` does.** A server that stops cleanly on SIGTERM would lose its last seconds of shutdown. The design sends SIGKILL only when a process of the group is still alive at the end of the grace period.

**Discarded: also stop the server on `KeyboardInterrupt`.** A force-quit must stay fast. `_terminate` can wait up to `MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS` (3 seconds) before SIGKILL.

**Discarded: report the startup error after a request as a runtime error (exit `1`).** The user asked to stop. A CI job that was cancelled must not look like a crash that a retry can fix.

**Discarded: keep the handler of `asyncio.run` on Windows (no Airedale handler there, as today).** That handler only cancels the main task. A Ctrl+C followed by an error before the next `await` (for example a startup error) then reaches the CLI as that error, and the exit is `1`, not `130` (a local check showed this). The Airedale handler works on Windows too: `signal.signal` and `signal.raise_signal` support SIGINT there, and the Windows event loop (`ProactorEventLoop`) installs a wakeup socket for signals in the main thread, so `loop.call_soon_threadsafe` from the handler wakes it. `asyncio.Runner` uses the same pattern on Windows. So 1 code path covers all platforms, and the Windows CI job runs the same SIGINT tests.

**Discarded: cancel each cell again in the `finally` block, without the `cancelling()` check.** After a Ctrl+C, each cell already has a cancel request. A second cancel stops a slower cell in the middle of its cleanup, and the shared teardown then runs while that cleanup is not complete.

**Discarded: cancel the gather (`matrix_task.cancel()`) on a Ctrl+C, then `await matrix_task`.** A cancelled gather ends only when all its cells have ended. With 1 cell that catches every cancel, `await matrix_task` never returns, so the `finally` block and `_stop_cells` never run (reproduced on Python 3.12 and 3.14 with a real SIGINT). The design waits for the gather or the `stop_requested` event, whichever comes first, and lets `_stop_cells` send the cancels.

**Discarded: skip the cells that have a cancel request, then wait for all cells without a time limit.** A cell that caught its cancel and goes on waiting keeps `task.cancelling() == 1` and `task.done() == False` (reproduced on Python 3.12.15 and 3.14.7). It never gets a new cancel, so `run_experiments` waits forever.

**Discarded: decide by `task.cancelling()` alone whether a cell is in its cleanup or ignores its cancel.** Both cases have the same state from outside the task (`cancelling() == 1`, not done). Only time can tell them apart, so the design uses a grace period.

**Discarded: no second cancel, only a time limit, then go on.** A cell that caught 1 cancel would then still run during the shared cleanup, with its workspace and servers removed. A second cancel stops most such cells (all the cases in the local check), and it comes only after the grace period, so it does not cut a normal cleanup short.

### 3.6 CI recipe install model

**Chosen:** a uv project with a Git dependency at a fixed commit, a committed `uv.lock`, and `uv run --frozen airedale`.

**Discarded: `uvx --from git+https://github.com/DataDog/airedale@<commit> airedale`.** There is no lock file, so the other package versions can change between CI runs, and the scores are less comparable.

**Discarded: `uv sync`, then a bare `airedale`.** The console script is in `.venv/bin`, which is not on `PATH`. The command is not found on a clean runner.

## 4. Assumptions, constraints, and risks

### 4.1 Assumptions

- `ddtrace` stays pinned at 4.17.2. Its `result["runs"]` is a list of `ExperimentRun` objects with a `rows` attribute; `_collect_rows` reads this shape and the mapping shape (`experiment.py:89-95`).
- Each cell uses a dataset view with 1 record (`dataset_for_task`, `experiment.py:288`), so a complete cell has `runs` rows. `expected_rows` relies on this.
- Each cell has exactly 1 evaluator: `rubric_score` (`judge_type = "rubric"`) or `decisions_rubric_score` (`judge_type = "decisions"`). Both give a value in `[0, 1]`.
- CPython runs a Python-level signal handler in the main thread, between bytecode instructions, at the latest at the next function call. `asyncio.Runner` relies on the same rule. `signal.raise_signal` runs the handler before it returns, which makes the tests deterministic.
- `run_experiments` runs in the main thread (the CLI calls `asyncio.run`). In another thread, `signal.signal` raises `ValueError`, and no handler is installed, as today.
- On Windows, the event loop (`ProactorEventLoop`) installs a wakeup socket for signals when it is made in the main thread (CPython `asyncio/proactor_events.py`, `signal.set_wakeup_fd`). So a Ctrl+C wakes the loop, and the Python-level handler runs, as on Linux and macOS.
- `Task.cancelling()` exists on all supported Python versions (3.11 and later).
- On POSIX, a managed server starts with `os.setsid`, so its process group ID is its PID. The kernel does not give a PID number to a new process while a process group still uses that number, so `os.killpg(process.pid, ...)` reaches only this group while it has members.

### 4.2 Constraints

- Unit tests must run offline (`CONTRIBUTING.md:229`). All new tests use fakes for LLM Observability, the dataset, the managed servers, and the cells.
- `ruff format --check` also checks Python blocks in Markdown files. The Python blocks in this file are valid Python, and they pass `uv run --frozen ruff format --check` with ruff 0.17.6.
- Error text that reaches the console must not hold raw model or tool output (`AGENTS.md`, "Errors that reach ddtrace"). The new "Error after the interrupt" line uses `exception_summary`, which gives only the type and the place.

### 4.3 Risks

| Risk | How the design reduces it |
|---|---|
| A false pass in CI. | The gate uses the rows of all repetitions. An error row, a row warning, fewer rows than `expected_rows`, or no cell fails the gate. Unit tests cover each case, and integration tests run the real ddtrace experiment with 3 repetitions. |
| A Ctrl+C or a CI cancel is lost, and the run exits `0`. | The handler sets the flag at once, and a recorded request always gives `130`, also when the cancel comes too late. The 2 checks stop the matrix and each cell before they start. Tests send a real SIGINT during startup, when startup fails, during the matrix, during the last cell, and during cleanup. |
| A managed server process stays alive after a failed or cancelled start, and keeps its port on the CI runner. | `ManagedMcpServer.__aenter__` stops its own process on an error or a cancel. Tests start a real child process and check that it is stopped and reaped. |
| A child of a server launcher stays alive after the launcher exited. | `_signal_group` signals the group also after the launcher exited, and `_terminate` waits until the group is empty, with SIGKILL if necessary. Tests start a launcher with a child, and check with a file lock that the child exited. |
| A SIGKILL reaches an unrelated process group with the same number. | The number is reserved while the group has members. `_terminate` sends SIGKILL only after it saw a live member of the group at the end of the grace period, so the time when the number can be free is a few microseconds. |
| A zombie process in the group (a parent that does not reap it, for example a container without an init process) keeps the group alive. | `_wait_stopped` has a time limit. `_terminate` then logs a warning and continues, so cleanup takes at most about 6 seconds more, and never hangs. |
| A cell still runs while its workspace and the managed servers close. | A `finally` block cancels and waits for all cell tasks before the `async with` block ends. Tests check the order: the cleanup of the other cell ends before the shared teardown. |
| A Ctrl+C during the last seconds of cleanup discards a complete result. | Accepted: the user asked to stop, and `130` says so. The README exit code table says that a Ctrl+C at any time gives `130`. |
| The SIGINT tests stop the test process. | While the test runs, the handler replaces the default SIGINT action, so the signal does not reach pytest. A test checks that the old handler is back after the run. |
| On Windows, a console Ctrl+C also reaches the child processes (agent CLIs, managed servers), and they can fail at once. | The rule covers it: after a recorded request, an error of any type counts as an interrupt, so the exit is still `130`. Windows is not a supported platform yet (`README.md:103`); the Windows CI job is not required, but a failure there is a regression. |
| A second cancel stops a cell in the middle of its cleanup. | `_stop_cells` cancels only cells without a cancel request, and the second cancel comes only after a grace period of 30 seconds (2.5 times the longest bounded cleanup of a cell). A SIGINT test with 2 cells checks that both cells finish their awaited cleanup before the shared teardown. |
| A cell that catches its cancel makes `run_experiments` wait forever. | After a Ctrl+C, the wait on the cells ends on the `stop_requested` event, not on the gather, so `_stop_cells` always starts. `_stop_cells` waits at most 2 grace periods (60 seconds), with a second cancel between them, then goes on with a warning. Tests check a cell that catches 1 cancel (it stops after the second cancel) and a cell that catches every cancel (`run_experiments` goes on after 2 grace periods). |
| A cell that catches every cancel keeps the process alive after `run_experiments` ends. | Accepted limit: `asyncio.run` waits for all tasks when it closes. The warning names the cell, and the second Ctrl+C force-quits. The cells of Airedale raise `CancelledError` again (`tests/test_experiment_errors.py:379-414`). |
| A Python-level handler runs at an unsafe time. | The handler only sets a bool, calls `signal.signal`, and calls `loop.call_soon_threadsafe`. The print and the cancel run in the event loop. `asyncio.Runner` uses the same pattern. |
| ddtrace changes the shape of `result["runs"]`. | The version is pinned. If a run cannot be read, `_collect_rows` sets a row warning and counts fewer rows, so the gate fails (no false pass). |
| The gate and the summary table disagree. | The gate uses the same `ExperimentSummary` objects as the table (`_to_experiment_summaries`, `ExperimentSummary.add_row`). Integration tests check the Score and Errors columns and the gate result on the same run. |
| `main` changes the rows or the summary again before this PR merges. | The plan starts with a merge of `main` and checks that `_collect_rows`, `_to_experiment_summaries`, and `src/airedale/summary.py` are the same as on the base commit. |
| The engine table becomes wrong after a later engine change. | `AGENTS.md` gets a rule to update the table with each engine change. The table uses the Codex rules of `0a25ea0`, and the README section "Codex built-in tools" stays the single place for the Codex tool groups. |
| A script depends on exit `0` after a Ctrl+C. | A cancelled run is not a success. The README exit code table shows the change. |
| The CI recipe does not work on a clean runner. | The recipe uses `uv run --frozen airedale`. A manual check runs it before merge (section 5.3). |

## 5. Verification and acceptance criteria

### 5.1 Tests

<details>
<summary>Test list</summary>

`tests/test_cli.py`. Most tests replace `airedale.experiment.run_experiments` with a fake that returns `ExperimentRunSummary` objects with `rows` (made with a small `row(value)` helper, as in `tests/test_summary.py`) and `expected_rows`. Below, "scores `[a, b]`" means 1 row with an evaluation value for each score.
1. Parser: the `--min-score` default is `None`. `0`, `0.8`, and `1` are accepted.
2. Parser: `-0.1`, `1.1`, `nan`, `inf`, and `abc` cause `SystemExit` with code `2`.
3. No flag, low scores and a task error: exit `0`.
4. Flag `0.8`, all cell means `>= 0.8`: exit `0`, and `stderr` has `score gate: all`.
5. Flag `0.8`, one cell mean below `0.8`: exit `3`, and `stderr` names the cell.
6. All repetitions are used: scores `[0.9, 0.3]`, flag `0.8`: exit `3`.
7. Mean of all repetitions: scores `[1.0, 0.6]`, flag `0.8`: exit `0`.
8. Exact threshold: scores `[0.8, 0.8, 0.8]`, flag `0.8`: exit `0`.
9. Missing score (1 row with a task error, among 3 rows): exit `3`.
10. Empty summary list (not a dry run), with the flag: exit `3`.
11. `--dry-run` with the flag: exit `0`.
12. The fake raises `EvaluationInterrupted`: exit `130`, with and without the flag.

`tests/test_score_gate.py` (new), unit tests on `check_scores` and `format_report` with `ExperimentRunSummary` objects:
1. Pass: 3 rows with values `0.9`, `0.8`, `0.85`, and `expected_rows = 3`, with `min_score = 0.8`.
2. Mean below: values `[0.9, 0.3]`, `expected_rows = 2`.
3. Error rows: 1 row of each kind that `ExperimentSummary.add_row` counts as an error (a task error, no evaluation, an evaluation error, a `None` value, a `bool` value, a value of `1.5`), each among 2 good rows. Each cell fails, and its report line says `1 of 3 repetitions have no score`.
4. Row warning: a summary with good rows and `row_warning` set fails, and the report line has the warning text.
5. Fewer rows than expected: 1 good row with `expected_rows = 3` fails with `1 of 3 repetitions were counted`.
6. Empty input: no result, and the report line is `no cell ran; --min-score needs scores`.

`tests/test_score_gate.py`, integration tests that run the real ddtrace experiment through the `run_cell` fixture with `runs = 3` (as `TestMultiRun` in `tests/test_summary.py` does), then give the same `ExperimentRunSummary` to `render_summary(_to_experiment_summaries([summary]))` and to `check_scores`:
7. Values `0.9`, `0.8`, `0.7`: the table shows `Runs 3`, `Score 0.80`, `Errors 0`; the gate passes with `0.8` and fails with `0.85`. The float mean is `0.7999999999999999`, so this case also checks the `1e-9` tolerance.
8. The evaluator raises in the second run (values `0.9`, an evaluator error, `0.9`): the table shows `Score 0.90` and `Errors 1`; the gate fails with `1 of 3 repetitions have no score`.
9. The runner raises in the second run (a task error): the table shows `Errors 1`; the gate fails with `1 of 3 repetitions have no score`.
10. A partial result: a fake experiment returns only a top-level `rows` list with 1 row for `runs = 3` (as `test_run_cell_passes_warning_to_cell_summary` in `tests/test_experiment.py` does): the table shows `Runs 1`; the gate fails with `1 of 3 repetitions were counted`.
11. An unreadable run: a fake experiment returns 3 runs, and 1 of them has an unsupported shape: the table shows the warning line; the gate fails with the same warning text.

`tests/test_experiment.py`. The `run_experiments` tests replace `managed_servers`, `enable_llmobs`, and `dataset_module.get_or_create_dataset` with fakes, as the existing `_spy` helper does (`tests/test_experiment.py:374-394`). The tests that send a real SIGINT use `signal.raise_signal(signal.SIGINT)`. They run on all platforms, also in the Windows CI job.
1. `_run_cell` sets `expected_rows` to `runs`: with a fake experiment (as `test_run_cell_passes_warning_to_cell_summary` does) and `runs = 3`, `expected_rows == 3`.
2. The existing tests of `_collect_rows` (`TestCollectRows`) and of the summary (`tests/test_summary.py`) still pass without changes.
3. SIGINT during startup: the fake `managed_servers.__aenter__` sends SIGINT and returns without an `await`. `run_experiments` raises `EvaluationInterrupted`, `_run_cell` is never called, and the fake `__aexit__` ran.
4. SIGINT, then a startup error: the fake `__aenter__` sends SIGINT, then raises `RuntimeError` with a marker text. `run_experiments` raises `EvaluationInterrupted`, `stderr` has `RuntimeError` and not the marker, and `_run_cell` is never called.
5. Startup error without SIGINT: the `RuntimeError` propagates, as today.
6. SIGINT during the matrix: the fake `_run_cell` sends SIGINT, then waits for an event that is never set. `run_experiments` raises `EvaluationInterrupted`, and the fake `__aexit__` ran.
7. No new cell after a request: `jobs = 1` and 2 cells. The first fake `_run_cell` sends SIGINT and returns at once. The second `_run_cell` is never called, and `run_experiments` raises `EvaluationInterrupted`.
8. The SIGINT handler that was there before the run is there again after the run (`signal.getsignal(signal.SIGINT)`).
9. A cell that cancels itself, without a signal: `jobs = 2` and 2 cells. The first fake `_run_cell` raises `asyncio.CancelledError`. The second waits for an event that is never set; in its `finally` block, it waits once more (`await asyncio.sleep(0.01)`), then writes "cell 2 cleanup" to a list. The fake `managed_servers.__aexit__` writes "teardown" to the same list. `run_experiments` raises `EvaluationInterrupted`, and the list is `["cell 2 cleanup", "teardown"]`.
10. SIGINT in the last cell: `jobs = 1` and 1 cell. The fake `_run_cell` sends SIGINT and returns a summary at once, without an `await`, so the matrix completes before the cancel runs. `run_experiments` raises `EvaluationInterrupted`.
11. SIGINT during cleanup: the matrix completes, then the fake `managed_servers.__aexit__` sends SIGINT. `run_experiments` raises `EvaluationInterrupted`.
12. A cell that fails with `--fail-fast`: as test 9, but the first fake `_run_cell` raises `ExperimentTaskError`. `run_experiments` raises the same `ExperimentTaskError` (the `--fail-fast` path does not change), and the list is `["cell 2 cleanup", "teardown"]`.
13. SIGINT, then a group that holds a cancellation: the fake `_run_cell` sends SIGINT, then raises `BaseExceptionGroup(marker, [ValueError(marker), asyncio.CancelledError()])`. `run_experiments` raises `EvaluationInterrupted`, and `stderr` does not have the marker.
14. Force-quit after SIGINT: a synchronous test runs `asyncio.run(run_experiments(...))`. The fake `managed_servers.__aenter__` sends SIGINT, then raises `KeyboardInterrupt`. The test checks that `KeyboardInterrupt` leaves `asyncio.run` (`pytest.raises(KeyboardInterrupt)`). A second case raises `BaseExceptionGroup("x", [KeyboardInterrupt()])`, and the test checks that the group leaves `asyncio.run`.
15. `_is_force_quit`: true for `KeyboardInterrupt()`, `SystemExit()`, and `BaseExceptionGroup("x", [ValueError(), KeyboardInterrupt()])`; false for `ValueError()`, `asyncio.CancelledError()`, and `BaseExceptionGroup("x", [ValueError(), asyncio.CancelledError()])`.
16. SIGINT with 2 cells that each have an awaited cleanup: `jobs = 2`. The first fake `_run_cell` sends SIGINT, then waits for an event that is never set; its `finally` block writes "cell 1 cleanup". The second waits for an event that is never set; its `finally` block waits 2 times (`await asyncio.sleep(0.05)`), then writes "cell 2 cleanup". The fake `managed_servers.__aexit__` writes "teardown". `run_experiments` raises `EvaluationInterrupted`, and "cell 1 cleanup" and "cell 2 cleanup" are both in the list before "teardown". Without the `cancelling()` check, "cell 2 cleanup" is missing. The test also checks that no warning of `_stop_cells` is in `stderr` (the cleanup took less than the grace period).
17. 1 cell that catches 1 cancel: `CELL_CLEANUP_GRACE_SECONDS` is set to `0.2`, `jobs = 1`, and the matrix has only this cell. The fake `_run_cell` sends SIGINT, catches `CancelledError` 1 time without raising it again, waits for an event that is never set, and writes "cell cleanup" in its `finally` block. `run_experiments` raises `EvaluationInterrupted` within 2 seconds, "cell cleanup" is in the list before "teardown", and `stderr` has the "did not stop ... cancelling again" warning with the name of the cell.
18. 1 cell that catches every cancel: `CELL_CLEANUP_GRACE_SECONDS` is set to `0.2`, `jobs = 1`, and the matrix has only this cell. The fake `_run_cell` sends SIGINT, then catches each `CancelledError` in a loop until a test event is set. `run_experiments` raises `EvaluationInterrupted` within 2 seconds, "teardown" is in the list, and `stderr` has both warnings of `_stop_cells`. Then the test sets the event, so the task ends before the test loop closes. With a single cell, this test fails (it waits forever) if the code waits for the gather instead of the `stop_requested` event.
19. The same 2 cases without a signal, on the `--fail-fast` path of test 12 (the first cell raises `ExperimentTaskError`): the run raises the same `ExperimentTaskError` within 2 seconds in both cases, and "cell 2 cleanup" is in the list before "teardown" for the cell that catches 1 cancel.

`tests/test_mcp.py`, next to the existing `TestManagedMcpServerTermination` tests (`tests/test_mcp.py:384-431`), skipped on Windows like them. Each test starts real processes through `ManagedMcpServer.__aenter__`, with `_is_healthy` replaced by a fake. In tests 1 to 3, the process is `sys.executable -c "import time; time.sleep(60)"`, and the fake returns `False`. Tests 4 and 5 check that a child exited with a file lock: the child takes `fcntl.flock(LOCK_EX)` on a file in `tmp_path`, and the test can take the same lock (`LOCK_EX | LOCK_NB`) only after the child exited. This check also works when the child stays a zombie, because a process closes its files when it exits.
1. Health timeout: `MANAGED_MCP_HEALTH_TIMEOUT_SECONDS` is set to `0.3` and `MANAGED_MCP_HEALTH_POLL_SECONDS` to `0.05`. `__aenter__` raises the timeout `RuntimeError`, the process has a `returncode` (it is stopped and reaped), and the pipe readers are stopped (`_drain_tasks == []`).
2. Cancel during the health wait: `__aenter__` runs in a task, and the test cancels the task after `process` is set. The task raises `asyncio.CancelledError`, and the process is stopped and reaped.
3. Process that exits during startup: the child exits at once. `__aenter__` raises the existing "process died" `RuntimeError`, as today, and the pipe readers are stopped.
4. Launcher that exits, with a child that stays: the launcher starts a child in the same process group (`subprocess.Popen`), waits until the child holds the lock, then exits. The fake `_is_healthy` returns `False`. `__aenter__` raises the "process died" `RuntimeError`, and the test can take the lock within 5 seconds.
5. Child that ignores SIGTERM: `MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS` is set to `0.3`. The launcher stops on SIGTERM. Its child ignores SIGTERM (`signal.SIG_IGN`) and holds the lock. The fake `_is_healthy` returns `False` at the first call (before the start), then `True`, so `__aenter__` returns. When the `async with` block ends, `__aexit__` sends SIGTERM, then SIGKILL to the group. The test can take the lock within 5 seconds, and the log has the "forcing kill" warning.
6. The existing flooding-child test (`tests/test_mcp.py:394-431`) still passes without changes.

</details>

Commands:

```bash
uv run pytest tests/test_cli.py tests/test_score_gate.py tests/test_experiment.py
uv run pytest
uv run ruff format --check .
uv run ruff check --no-fix .
uv run pyright
```

### 5.2 Acceptance criteria

Tags: `unit test` = a test in section 5.1 passes; `integration test` = a test in section 5.1 that runs the real ddtrace experiment passes; `docs check` = the Reviewer compares the text with the cited code lines; `manual check` = the Implementer runs the check in section 5.3 and writes the result in the PR; `CI` = the required CI checks pass; `review` = the Reviewer checks it in the diff.

- [ ] `unit test` `--min-score` accepts only finite values in `[0, 1]`; other values exit `2`.
- [ ] `unit test` Without `--min-score`, exit codes `0`, `1`, and `2` do not change for completed runs.
- [ ] `unit test` With `--min-score`, the gate uses the scores of all repetitions; the `[0.9, 0.3]` case exits `3`.
- [ ] `unit test` An error row of each kind (a task error, no evaluation, an evaluation error, a value that is not a number in `[0, 1]`), a row warning, fewer rows than `expected_rows`, or an empty matrix makes the gate exit `3`.
- [ ] `unit test` `--dry-run` with `--min-score` exits `0`.
- [ ] `unit test` An interrupted run exits `130`, with and without the flag.
- [ ] `unit test` A SIGINT during startup, also when startup returns without an `await`, stops the run before any cell starts; cleanup runs.
- [ ] `unit test` A SIGINT followed by a startup error gives `EvaluationInterrupted`, and `stderr` has no raw error text.
- [ ] `unit test` A startup error without SIGINT propagates as before.
- [ ] `unit test` A SIGINT during the matrix cancels it, and no new cell starts after the request; cleanup runs.
- [ ] `unit test` After a SIGINT, each cell finishes its awaited cleanup before the shared teardown: a cell gets no second cancel while it cleans up.
- [ ] `unit test` After a real SIGINT, the wait on the cells ends and `_stop_cells` starts, also when the matrix has only 1 cell and it catches every cancel.
- [ ] `unit test` A cell that catches 1 cancel gets a second cancel only after `CELL_CLEANUP_GRACE_SECONDS`, and it ends before the shared teardown; a cell that catches every cancel does not keep `run_experiments` waiting longer than 2 grace periods; both cases write a warning with the cell name, with and without a SIGINT.
- [ ] `CI` The SIGINT tests of `tests/test_experiment.py` pass on Linux and in the Windows CI job, so exit `130` holds on both.
- [ ] `unit test` A SIGINT during the last cell, which returns before the cancel runs, gives `EvaluationInterrupted`.
- [ ] `unit test` A SIGINT during cleanup, after the matrix finished, gives `EvaluationInterrupted`.
- [ ] `unit test` The previous SIGINT handler is restored after the run.
- [ ] `unit test` All cells end before the shared teardown, when 1 cell cancels itself and when 1 cell fails with `--fail-fast`; the `--fail-fast` error is unchanged.
- [ ] `unit test` A SIGINT followed by a `BaseExceptionGroup` that holds a cancellation gives `EvaluationInterrupted`, and `stderr` has no raw error text.
- [ ] `unit test` A force-quit (`KeyboardInterrupt`, or a group that holds one) after a SIGINT leaves `asyncio.run` unchanged.
- [ ] `unit test` A managed server that times out, or is cancelled, during startup has its process stopped and reaped, and the error propagates.
- [ ] `unit test` The child of a launcher that exited is stopped, and a child that ignores SIGTERM is stopped with SIGKILL.
- [ ] `review` `ManagedMcpServer.__aenter__` does not catch `KeyboardInterrupt`.
- [ ] `integration test` On the same real ddtrace run with 3 repetitions, the Score, Errors, and Runs columns of the table and the gate result agree: a cell with an evaluator error or a task error shows `Errors 1` and fails the gate, and a partial result shows fewer Runs and fails the gate.
- [ ] `unit test` `_run_cell` sets `expected_rows` to `runs`.
- [ ] `review` `_collect_rows`, `_to_experiment_summaries`, `ExperimentRunSummary.rows`, `row_warning`, and `src/airedale/summary.py` do not change compared with `0a25ea0` (the same as `e2b6d18` for these files), and the existing tests in `TestCollectRows` and `tests/test_summary.py` pass without changes.
- [ ] `review` `src/airedale/harness/codex.py` does not change compared with `0a25ea0`, and the README section "Codex built-in tools" (`README.md:277-291`) stays as it is.
- [ ] `docs check` The README engine table matches `claude.py:283-294` and `:1048-1053`, `codex.py:88`, `:123-128`, `:140-168`, `:181-230`, and `:336-338`, and `pi.py:98-100`, `:199`, and `:836-841` (all on `0a25ea0`).
- [ ] `docs check` `README.md` and `AGENTS.md` list the same 5 exit codes, the same gate rules, and the same interrupt rules.
- [ ] `docs check` The "Run in CI" section has the 8 subsections in section 2.5, with the 30-minute and 2-hour cache times. Each command starts with `uv run --frozen airedale`; no command runs a bare `airedale`.
- [ ] `manual check` The recipe `pyproject.toml` resolves with `uv lock`, and `uv run --frozen airedale --help` works.
- [ ] `docs check` The repository files and the PR text contain no internal tracker keys or URLs.
- [ ] `CI` `ruff format`, `ruff check`, `pyright`, and `pytest` pass on all supported Python versions, including the Python blocks in Markdown files.

### 5.3 Manual recipe check

This check needs network access, so it is not part of CI. It runs after the push, because `uv lock` fetches the commit from GitHub: an unpushed commit cannot be resolved. In an empty temporary directory, write the recipe `pyproject.toml` with the commit of the pushed PR head. Then run `uv lock` and `uv run --frozen airedale --help`. If the recipe needs a fix, push the fix, and run the check again on the new head before the result is reported. If `uv lock` fails because a dependency is a pre-release, add `[tool.uv] prerelease = "allow"` to the recipe (Airedale's own `pyproject.toml:53-56` sets it), with a comment that says why. If `uv lock` works without it, do not add it.

### 5.4 Review requirements

- Reviewer: the standard review of the PR, with the `docs check` items. Required.
- Adversarial Reviewer: not required. The gate is opt-in. The only changes for existing users are the exit code after a Ctrl+C, and the stop of a managed server process that fails to start.
- Romain: approves this design, then the plan, and merges the PR.
