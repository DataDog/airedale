# Design — revision 1

Tier: `Small`.

## Brief

- **Outcome:** `airedale` refuses a Codex cell with an unsupported `effort` value before it starts anything (managed MCP servers, LLM Observability, the dataset). Today each Codex cell fails one at a time, after all of these have started.
- **Decision:** a new function `runner_engine(model, scenario)` selects the engine. `create_runner` and a new check `check_cell_for_codex(model, scenario)` both use it. The check raises `ConfigError` (CLI exit code `2`). It runs before the `--dry-run` return.
- **Main risk:** the check and `create_runner` select different engines for one cell. The shared `runner_engine` function and a parametrized test that compares both remove this risk.

## Decisions

Each open decision of the issue has one selected option and its reason.

### Error type and CLI exit code: `ConfigError`, exit code `2`

- **Selected:** the check raises `ConfigError` (from `airedale.config`). The CLI maps it to exit code `2` (`src/airedale/cli.py:152-153`).
- **Reason:** an unsupported `effort` is a mistake in the configuration file, and exit code `2` is the code of all other configuration mistakes (bad TOML, unknown key, unknown harness). A script that calls `airedale` can then tell "your config is wrong" (`2`) from "a run failed" (`1`).
- **Compatibility:** `ConfigError` is a subclass of `ValueError` (`src/airedale/config/__init__.py:16`). Code and tests that catch `ValueError` continue to catch it.
- **Rejected:** `ValueError` (exit code `1`), as `check_scenario_for_pi` does. Reason: it gives the exit code of a failed run to a configuration mistake. The Pi check is not changed here (out of scope, see below).

### `--dry-run` behavior: the check runs before the `--dry-run` return

- **Selected:** `run_experiments` calls the Codex check after it builds the matrix and before `if dry_run:` (`src/airedale/experiment.py:136-138`). So `airedale <config> --dry-run` fails with exit code `2` when a selected Codex cell has an unsupported `effort`.
- **Reason:** the check is pure: it reads only the model and the scenario, with no file system, process or network access. Users run `--dry-run` to check a configuration, and the other configuration errors already make `--dry-run` fail (they are raised when the file is loaded). This check is the same kind of error.
- **Rejected:** after the `--dry-run` return, as the Pi check does. Reason: then `--dry-run` shows a matrix that cannot run and exits `0`. The Pi check stays after the return because it reads the file system (skill directories); it is not changed here.

### Shared engine-selection helper: `runner_engine(model, scenario)`

- **Selected:** add one function in `src/airedale/harness/__init__.py`:

  ```python
  Engine = Literal["pi", "claude", "codex"]

  def runner_engine(model: ModelSpec, scenario: ScenarioConfig) -> Engine:
      """Return the engine that runs this (model, scenario) cell."""
      if scenario.harness == HARNESS_PI:
          return "pi"
      if model.provider == "anthropic":
          return "claude"
      return "codex"
  ```

  `create_runner` calls `runner_engine` once and selects its branch from the result. The new check calls the same function.
- **Reason:** the rule that selects the engine is then written in one place. A future change to the rule (for example, a new provider) changes `create_runner` and the check together.
- **Rejected:** a copy of the `if` conditions in the check. Reason: the two copies can become different, and then a cell is checked for the wrong engine.
- **Rejected:** build a `CodexRunner` in the check and call `_check_before_probe`. Reason: it needs gateway and `cwd` arguments that are not known before the matrix runs, only to call `codex_effort`.

### Other decisions

- **Which cells are checked:** each unique `(model, scenario)` pair of the matrix (selected models × selected scenarios × selected tasks). Reason: these are the cells that will run. A pair that the `--model`, `--scenario` or `--task` filters remove is not checked, and an empty matrix (no task selected) checks nothing.
- **Error message:** `Scenario '<scenario>' cannot run with Codex for model '<model label>': unsupported Codex effort '<effort>' (expected one of: none, minimal, ...)`. Reason: the user must know which scenario and which model to fix. The text after the colon is the message of `codex_effort` (`src/airedale/harness/codex.py:123-128`), so the list of accepted values is not copied.
- **Order of the checks:** the Codex check runs first (before `--dry-run`), and the Pi check runs later (after `--dry-run`, at its current place). Reason: the two checks never apply to the same cell (`runner_engine` gives one engine per cell), so their order does not change which error the user sees for one cell.
- **The check in each run stays:** `CodexRunner._check_before_probe` (`src/airedale/harness/codex.py:281-282`) is not removed. Reason: code that builds a `CodexRunner` directly (tests, other callers) still gets the error.

## Constraints

- Do not change `CODEX_EFFORTS` or `codex_effort` (accepted values and message text stay the same).
- Do not change the behavior of `PiRunner` or `ClaudeRunner`, and do not move `check_scenario_for_pi`.
- Valid Codex cells and all non-Codex cells (`harness = "pi"`, or `native` with an `anthropic/` model) run as before, with the same runner objects.
- Unit tests run offline (no network, no Codex binary), as `AGENTS.md` requires.
- No new dependency.
- `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest` pass.

## Changes

