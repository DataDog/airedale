# Design — revision 2

### Changes from revision 1

- The document now describes the design first (problem, flow, interfaces, edge cases), and the decision log is gone.
- A flowchart shows where the new check goes in `run_experiments`.
- The three decisions are now one short table.
- The exit-code risk is corrected: today the exit code is `0`, or `1` with `--fail-fast`. The README must document the change to `2` (PR review comment on the risk text).
- The sections for constraints, changes and review requirements are merged into the design and into the verification.

Tier: `Small`.

## Problem and goal

Today Airedale checks the Codex `effort` value only inside each Codex run (`CodexRunner._check_before_probe`, `src/airedale/harness/codex.py:281-282`). So an unsupported value is found after LLM Observability, the dataset and the managed MCP servers have started, and each Codex cell then fails, one at a time. The goal: refuse the experiment before anything starts, with one configuration error that names the scenario and the model to fix.

## Proposed design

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

Only the green step is new. The other steps and their order do not change.

### Interfaces

In `src/airedale/harness/__init__.py`:

```python
Engine = Literal["pi", "claude", "codex"]


def runner_engine(model: ModelSpec, scenario: ScenarioConfig) -> Engine:
    """Return the engine that runs one (model, scenario) cell."""
    if scenario.harness == HARNESS_PI:
        return "pi"
    return "claude" if model.provider == "anthropic" else "codex"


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

- **`create_runner`** calls `runner_engine` once and selects its branch from the result. It returns the same runners, with the same arguments, as today.
- **`run_experiments`** (`src/airedale/experiment.py`) calls the check after it builds the matrix (`:129-134`) and before `if dry_run:` (`:136`):

  ```python
  if selected_tasks:  # the same pairs as the matrix
      for model in selected_models:
          for scenario in selected_scenarios:
              check_cell_for_codex(model, scenario)
  ```

- **Error contract:** `ConfigError` is a subclass of `ValueError`. The CLI prints `error: <message>` and returns `2` (`src/airedale/cli.py:152-153`). The first unsupported cell stops the experiment. Example message: `Scenario 'apm' cannot run with Codex for model 'openai/gpt-5.5': unsupported Codex effort 'bogus' (expected one of: none, minimal, low, medium, high, xhigh, max, ultra)`.
- **Docs:** `AGENTS.md` gets one line next to "Pi checks before managed servers" (`:716`). The `effort` rows of `README.md` (`:257`, `:273`) say that an unsupported Codex value stops the experiment before it starts (exit code `2`, also with `--dry-run`).

### Edge cases and invariants

- **Pairs that a filter removes** (`--model`, `--scenario`, `--task`): not checked, because they do not run.
- **Empty matrix** (no task selected): nothing is checked, and `run_experiments` returns as it does today.
- **Cells that are not Codex cells** (`harness = "pi"`, or `native` with an `anthropic/` model): not checked. Pi continues to log a warning and use its default effort. Claude does not change.
- **`effort` not set:** `None` is valid (`codex_effort(None)` returns `None`). The config loader uses `"medium"` as the default.
- **`CodexRunner._check_before_probe` stays.** Code that builds a `CodexRunner` directly still gets a `ValueError` for each run.
- **One rule for the engine:** `create_runner` and `check_cell_for_codex` have no engine condition of their own. Both use `runner_engine`.
- **No change** to `CODEX_EFFORTS`, `codex_effort` or `check_scenario_for_pi`.

## Key decisions

| Decision | Choice | Reason |
|----------|--------|--------|
| Error type | `ConfigError` (exit code `2`) | An unsupported `effort` is a configuration mistake, and `2` is the exit code of all other configuration mistakes. |
| Place relative to `--dry-run` | Before the `--dry-run` return | The check reads no file, process or network, and users run `--dry-run` to check a configuration. |
| Engine selection | Shared `runner_engine` function | The rule is in one place, so the check and `create_runner` cannot select different engines. |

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
