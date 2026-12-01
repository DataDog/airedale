# Per-engine scenario limits, CI recipe, and `--min-score` exit gate

## 1. Problem statement and why it matters

Airedale runs a `model × scenario × task` matrix and scores each run. Two problems stop users from trusting the results and from using Airedale in CI.

### 1.1 The scenario limits do not work the same way on each engine, and the docs do not say so

A scenario has 3 limits: `allowed_builtin_tools`, `max_turns`, and `effort`. The README describes them as general settings. On `main` (`70deee5`), each engine handles them differently:

| Limit | Claude (`anthropic/` models) | Codex (`openai/` models) | Pi (`harness = "pi"`) |
|---|---|---|---|
| `allowed_builtin_tools` | Applied: the tools are pre-approved under the `dontAsk` permission mode (`src/airedale/harness/claude.py:283`). | Not applied: Codex keeps its own built-in tools. | Applied: the list becomes `--tools`. |
| `max_turns` | Applied: SDK `max_turns` (`claude.py:292`). | Not applied: Codex has no turn cap. The value only shows as `max_iterations` in the agent manifest (`base.py:469`). | Applied: the runner stops pi above the cap (`pi.py:98-100`). |
| `effort` | Applied: `low`, `medium`, `high`, `xhigh`, `max`; another value makes the run fail (`claude.py:1048-1053`). | Not applied: `codex.py:159-183` sends no effort. | Applied as `--thinking`: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; another value logs a warning (`pi.py:199`, `:836-841`). |

The Codex `effort` gap is an omission in the runner code, not a limit of the SDK: in `openai-codex` 0.171.0, `AsyncThread.run()` accepts `effort: ReasoningEffort` (`openai_codex/api.py:687-712`). The SDK has no turn cap parameter on `run()`; a cap needs `thread.turn()` and an interrupt.

The README lists only `low` / `medium` / `high` for `effort` (`README.md:257`) and has no Codex caveat. `AGENTS.md:142` says that effort is "passed to the SDKs".

**Why it matters.** The main use of Airedale is to compare providers. When an `openai/` cell and an `anthropic/` cell of the same scenario run with different limits, the score difference can come from the limits and not from the model. Users cannot see this from the docs.

### 1.2 The CLI cannot be used as a CI gate

A CI job needs an exit code that fails when quality drops. Today:

1. **The exit code ignores the scores.** After `run_experiments` returns, `src/airedale/cli.py:163` always returns `0`. Without `--fail-fast`, a run where tasks fail also exits `0` (`src/airedale/experiment.py:295`).
2. **The easy data source is wrong for repeated runs.** `ExperimentRunSummary.rows` comes from `result["rows"]` (`experiment.py:305`). This holds only the first repetition (ddtrace `_build_result`). `result["runs"]` holds all repetitions. A gate on `rows` can pass when later repetitions fail.
3. **A Ctrl+C can exit `0`.** A first Ctrl+C during the matrix discards the results and returns normally, so the CLI exits `0` (`experiment.py:184-186`). A Ctrl+C during startup (workspaces and managed MCP servers) is lost: the handler only cancels `matrix_task`, which does not exist yet (`experiment.py:130-142`, `:173`). The matrix then runs, and the CLI exits `0`.
4. **The cleanup can be incomplete.** This happens with or without a Ctrl+C:
   - When a managed MCP server does not become healthy in time, `ManagedMcpServer.__aenter__` raises (`src/airedale/mcp.py:983-985`) but does not stop the process that it started (`mcp.py:951`). `managed_servers` registers the teardown only after `__aenter__` returns (`mcp.py:1068-1070`), so `__aexit__` does not run. The same is true when `__aenter__` is cancelled.
   - `_terminate` signals the process group only while the launcher process runs (`mcp.py:1044-1049`). When the launcher already exited (for example a wrapper that starts the real server and exits), or when it stops on SIGTERM but a child ignores SIGTERM, the children in the group get no signal (or no SIGKILL), and they stay alive.
   - When one cell ends the matrix early (an error with `--fail-fast`, or a cancel of that cell only), `asyncio.gather` gives the error at once but does not stop the other cells (`experiment.py:173-175`). Those cells can still run while the workspaces and the managed servers are removed.
