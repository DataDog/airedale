# Pre-matrix Codex effort validation

## Problem and goal

Today Airedale checks the Codex `effort` value only inside each Codex run (`CodexRunner._check_before_probe`, `src/airedale/harness/codex.py:281-282`). So an unsupported value is found after LLM Observability, the dataset and the managed MCP servers have started, and each Codex cell then fails, one at a time. The goal: refuse the experiment before anything starts, with one configuration error that names the scenario and the model to fix.

## Proposed design

The design adds one check at the start of `run_experiments`, and one function that tells which engine runs a cell. The other steps of a run do not change.

### Flow of `run_experiments`

```mermaid
flowchart TD
    A["Select models, scenarios, tasks"] --> B["Build the matrix"]
    B --> C["NEW: check_cell_for_codex for each (model, scenario) pair"]
    C -- "unsupported effort" --> X["ConfigError: CLI exit code 2"]
    C --> D{"--dry-run?"}
    D -- yes --> E["Print the matrix and return"]
    D -- no --> F{"Matrix empty?"}
    F -- yes --> G["Return"]
    F -- no --> H["check_scenario_for_pi for each scenario"]
    H --> I["enable_llmobs"]
    I --> J["get_or_create_dataset"]
    J --> K["managed_servers"]
    K --> L["Run the cells: create_runner for each cell"]
    classDef new fill:#d4f7d4,stroke:#2a7a2a
    class C new
```

The check comes after the matrix is built, because it needs the selected `(model, scenario)` pairs. It comes before the `--dry-run` return, because it reads no file, process or network, and users run `--dry-run` to check a configuration: a matrix that cannot run must not pass a dry run. The Pi check stays at its current place after `--dry-run`, because it reads the file system (skill directories).

### Engine selection: `runner_engine`

Today only `create_runner` knows which engine runs a cell: Pi when `harness = "pi"`, else Claude for an `anthropic/` model and Codex for the other models. The new check needs the same answer. So the rule moves into one function in `src/airedale/harness/__init__.py`, and `create_runner` and the check both call it. This way the two cannot select different engines, and a future change to the rule (for example, a new provider) changes both.

```python
Engine = Literal["pi", "claude", "codex"]


def runner_engine(model: ModelSpec, scenario: ScenarioConfig) -> Engine:
    """Return the engine that runs one (model, scenario) cell."""
    if scenario.harness == HARNESS_PI:
        return "pi"
    return "claude" if model.provider == "anthropic" else "codex"
```

`create_runner` calls `runner_engine` once and selects its branch from the result. It returns the same runners, with the same arguments, as today.

### The check: `check_cell_for_codex`

The check is in the same file. It does nothing for a cell that is not a Codex cell. For a Codex cell, it calls `codex_effort` (`src/airedale/harness/codex.py:123-128`), so the list of accepted values stays in one place. It adds the scenario name and the model label to the message, so the user knows what to fix.

```python
def check_cell_for_codex(model: ModelSpec, scenario: ScenarioConfig) -> None:
    """Raise ConfigError when a Codex cell has an unsupported effort. Other engines: nothing to check."""
    if runner_engine(model, scenario) != "codex":
        return
    try:
        codex_effort(scenario.effort)
    except ValueError as error:
        raise ConfigError(
            f"Scenario '{scenario.name}' cannot run with Codex for model '{model.label}': {error}"
        ) from error
```

`run_experiments` (`src/airedale/experiment.py`) calls the check after it builds the matrix (`:129-134`) and before `if dry_run:` (`:136`). It checks the same pairs as the matrix, and the first unsupported cell stops the experiment:

```python
if selected_tasks:  # the same pairs as the matrix
    for model in selected_models:
        for scenario in selected_scenarios:
            check_cell_for_codex(model, scenario)
```

### Error contract

The check raises `ConfigError`, because an unsupported `effort` is a mistake in the configuration file. The CLI already maps `ConfigError` to exit code `2`, the code of all other configuration mistakes (bad TOML, unknown key, unknown harness; `src/airedale/cli.py:152-153`). So a script can tell a bad configuration (`2`) from a failed run (`1`). `ConfigError` is a subclass of `ValueError`, so code that catches `ValueError` still catches it.

The CLI prints `error: <message>`. Example:

```text
error: Scenario 'apm' cannot run with Codex for model 'openai/gpt-5.5': unsupported Codex effort 'bogus' (expected one of: none, minimal, low, medium, high, xhigh, max, ultra)
```

### Documentation