1. `src/airedale/harness/__init__.py`: add `Engine` and `runner_engine` (above); make `create_runner` branch on `runner_engine(model, scenario)` (`:70-124`), with no change in what it returns; add `check_cell_for_codex(model, scenario)`. It returns when `runner_engine` is not `"codex"`. Otherwise it calls `codex_effort(scenario.effort)` and changes a `ValueError` into a `ConfigError` with the message above (`raise ... from error`). Add both functions to `__all__`.
2. `src/airedale/experiment.py`: after the matrix is built (`:129-134`) and before `if dry_run:` (`:136`), call `check_cell_for_codex` once for each unique `(model, scenario)` pair of the matrix, in matrix order.
3. `AGENTS.md`: next to "Pi checks before managed servers" (`:716`), add one line: the Codex `effort` check runs for each Codex cell of the matrix before `--dry-run`, LLM Observability, the dataset and managed servers, and raises `ConfigError`.
4. `README.md`: in the `effort` rows (`:257`, `:273`), add that an unsupported Codex value stops the experiment before it starts (exit code `2`, also with `--dry-run`).

## Acceptance criteria

Each criterion has a tag that tells how it is verified: `[unit test]`, `[CLI test]` (a test of `airedale.cli.main`), `[static check]` (ruff, pyright), or `[review]` (the Reviewer reads the diff).

- [ ] `[unit test]` A `native` scenario with `effort = "bogus"` and an `openai/` model makes `run_experiments` raise `ConfigError`, and the spy records no call to `managed_servers`, `enable_llmobs` or `get_or_create_dataset` (same spy as `TestPiScenarioRefusedBeforeStart`, `tests/test_experiment.py:365-395`).
- [ ] `[unit test]` The error message contains the scenario name, the model label and `unsupported Codex effort 'bogus'`.
- [ ] `[unit test]` With `dry_run=True`, the same configuration raises `ConfigError` and prints no matrix (checked with `capsys`).
- [ ] `[unit test]` A matrix with an `anthropic/` model and a `native` scenario with `effort = "bogus"` does not raise (`dry_run=True`): Claude cells are not checked.
- [ ] `[unit test]` A matrix with an `openai/` model and a `pi` scenario with `effort = "bogus"` does not raise from the Codex check (`dry_run=True`): Pi cells are not checked.
- [ ] `[unit test]` A configuration with both models and a `native` scenario with `effort = "bogus"` raises when both models are selected, and does not raise when the `models` filter selects only the `anthropic/` model.
- [ ] `[unit test]` A valid Codex `effort` (each value of `CODEX_EFFORTS`, and `None`) does not raise.
- [ ] `[unit test]` `runner_engine` returns `"pi"` for `harness = "pi"` with each provider, `"claude"` for `native` with `anthropic`, and `"codex"` for `native` with `openai`.
- [ ] `[unit test]` For each of these combinations, `create_runner` returns the runner class that `runner_engine` names (`PiRunner`, `ClaudeRunner`, `CodexRunner`). This test keeps the two in sync.
- [ ] `[CLI test]` `main([<config with an openai model and effort = "bogus">, "--dry-run"])` returns `2` and stderr starts with `error: Scenario`.
- [ ] `[unit test]` The existing tests of `CodexRunner._check_before_probe` (in `tests/test_harness_codex.py`) and of `check_scenario_for_pi` pass with no change.
- [ ] `[static check]` `uv run ruff check .`, `uv run ruff format --check .` and `uv run pyright` pass.
- [ ] `[review]` `create_runner` and `check_cell_for_codex` have no engine-selection condition of their own; both use `runner_engine`.
- [ ] `[review]` `AGENTS.md` and `README.md` describe the new check, its exit code and its `--dry-run` behavior.

## Tests

- New class `TestCodexEffortRefusedBeforeStart` in `tests/test_experiment.py` (the `run_experiments` and `--dry-run` criteria).
- New tests for `runner_engine`, `check_cell_for_codex` and the `create_runner` sync test in `tests/test_harness_codex.py`.
- New test in `tests/test_cli.py`, next to `test_bad_config_returns_exit_2`.

Commands:

```sh
uv run pytest tests/test_experiment.py tests/test_harness_codex.py tests/test_cli.py
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

## Review requirements

- The Reviewer checks each acceptance criterion above against the diff and the test output.
- The Reviewer confirms that the error type, the `--dry-run` order and the shared `runner_engine` function are as decided in this file. A different choice needs a new revision of this design.
- No change outside the files listed in "Changes" and the test files listed in "Tests".

## Risks

- **The check and `create_runner` select different engines.** Reduced by the shared `runner_engine` function and the `create_runner` sync test.
- **A configuration that `--dry-run` accepted before now fails.** This occurs only when a selected Codex cell has an unsupported `effort`; that configuration already failed in a real run. The README change tells users.
- **A script that expected exit code `1` for this error.** Before this change, the error did not stop the CLI: each cell failed and was reported. So no script can depend on an exit code for it.

## Out of scope

- An `effort` check before the matrix for `ClaudeRunner`.
- A change to the `effort` behavior of `PiRunner` (it logs a warning and uses its default).
- A change to the accepted `CODEX_EFFORTS` values.
- A change to the error type, exit code or `--dry-run` order of `check_scenario_for_pi`.

## Follow-up

- Make `check_scenario_for_pi` raise `ConfigError` (exit code `2`) as the Codex check does. Reason: one kind of mistake, two exit codes. Evidence: `src/airedale/harness/__init__.py:132-150`, `src/airedale/cli.py:152-156`.