5. **There is no CI recipe.** The README does not explain the runner network, the secrets, the credential cache times, or the exit codes (`README.md:560` lists only `0`, `1`, `2`).

**Why it matters.** Without a score-based exit code, a CI job cannot block a regression. A gate that reads only the first repetition, or that exits `0` after a cancelled job, gives a false pass. A false pass is worse than no gate, because users then trust a broken result. A server process that stays alive after a failed or cancelled run can keep its port, so the next run on the same CI runner can fail or connect to the old server. A cell that still runs while its workspace is removed can fail in ways that hide the real error.

### 1.3 Scope

In scope:
- Docs for the 3 limits on each engine, in `README.md` and `AGENTS.md`.
- A CI recipe in `README.md`.
- An opt-in `--min-score` flag that uses the scores of all repetitions, and an interrupt exit code that is always `130`.
- A complete cleanup: no cell runs, and no process of a managed MCP server stays alive, when `run_experiments` ends. This includes a server that fails or is cancelled during startup, and the children of a launcher that already exited.

Not in scope:
- Changes to the Codex engine (`src/airedale/harness/codex.py`). [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31) owns them (see section 3.1).
- Changes to the summary table, `rows`, counts, or score columns. [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39) owns them.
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

**Data collection.** `_run_cell` keeps the evaluator that it builds in a local variable. A new function, `_collect_scores(result, evaluator_name)`, reads each `run.rows` in `result["runs"]` (ddtrace `ExperimentRun` objects) and gives 1 entry per repetition:
- the `value` of the evaluation named `evaluator_name` (`rubric_score` or `decisions_rubric_score`), when it is a finite number;
- `None` (a missing score) when the row has a task error (`row["error"]["message"]` is set), when the evaluation is absent, when the evaluation has an error, or when the `value` is not a finite number (`bool` is not a number here).

When `result["runs"]` is absent or cannot be read, the function gives no entries. It never reads `result["rows"]`. The result goes into a new field, `ExperimentRunSummary.scores`. The `rows` field does not change, so the summary table does not change.

**Rules.**

| Case | Result |
|---|---|
| Each cell has at least 1 score, no missing score, and a mean `>= X - 1e-9` | Exit `0`. |
| A cell mean is below `X` | Exit `3`. |
| A cell has 1 or more missing scores (this includes task errors) | Exit `3`. |
| A cell has no entries (for example, `result["runs"]` is absent) | Exit `3`. |
| The matrix has no cells (the filters select nothing) | Exit `3`. |
| `--dry-run` | Exit `0`. The gate does not run, because no cell runs. |
| `--fail-fast` and an error | Exit `1`, as today. The gate does not run. |

The tolerance `1e-9` exists because a mean such as `(0.8 + 0.8 + 0.8) / 3` can be a little below `0.8` in float math. The `>=` comparison matches the rubric `pass_threshold` rule (`score >= threshold`, `src/airedale/scoring/rubric.py:167`).

**Report.** The gate writes lines to `stderr`, with the prefix `score gate:`: 1 line for each failed cell, then 1 result line. `stdout` keeps only the experiment URLs.

```text
score gate: FAIL anthropic/claude-sonnet-4-6 / default / task1: mean 0.60 < 0.80 (3 scored)
score gate: FAIL openai/gpt-4.1 / default / task1: 1 of 3 repetitions have no score
score gate: 2 of 4 cells failed (min score 0.80)
```

On success: `score gate: all 4 cells passed (min score 0.80)`. With no cell: `score gate: no cell ran; --min-score needs scores`.

**Interfaces.** In `src/airedale/experiment.py`:

```python
class EvaluationInterrupted(Exception):
    """The matrix run was interrupted (first Ctrl+C); cleanup is complete."""


@dataclass
class ExperimentRunSummary:
    # The existing fields stay. `rows` stays the first repetition (display is not changed here).
    scores: list[float | None] = field(default_factory=list)  # 1 entry per repetition, all runs
```

In a new module, `src/airedale/score_gate.py`:

```python
@dataclass(frozen=True)
class CellScore:
    model: str
    scenario: str
    task: str
    mean: float | None  # None when no repetition has a score
    scored: int
    missing: int
    passed: bool


def check_scores(summaries: Sequence[ExperimentRunSummary], min_score: float) -> list[CellScore]: ...


def format_report(results: Sequence[CellScore], min_score: float) -> list[str]: ...
```

