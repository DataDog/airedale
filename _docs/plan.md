# Plan — revision 1

This plan implements the approved `_docs/design.md` (pre-matrix Codex effort validation) in 3 commits, and does not change its decisions. The first action is step 1: move the engine selection into `runner_engine`, with no change in behavior. The main risk is the one of the design: the exit code for an unsupported Codex `effort` becomes `2`.

Line numbers are for `main` at `977c27a`. The 2 commits after `0a25ea0` do not touch `src/`, `tests/`, `README.md` or `AGENTS.md`.

## Goal

`run_experiments` refuses a Codex cell with an unsupported `effort` before the `--dry-run` return, LLM Observability, the dataset and the managed MCP servers start. The CLI then exits with code `2`.

## Approach

Add `runner_engine` and `check_cell_for_codex` to `src/airedale/harness/__init__.py` as the design specifies. Make `create_runner` use `runner_engine`, call the check from `run_experiments`, then add the tests and the documentation. The design rejected two other approaches: a copy of the engine conditions in the check (the copies can become different), and a `CodexRunner` built only to run the check (it needs gateway and `cwd` values that are not known before the matrix runs).

## Steps

Use 3 commits, in this order. Each commit must pass `uv run pytest` alone.

### 1. Engine selection in one function (no change in behavior)

File: `src/airedale/harness/__init__.py`.

1. Import (`:19`): add `Literal` to the `typing` import.
2. Before `create_runner` (`:55`): add `Engine` and `runner_engine`, with the exact code of the design.
3. In `create_runner` (`:55-129`): set `engine = runner_engine(model, scenario)` at the start. Replace `if scenario.harness == HARNESS_PI:` (`:74`) with `if engine == "pi":`, and `if model.provider == "anthropic":` (`:101`) with `if engine == "claude":`. The Codex branch stays last. Do not change the arguments of the 3 runners.
4. `_merge_project_mcp_servers` (`:155-164`): replace the `model: ModelSpec` parameter with `engine: Engine`. Discover `.mcp.json` when `engine == "claude"` (today: `model.provider == "anthropic"`, `:164`). Update the call at `:99`. Reason: this helper is part of `create_runner`. Without this change, `create_runner` keeps an engine condition of its own, and the design does not permit that.
5. `__all__` (`:41-52`): add `"Engine"` and `"runner_engine"`.

Do not change `check_scenario_for_pi` (`:132-152`). Its `scenario.harness != HARNESS_PI` test checks a scenario, not a cell, and the design keeps it as it is.

Add the engine tests in the same commit (see "Tests", `tests/test_harness_codex.py`).

### 2. The check and its call

1. `src/airedale/harness/__init__.py`: add `from airedale.config import ConfigError`, and add `codex_effort` to the `airedale.harness.codex` import (`:30`). After `check_scenario_for_pi` (`:152`), add `check_cell_for_codex`, with the exact code of the design. Add `"check_cell_for_codex"` to `__all__`.
2. `src/airedale/experiment.py`:
   - Import (`:32`): add `check_cell_for_codex`.
   - Between the matrix (`:129-134`) and `if dry_run:` (`:136`): add the loop of the design (`if selected_tasks:` then the two `for` loops).
3. Add the tests of `tests/test_experiment.py` and `tests/test_cli.py` (see "Tests").

### 3. Documentation

1. `AGENTS.md`, after the "Pi checks before managed servers" item (`:716`), add:

   > - **Codex effort check before the matrix:** `run_experiments` calls `check_cell_for_codex` for each `(model, scenario)` pair of the matrix, before the `--dry-run` return, LLMObs, the dataset and `managed_servers(...)`. Only the pairs that `runner_engine` gives to Codex are checked. An unsupported `effort` raises `ConfigError` (CLI exit code `2`). `create_runner` and the check select the engine only with `runner_engine`. `CodexRunner._check_before_probe` keeps the same check in each run, for code that builds a `CodexRunner` directly.

2. `README.md`, the 2 `effort` rows (`:257`, `:273`): at the end of the description, add `; an unsupported Codex value stops the experiment before it starts, also with --dry-run (exit code 2)`. Put `--dry-run` and `2` in backticks.
3. `README.md`, "Exit codes" (`:578`): add `An unsupported Codex effort is a configuration error (2), also with --dry-run. Earlier versions failed each Codex cell instead (exit code 0, or 1 with --fail-fast).` Put the codes, `--dry-run` and `--fail-fast` in backticks.

## Tests

### `tests/test_experiment.py`

1. Move the body of `TestPiScenarioRefusedBeforeStart._spy` (`:374-394`) to a module-level function `_spy_on_start(monkeypatch) -> list[str]`. The Pi class calls it. The Pi tests do not change in any other way.
2. After the Pi class (it ends at `:467`), add `TestCodexEffortRefusedBeforeStart`. Its `_config(models, scenario)` builds an `ExperimentConfig` like the Pi class does (`:366-372`), with the models as a parameter. Tests:
   - `test_unsupported_effort_starts_nothing`: `openai/gpt-5.5`, `ScenarioConfig(name="s", effort="bogus")`. It expects `ConfigError` whose message contains `Scenario 's'`, `openai/gpt-5.5` and `unsupported Codex effort 'bogus'`, and `_spy_on_start` records `[]`.
   - `test_dry_run_refuses_unsupported_effort`: the same configuration with `dry_run=True`. It expects `ConfigError`, and `capsys` stdout does not contain `Matrix:`.
   - `test_only_codex_cells_are_checked`: `dry_run=True` returns `[]` for 3 cases. Case 1: `anthropic/claude-sonnet-4-6` with a `native` scenario. Case 2: `openai/gpt-5.5` with a `pi` scenario. Case 3: both models with a `native` scenario, and `models=["anthropic/claude-sonnet-4-6"]`. In each case the scenario has `effort="bogus"`.
   - `test_supported_effort_passes`: for each value of `CODEX_EFFORTS` and for `None`, `openai/gpt-5.5` with `dry_run=True` returns `[]`.