- `AGENTS.md`: one line next to "Pi checks before managed servers" (`:716`).
- `README.md`: the `effort` rows (`:257`, `:273`) say that an unsupported Codex value stops the experiment before it starts (exit code `2`, also with `--dry-run`).

## Edge cases and invariants

- **Pairs that a filter removes** (`--model`, `--scenario`, `--task`): not checked, because they do not run.
- **Empty matrix** (no task selected): nothing is checked, and `run_experiments` returns as it does today.
- **Cells that are not Codex cells** (`harness = "pi"`, or `native` with an `anthropic/` model): not checked. Pi continues to log a warning and use its default effort. Claude does not change.
- **`effort` not set:** `None` is valid (`codex_effort(None)` returns `None`). The config loader uses `"medium"` as the default.
- **`CodexRunner._check_before_probe` stays.** Code that builds a `CodexRunner` directly still gets a `ValueError` for each run.
- **One rule for the engine:** `create_runner` and `check_cell_for_codex` have no engine condition of their own. Both use `runner_engine`.
- **No change** to `CODEX_EFFORTS`, `codex_effort` or `check_scenario_for_pi`.

## Verification and scope

### Acceptance criteria

Tags: `[unit test]`, `[CLI test]` (a test of `airedale.cli.main`), `[static check]` (ruff, pyright), `[review]` (the Reviewer reads the diff).

**Fail fast.** New class `TestCodexEffortRefusedBeforeStart` in `tests/test_experiment.py`. It uses the spy of `TestPiScenarioRefusedBeforeStart` (`:365-395`).

- [ ] `[unit test]` A `native` scenario with `effort = "bogus"` and an `openai/` model: `run_experiments` raises `ConfigError`. The message contains the scenario name, the model label and `unsupported Codex effort 'bogus'`. The spy records no call to `managed_servers`, `enable_llmobs` or `get_or_create_dataset`.
- [ ] `[unit test]` The same configuration with `dry_run=True` raises `ConfigError` and prints no matrix.

**Only Codex cells are checked.** These tests use `dry_run=True`.

- [ ] `[unit test]` No error for: an `anthropic/` model with a `native` scenario that has `effort = "bogus"`; an `openai/` model with a `pi` scenario that has `effort = "bogus"`; both models with a `native` scenario that has `effort = "bogus"`, when the `models` filter selects only the `anthropic/` model.
- [ ] `[unit test]` No error for each value of `CODEX_EFFORTS` and for `None`.

**Engine selection stays in sync.** In `tests/test_harness_codex.py`.

- [ ] `[unit test]` `runner_engine` returns `"pi"` for `harness = "pi"` with each provider, `"claude"` for `native` with `anthropic`, and `"codex"` for `native` with `openai`.
- [ ] `[unit test]` For each of these cases, `create_runner` returns the class that `runner_engine` names (`PiRunner`, `ClaudeRunner`, `CodexRunner`).

**CLI and regressions.**

- [ ] `[CLI test]` In `tests/test_cli.py`: `main([<config with an openai model and effort = "bogus">, "--dry-run"])` returns `2`, and stderr starts with `error: Scenario`.
- [ ] `[unit test]` The tests of `_check_before_probe` and of `check_scenario_for_pi` pass with no change.
- [ ] `[static check]` `ruff check`, `ruff format --check` and `pyright` pass.
- [ ] `[review]` The engine selection is only in `runner_engine`. `AGENTS.md` and `README.md` describe the check, exit code `2`, the `--dry-run` behavior and the exit-code change.

Commands:

```sh
uv run pytest tests/test_experiment.py tests/test_harness_codex.py tests/test_cli.py
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

### Main risk

**The exit code changes.** Today an unsupported Codex `effort` gives exit code `0`: each cell fails and is reported. With `--fail-fast` it gives exit code `1`, because `_run_cell` passes `raise_errors=fail_fast` (`src/airedale/experiment.py:330`) and the CLI maps the error to `1` (`src/airedale/cli.py:155-157`). After this change the exit code is `2` in both cases, and `--dry-run` also fails. A script that reads these exit codes must change. The README documents the new behavior.

A second risk: the check and `create_runner` could select different engines. The shared `runner_engine` function and the sync test remove this risk.

### Out of scope

- An `effort` check before the matrix for `ClaudeRunner`.
- A change to how `PiRunner` handles `effort`.
- A change to the accepted `CODEX_EFFORTS` values.
- A change to the error type, the exit code or the `--dry-run` order of `check_scenario_for_pi`. A separate change handles this.