A cell passes when `missing == 0`, `scored > 0`, and `mean >= min_score - 1e-9`.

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
- A Ctrl+C during the last cell, when the cell returns before the cancel runs. Then `matrix_task.cancel()` returns `False`, and the matrix completes normally, but the run is still interrupted.
- A Ctrl+C during cleanup, after the matrix finished.
- A Ctrl+C, then an error of any type, also a `BaseExceptionGroup` that holds a cancellation. The runners keep such groups (`src/airedale/safe_log.py:136`), and ddtrace raises them with `--fail-fast` (`tests/test_experiment_errors.py:319-342`). The only exception is a force-quit (see "Errors after a request").

**Mechanism.** `run_experiments` replaces `loop.add_signal_handler` with a Python-level SIGINT handler (`signal.signal`). This is the same pattern that `asyncio.Runner` uses for its own SIGINT handler. CPython runs a Python-level handler in the main thread, between 2 bytecode instructions, soon after the signal. So the handler sets its flag before the next check in the code runs. With `loop.add_signal_handler`, the callback is only queued, so a check can run before it. The handler is installed on all platforms, also on Windows, where `loop.add_signal_handler` does not exist (see section 3.5).

The handler does only 3 things, all safe in a signal handler:
1. It sets `shutdown_requested = True`.
2. It restores `signal.default_int_handler`, so a second Ctrl+C raises `KeyboardInterrupt` (force-quit, exit `130`).
3. It calls `loop.call_soon_threadsafe(_stop_matrix)`. `_stop_matrix` runs in the event loop: it writes the existing message ("Interrupt received - cancelling in-flight runs ..."), and cancels `matrix_task` when it exists and is not done.

**No new work after a request.** `run_experiments` checks `shutdown_requested` at 2 points. These checks stop new work; they do not decide the exit code (the rule above does).
1. **After startup, before the matrix.** Inside the `async with` block, before `matrix_task` is created. When the flag is set, no matrix is created.
2. **At the start of each cell.** In `_bounded`, after the semaphore is acquired and before `_run_cell`. When the flag is set, the cell raises `asyncio.CancelledError`, so it does not start.

The second check closes the gap where a signal comes just after the first check: `_bounded` runs only after a new function entry, and the handler runs at the latest there.

**All cells end before the cleanup.** `run_experiments` keeps the task of each cell (`cell_tasks`), and `matrix_task` is `asyncio.gather(*cell_tasks)`. `asyncio.gather` gives the first error of a cell at once and does not stop the other cells; this is also true when one cell is cancelled alone. So a `finally` block, inside the `async with` block, cancels each cell task that still runs **and has no cancel request yet** (`not task.done() and task.cancelling() == 0`), then waits for all of them (`asyncio.gather(*cell_tasks, return_exceptions=True)`) before the workspaces and servers close. The `task.cancelling() == 0` check is necessary: after a Ctrl+C, `matrix_task.cancel()` already sent 1 cancel to each cell, and the gather ends as soon as the first cell has ended. A second cancel would then stop a slower cell in the middle of its own cleanup (a local check with 2 cells, on Python 3.12 and 3.14, showed exactly this). A cell that ignored its first cancel has `cancelling() == 0` again, so it gets a new one. This applies on every path out of the matrix: a normal end, a Ctrl+C, a cell that cancels itself, and the first error with `--fail-fast`.

**Errors after a request.** After a recorded request, any `BaseException` that leaves the `async with` block counts as an interrupt, not as a runtime error. Examples: a managed MCP server that times out during startup (`src/airedale/mcp.py:964-985`), or a `BaseExceptionGroup` that holds a cancellation. After cleanup, `run_experiments` writes 1 line, `Error after the interrupt: <summary>`, where `<summary>` is `exception_summary(error)` (types and place only, never the raw text, `src/airedale/safe_log.py:33`). A force-quit is not changed: `KeyboardInterrupt`, `SystemExit`, and a group that holds one of them are raised again (`error.subgroup((KeyboardInterrupt, SystemExit))` is not `None` for such a group). Without a recorded request, errors propagate as today.