### `tests/test_harness_codex.py`

New class `TestRunnerEngine`, with one parameter list for both tests:

```python
ENGINE_CASES = [
    ("anthropic/claude-sonnet-4-6", "pi", "pi", PiRunner),
    ("openai/gpt-5.5", "pi", "pi", PiRunner),
    ("anthropic/claude-sonnet-4-6", "native", "claude", ClaudeRunner),
    ("openai/gpt-5.5", "native", "codex", CodexRunner),
]
```

- `test_runner_engine`: `runner_engine(ModelSpec.parse(label), ScenarioConfig(name="s", harness=harness))` is the expected engine.
- `test_create_runner_matches_runner_engine`: `create_runner(..., gateway=None, cwd=str(tmp_path))` returns an instance of the expected class.

### `tests/test_cli.py`

In `TestMainDryRun` (`:137`), after `test_invalid_toml_returns_exit_2` (`:194-198`), add `test_unsupported_codex_effort_returns_exit_2`. It writes a config with `models = ["openai/gpt-5.5"]` and `[scenarios.default]` with `effort = "bogus"`, calls `main([str(config), "--dry-run"])`, and checks that the result is `2` and that stderr starts with `error: Scenario 'default' cannot run with Codex`.

### Commands

```sh
uv run pytest tests/test_experiment.py tests/test_harness_codex.py tests/test_cli.py
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

Baseline: on `977c27a`, the first command gives `120 passed`.

## Acceptance criteria

Each criterion of the design, with the check that proves it.

| Criterion of the design | Check |
|-------------------------|-------|
| Unsupported effort: `ConfigError`, message with scenario, model and value, nothing started | `uv run pytest tests/test_experiment.py::TestCodexEffortRefusedBeforeStart::test_unsupported_effort_starts_nothing` |
| Same with `dry_run=True`: `ConfigError`, no matrix printed | `uv run pytest tests/test_experiment.py::TestCodexEffortRefusedBeforeStart::test_dry_run_refuses_unsupported_effort` |
| No error for Claude cells, Pi cells, or a Codex pair that the `models` filter removes | `uv run pytest tests/test_experiment.py::TestCodexEffortRefusedBeforeStart::test_only_codex_cells_are_checked` |
| No error for each value of `CODEX_EFFORTS` and for `None` | `uv run pytest tests/test_experiment.py::TestCodexEffortRefusedBeforeStart::test_supported_effort_passes` |
| `runner_engine` gives the expected engine for each case | `uv run pytest tests/test_harness_codex.py::TestRunnerEngine::test_runner_engine` |
| `create_runner` returns the class that `runner_engine` names | `uv run pytest tests/test_harness_codex.py::TestRunnerEngine::test_create_runner_matches_runner_engine` |
| CLI with `--dry-run`: exit code `2`, stderr starts with `error: Scenario` | `uv run pytest tests/test_cli.py::TestMainDryRun::test_unsupported_codex_effort_returns_exit_2` |
| Tests of `_check_before_probe` and `check_scenario_for_pi` pass with no change | `uv run pytest tests/test_harness_codex.py::TestCodexEffort tests/test_experiment.py::TestPiScenarioRefusedBeforeStart`, and the diff shows no change to these tests other than the `_spy_on_start` move |
| `ruff check`, `ruff format --check`, `pyright` pass | `uv run ruff check . && uv run ruff format --check . && uv run pyright` |
| The engine selection is only in `runner_engine` | Review: `rg -n -e 'provider == "anthropic"' -e 'harness == HARNESS_PI' src/airedale/harness/__init__.py` shows only the 2 lines in `runner_engine` |
| `AGENTS.md` and `README.md` describe the check, exit code `2`, `--dry-run` and the exit-code change | Review of the diff for the 4 places of step 3 |

## Risks

- **Step 1 changes the behavior of `create_runner` by mistake.** The existing `create_runner` tests (`tests/test_harness_claude.py:107-152`, `tests/test_harness_pi.py:1610`, `:2160`, `:2334`) and the new sync test run in the same commit. Step 1 changes only the conditions, not the runner arguments.
- **The `_spy` move changes the Pi tests.** The move keeps the same body, and the Pi tests must pass with no other change (acceptance table).
- **An import cycle from `airedale.config` in `airedale.harness`.** `airedale/config/__init__.py` imports only `tomllib`, and `airedale.harness` already imports `airedale.config.experiment`. So no new cycle can occur. The full `uv run pytest` run confirms it.
- **Scripts that read the exit code.** This is the main risk of the design. Step 3 documents the change in `README.md`.

## Out of scope

- An `effort` check before the matrix for `ClaudeRunner`.
- A change to how `PiRunner` handles `effort`.
- A change to `CODEX_EFFORTS`, `codex_effort` or `check_scenario_for_pi`.