**End of the run.** When `shutdown_requested` is true, or when the matrix was cancelled without a recorded request (for example, a cell that cancels itself), `run_experiments` writes "Evaluation interrupted; partial results discarded." as today, then raises `EvaluationInterrupted` instead of `return summaries` (`experiment.py:184-186`). The `finally` block restores the SIGINT handler that was there before.

```python
async def run_experiments(config: ExperimentConfig) -> list[ExperimentRunSummary]:
    # Only the interrupt and cleanup parts are shown. The other parts do not change.
    loop = asyncio.get_running_loop()
    shutdown_requested = False
    matrix_cancelled = False
    matrix_task: asyncio.Future[list[ExperimentRunSummary]] | None = None

    def _stop_matrix() -> None:
        # Runs in the event loop, so it can write to stderr and cancel safely.
        print("\nInterrupt received - cancelling in-flight runs ...", file=sys.stderr, flush=True)
        if matrix_task is not None and not matrix_task.done():
            matrix_task.cancel()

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
                    cell_tasks = [asyncio.ensure_future(_bounded(cell)) for cell in matrix]
                    matrix_task = asyncio.gather(*cell_tasks)
                    try:
                        summaries = list(await matrix_task)
                    except asyncio.CancelledError:
                        matrix_cancelled = True
                    finally:
                        # `gather` does not stop the other cells when 1 cell fails or is cancelled alone.
                        # A cell that already has a cancel request is not cancelled again: that would
                        # stop it in the middle of its own cleanup.
                        for task in cell_tasks:
                            if not task.done() and task.cancelling() == 0:
                                task.cancel()
                        await asyncio.gather(*cell_tasks, return_exceptions=True)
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


def _is_force_quit(error: BaseException) -> bool:
    """Return true for a second Ctrl+C (or an exit request), also inside an exception group."""
    if isinstance(error, BaseExceptionGroup):
        return error.subgroup((KeyboardInterrupt, SystemExit)) is not None
    return isinstance(error, (KeyboardInterrupt, SystemExit))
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
| While cells run | `matrix_task` is cancelled. Cells that wait for the semaphore do not start. All cells end, then cleanup runs. | `130` |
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
   - `max_turns` row: "Default outer agent loop cap (default `64`). Not applied by every engine: see [Engine support for scenario limits](#engine-support-for-scenario-limits)."
   - `effort` row: replace `"low"` / `"medium"` / `"high"` with "Reasoning effort hint (default `"medium"`). The valid values depend on the engine: see [Engine support for scenario limits](#engine-support-for-scenario-limits)."
   - `allowed_builtin_tools` row: add the same link.
2. **Scenario fields table (`README.md:271-273`).** Add the same link to the 3 rows.
3. **New subsection after the scenario fields table: `#### Engine support for scenario limits`.**

   | Field | Claude (`anthropic/` models, native) | Codex (`openai/` models, native) | Pi (`harness = "pi"`) |
   |---|---|---|---|
   | `allowed_builtin_tools` | Applied. The tools are pre-approved under the `dontAsk` permission mode; other built-in tools cannot run. Omitted = the full Claude built-in set. | **Not applied.** Codex keeps its own built-in tools. The value is informational. | Applied. The list becomes `--tools` (Claude names are mapped to pi names). |
   | `max_turns` | Applied (SDK `max_turns`). | **Not applied.** Codex has no turn cap. The value only shows as `max_iterations` in the LLM Observability agent manifest. | Applied. The runner stops pi when the turns go above the cap. |
   | `effort` | Applied. Values: `low`, `medium`, `high`, `xhigh`, `max`. Another value makes the run fail. | **Not applied.** Codex uses its default reasoning effort. | Applied as `--thinking`. Values: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`. Another value logs a warning, and pi uses its default. |

   Then 1 paragraph: "Because of the Codex gaps, an `openai/` cell and an `anthropic/` cell of the same scenario do not run with the same limits. Compare their scores with care."
4. **CLI reference (`README.md:540-560`).**
   - Add the line `--min-score X  exit 3 when a cell's mean score (all repetitions) is below X (0 to 1)`.
   - Replace `Exit codes: 0 success, 1 runtime error, 2 configuration error.` with the exit code table from section 2.1, and 1 paragraph on the gate rules (mean per cell over all repetitions, a missing score or a task error fails the cell, no cell fails, `--fail-fast` exits `1` first, a Ctrl+C at any time during the run exits `130`).

</details>

<details>
<summary>AGENTS.md changes</summary>

1. **`AGENTS.md:141-142`** (`[defaults]` example comments): the `max_turns` comment becomes "outer agent loop cap (Claude, pi; not Codex)". The `effort` comment becomes "reasoning effort hint (Claude, pi; not Codex)".
2. **`AGENTS.md:209-223`** (notes): add 1 bullet, "Engine support for `max_turns` and `effort`", with the same facts as the README table. Add the rule: "When you change how an engine applies `allowed_builtin_tools`, `max_turns` or `effort`, update this bullet and the README table 'Engine support for scenario limits'."
3. **`AGENTS.md:388`** (pi note): keep it; it already matches the code.
4. **`AGENTS.md:452-503`** (module layout): add `score_gate.py  --min-score gate: mean score per cell over all repetitions`.
5. **`AGENTS.md:639-661`** (CLI contract): add the `--min-score X` line. Replace "Exit non-zero on config errors or when `--fail-fast` and a cell fails." with the exit code table and the gate rules. Add the interrupt rule: "The SIGINT handler is a Python-level handler that records each request. A request stops the matrix before it starts, and stops each cell before it starts. The handler is installed on all platforms. A recorded request always gives exit `130`, also when the cancel came too late, when the request came during cleanup, or when an error of any type follows (a force-quit stays a force-quit). All cell tasks are cancelled and awaited before the workspaces and the managed servers close."
6. **`AGENTS.md:469`** (module layout, `mcp.py`): add "stops the whole process group of a managed server (also after the launcher exited, and also when startup fails or is cancelled)".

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
3. `src/airedale/experiment.py:125-189`: the interrupt handling, the cell tasks, and `_is_force_quit` in section 2.3.
4. `src/airedale/experiment.py:250-306`: `_collect_scores` and the `scores` field. `rows=` does not change.
5. `src/airedale/score_gate.py`: new module.
6. `src/airedale/mcp.py:933-1054`: the startup cleanup of `ManagedMcpServer.__aenter__`, `_terminate`, `_signal_group`, and the new `_wait_stopped` in section 2.3.
7. `README.md`, `AGENTS.md`: sections 2.4 and 2.5.
8. Tests: section 5.1.

## 3. Alternatives considered

### 3.1 Codex `effort` and `max_turns`: fix them here, or leave them to the Codex engine work

**Chosen:** this change does not touch `src/airedale/harness/codex.py`. It documents the current Codex gaps. [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31) owns the `effort` pass-through, the `max_turns` warning or cap, and the tool mapping. It updates the Codex column of the README table when it lands.

**Discarded: add the 1-line `effort` pass-through here.** DataDog/airedale#31 must already design the Codex turn cap (`thread.turn()` and `interrupt()`) and an effort check at config load. With the `effort` line here, the Codex behavior changes in 2 PRs, and the docs change 2 times. The SDK parameter exists (section 1.1), but the change also needs a Codex runner test with a fake client, and a check of the effort values: Codex accepts `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, and `ultra`, which is not the same set as Claude or pi. That is engine work, not docs and CLI work.

**Discarded: add a Codex `max_turns` warning here.** The warning is temporary if DataDog/airedale#31 adds a real cap, and it changes the same code.

### 3.2 Exit code for a failed gate

**Chosen:** `3`.

**Discarded: `1`.** `1` already means "runtime error". With `1`, a CI step cannot tell "the scores are low" from "Airedale crashed", so it cannot retry only on crashes.

**Discarded: `2`.** `2` means a configuration error or a bad flag, which a retry does not fix. A low score is a different result.

### 3.3 Score aggregation

**Chosen:** the mean of each cell over all its repetitions; each cell must pass.

**Discarded: read `result["rows"]` only.** It holds only the first repetition, so the gate passes when later repetitions fail (scores `[0.9, 0.3]` pass a `0.8` gate).

**Discarded: 1 mean over the whole matrix.** One bad cell is hidden by good cells.

**Discarded: each single repetition must pass.** Model output varies between runs. Repetitions exist to average this noise, so a check of each run fails too often for the same quality.

**Discarded: the rubric `assessment` (`pass` / `fail`) instead of the score.** The assessment uses a fixed threshold of `0.8`. A user cannot select a different threshold, and the mean of the scores gives more information than a count of passes.

### 3.4 Missing scores and task errors

**Chosen:** with `--min-score`, a missing score or a task error fails the cell, and no cell fails the gate. Without the flag, nothing changes.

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

### 3.6 CI recipe install model

**Chosen:** a uv project with a Git dependency at a fixed commit, a committed `uv.lock`, and `uv run --frozen airedale`.

**Discarded: `uvx --from git+https://github.com/DataDog/airedale@<commit> airedale`.** There is no lock file, so the other package versions can change between CI runs, and the scores are less comparable.

**Discarded: `uv sync`, then a bare `airedale`.** The console script is in `.venv/bin`, which is not on `PATH`. The command is not found on a clean runner.

## 4. Assumptions, constraints, and risks

### 4.1 Assumptions

- `ddtrace` stays pinned at 4.17.2. Its `result["runs"]` is a list of `ExperimentRun` objects with a `rows` attribute.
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
| A false pass in CI. | Scores come from all runs. A missing score, a task error, or no cell fails the gate. There is no fallback to `rows`. Unit tests cover each case. |
| A Ctrl+C or a CI cancel is lost, and the run exits `0`. | The handler sets the flag at once, and a recorded request always gives `130`, also when the cancel comes too late. The 2 checks stop the matrix and each cell before they start. Tests send a real SIGINT during startup, when startup fails, during the matrix, during the last cell, and during cleanup. |
| A managed server process stays alive after a failed or cancelled start, and keeps its port on the CI runner. | `ManagedMcpServer.__aenter__` stops its own process on an error or a cancel. Tests start a real child process and check that it is stopped and reaped. |
| A child of a server launcher stays alive after the launcher exited. | `_signal_group` signals the group also after the launcher exited, and `_terminate` waits until the group is empty, with SIGKILL if necessary. Tests start a launcher with a child, and check with a file lock that the child exited. |
| A SIGKILL reaches an unrelated process group with the same number. | The number is reserved while the group has members. `_terminate` sends SIGKILL only after it saw a live member of the group at the end of the grace period, so the time when the number can be free is a few microseconds. |
| A zombie process in the group (a parent that does not reap it, for example a container without an init process) keeps the group alive. | `_wait_stopped` has a time limit. `_terminate` then logs a warning and continues, so cleanup takes at most about 6 seconds more, and never hangs. |
| A cell still runs while its workspace and the managed servers close. | A `finally` block cancels and waits for all cell tasks before the `async with` block ends. Tests check the order: the cleanup of the other cell ends before the shared teardown. |
| A Ctrl+C during the last seconds of cleanup discards a complete result. | Accepted: the user asked to stop, and `130` says so. The README exit code table says that a Ctrl+C at any time gives `130`. |
| The SIGINT tests stop the test process. | While the test runs, the handler replaces the default SIGINT action, so the signal does not reach pytest. A test checks that the old handler is back after the run. |
| On Windows, a console Ctrl+C also reaches the child processes (agent CLIs, managed servers), and they can fail at once. | The rule covers it: after a recorded request, an error of any type counts as an interrupt, so the exit is still `130`. Windows is not a supported platform yet (`README.md:103`); the Windows CI job is not required, but a failure there is a regression. |
| A second cancel stops a cell in the middle of its cleanup. | The `finally` block cancels only cells without a cancel request. A SIGINT test with 2 cells checks that both cells finish their awaited cleanup before the shared teardown. |
| A Python-level handler runs at an unsafe time. | The handler only sets a bool, calls `signal.signal`, and calls `loop.call_soon_threadsafe`. The print and the cancel run in the event loop. `asyncio.Runner` uses the same pattern. |
| ddtrace changes the shape of `result["runs"]`. | The version is pinned. If the shape cannot be read, the scores are missing, so the gate fails (no false pass). |
| Merge conflict with the summary-display fix (DataDog/airedale#39), which also edits `_run_cell`. | This change adds a new `scores` field and does not change `rows`. A conflict is a few lines. |
| The engine table becomes wrong when the Codex engine work (DataDog/airedale#31) lands. | `AGENTS.md` gets a rule to update the table with each engine change. |
| A script depends on exit `0` after a Ctrl+C. | A cancelled run is not a success. The README exit code table shows the change. |
| The CI recipe does not work on a clean runner. | The recipe uses `uv run --frozen airedale`. A manual check runs it before merge (section 5.3). |

## 5. Verification and acceptance criteria

### 5.1 Tests

<details>
<summary>Test list</summary>

`tests/test_cli.py`. Most tests replace `airedale.experiment.run_experiments` with a fake that returns `ExperimentRunSummary` objects with set `scores`.
1. Parser: the `--min-score` default is `None`. `0`, `0.8`, and `1` are accepted.
2. Parser: `-0.1`, `1.1`, `nan`, `inf`, and `abc` cause `SystemExit` with code `2`.
3. No flag, low scores and a task error: exit `0`.
4. Flag `0.8`, all cell means `>= 0.8`: exit `0`, and `stderr` has `score gate: all`.
5. Flag `0.8`, one cell mean below `0.8`: exit `3`, and `stderr` names the cell.
6. All repetitions are used: scores `[0.9, 0.3]`, flag `0.8`: exit `3`.
7. Mean of all repetitions: scores `[1.0, 0.6]`, flag `0.8`: exit `0`.
8. Exact threshold: scores `[0.8, 0.8, 0.8]`, flag `0.8`: exit `0`.
9. Missing score (`None` in `scores`): exit `3`.
10. Empty summary list (not a dry run), with the flag: exit `3`.
11. `--dry-run` with the flag: exit `0`.
12. The fake raises `EvaluationInterrupted`: exit `130`, with and without the flag.

`tests/test_score_gate.py` (new): `check_scores` and `format_report` for pass, fail, missing, and empty input.

`tests/test_experiment.py`. The `run_experiments` tests replace `managed_servers`, `enable_llmobs`, and `dataset_module.get_or_create_dataset` with fakes, as the existing `_spy` helper does (`tests/test_experiment.py:266-286`). The tests that send a real SIGINT use `signal.raise_signal(signal.SIGINT)`. They run on all platforms, also in the Windows CI job.
1. `_collect_scores`, 2 runs of fake `ExperimentRun`-like objects (attribute `rows`): 1 entry per repetition across both runs.
2. `_collect_scores`: a task error, an evaluation error, a `None` value, a `bool` value, and a `nan` value each give `None`.
3. `_collect_scores`: a result without `runs` gives no entries.
4. SIGINT during startup: the fake `managed_servers.__aenter__` sends SIGINT and returns without an `await`. `run_experiments` raises `EvaluationInterrupted`, `_run_cell` is never called, and the fake `__aexit__` ran.
5. SIGINT, then a startup error: the fake `__aenter__` sends SIGINT, then raises `RuntimeError` with a marker text. `run_experiments` raises `EvaluationInterrupted`, `stderr` has `RuntimeError` and not the marker, and `_run_cell` is never called.
6. Startup error without SIGINT: the `RuntimeError` propagates, as today.
7. SIGINT during the matrix: the fake `_run_cell` sends SIGINT, then waits for an event that is never set. `run_experiments` raises `EvaluationInterrupted`, and the fake `__aexit__` ran.
8. No new cell after a request: `jobs = 1` and 2 cells. The first fake `_run_cell` sends SIGINT and returns at once. The second `_run_cell` is never called, and `run_experiments` raises `EvaluationInterrupted`.
9. The SIGINT handler that was there before the run is there again after the run (`signal.getsignal(signal.SIGINT)`).
10. A cell that cancels itself, without a signal: `jobs = 2` and 2 cells. The first fake `_run_cell` raises `asyncio.CancelledError`. The second waits for an event that is never set; in its `finally` block, it waits once more (`await asyncio.sleep(0.01)`), then writes "cell 2 cleanup" to a list. The fake `managed_servers.__aexit__` writes "teardown" to the same list. `run_experiments` raises `EvaluationInterrupted`, and the list is `["cell 2 cleanup", "teardown"]`.
11. SIGINT in the last cell: `jobs = 1` and 1 cell. The fake `_run_cell` sends SIGINT and returns a summary at once, without an `await`, so the matrix completes before the cancel runs. `run_experiments` raises `EvaluationInterrupted`.
12. SIGINT during cleanup: the matrix completes, then the fake `managed_servers.__aexit__` sends SIGINT. `run_experiments` raises `EvaluationInterrupted`.
13. A cell that fails with `--fail-fast`: as test 10, but the first fake `_run_cell` raises `ExperimentTaskError`. `run_experiments` raises the same `ExperimentTaskError` (the `--fail-fast` path does not change), and the list is `["cell 2 cleanup", "teardown"]`.
14. SIGINT, then a group that holds a cancellation: the fake `_run_cell` sends SIGINT, then raises `BaseExceptionGroup(marker, [ValueError(marker), asyncio.CancelledError()])`. `run_experiments` raises `EvaluationInterrupted`, and `stderr` does not have the marker.
15. Force-quit after SIGINT: a synchronous test runs `asyncio.run(run_experiments(...))`. The fake `managed_servers.__aenter__` sends SIGINT, then raises `KeyboardInterrupt`. The test checks that `KeyboardInterrupt` leaves `asyncio.run` (`pytest.raises(KeyboardInterrupt)`). A second case raises `BaseExceptionGroup("x", [KeyboardInterrupt()])`, and the test checks that the group leaves `asyncio.run`.
16. `_is_force_quit`: true for `KeyboardInterrupt()`, `SystemExit()`, and `BaseExceptionGroup("x", [ValueError(), KeyboardInterrupt()])`; false for `ValueError()`, `asyncio.CancelledError()`, and `BaseExceptionGroup("x", [ValueError(), asyncio.CancelledError()])`.
17. SIGINT with 2 cells that each have an awaited cleanup: `jobs = 2`. The first fake `_run_cell` sends SIGINT, then waits for an event that is never set; its `finally` block writes "cell 1 cleanup". The second waits for an event that is never set; its `finally` block waits 2 times (`await asyncio.sleep(0.05)`), then writes "cell 2 cleanup". The fake `managed_servers.__aexit__` writes "teardown". `run_experiments` raises `EvaluationInterrupted`, and "cell 1 cleanup" and "cell 2 cleanup" are both in the list before "teardown". Without the `cancelling()` check, "cell 2 cleanup" is missing.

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

Tags: `unit test` = a test in section 5.1 passes; `docs check` = the Reviewer compares the text with the cited code lines; `manual check` = the Implementer runs the check in section 5.3 and writes the result in the PR; `CI` = the required CI checks pass; `review` = the Reviewer checks it in the diff.

- [ ] `unit test` `--min-score` accepts only finite values in `[0, 1]`; other values exit `2`.
- [ ] `unit test` Without `--min-score`, exit codes `0`, `1`, and `2` do not change for completed runs.
- [ ] `unit test` With `--min-score`, the gate uses the scores of all repetitions; the `[0.9, 0.3]` case exits `3`.
- [ ] `unit test` A missing score, a task error, or an empty matrix makes the gate exit `3`.
- [ ] `unit test` `--dry-run` with `--min-score` exits `0`.
- [ ] `unit test` An interrupted run exits `130`, with and without the flag.
- [ ] `unit test` A SIGINT during startup, also when startup returns without an `await`, stops the run before any cell starts; cleanup runs.
- [ ] `unit test` A SIGINT followed by a startup error gives `EvaluationInterrupted`, and `stderr` has no raw error text.
- [ ] `unit test` A startup error without SIGINT propagates as before.
- [ ] `unit test` A SIGINT during the matrix cancels it, and no new cell starts after the request; cleanup runs.
- [ ] `unit test` After a SIGINT, each cell finishes its awaited cleanup before the shared teardown: a cell gets no second cancel while it cleans up.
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
- [ ] `unit test` `_collect_scores` reads `result["runs"]` and never reads `result["rows"]`.
- [ ] `review` `ExperimentRunSummary.rows` and the summary table do not change.
- [ ] `review` `src/airedale/harness/codex.py` does not change.
- [ ] `docs check` The README engine table matches `claude.py:283-294` and `:1048-1053`, `codex.py:159-183`, `pi.py:98-100`, `:199`, and `:836-841`, and `base.py:469`.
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
