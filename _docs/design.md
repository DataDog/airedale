# Pi scenario errors exit with code 2

## Problem and goal

`check_scenario_for_pi` (`src/airedale/harness/__init__.py:132-152`) refuses a `pi` scenario that cannot run. It runs before LLM Observability, the dataset and the managed MCP servers start. It raises `ValueError`. The CLI maps `ConfigError` to exit code `2` and all other errors to exit code `1` (`src/airedale/cli.py:152-157`). So an invalid pi scenario exits with code `1`, the code of a runtime error. The README says that `2` is the code of a configuration error (`README.md:578`).

Today, with a scenario that has `harness = "pi"` and `allowed_builtin_tools = ["read,bash"]`:

```text
$ airedale experiment.toml --no-progress
error: Scenario 'pi_bad' cannot run with pi: allowed_builtin_tools entry 'read,bash' is not an exact tool name: ...
$ echo $?
1
```

The goal: an invalid pi scenario exits with code `2`. The message stays the same.

## Proposed design

`check_scenario_for_pi` raises `ConfigError` in place of `ValueError`. This is the only change in `src/`:

```diff
+from airedale.config import ConfigError
 from airedale.config.experiment import HARNESS_PI
 from airedale.gateway import resolve_provider_config
@@
 def check_scenario_for_pi(scenario: ScenarioConfig) -> None:
-    """Raise :class:`ValueError` when a ``pi`` scenario cannot run, by what the scenario says alone.
+    """Raise :class:`ConfigError` when a ``pi`` scenario cannot run, by what the scenario says alone.
@@
     try:
         runner.check_scenario()
     except ValueError as error:
-        raise ValueError(f"Scenario '{scenario.name}' cannot run with pi: {error}") from error
+        raise ConfigError(f"Scenario '{scenario.name}' cannot run with pi: {error}") from error
```

### Exit codes, before and after

| Case | Today | After this change |
|------|-------|-------------------|
| Invalid pi scenario | `1` | `2` |
| Invalid pi scenario, with `--dry-run` | `0` (the check does not run) | `0` (no change) |
| A pi check that needs the repo of the run fails (`.pi/mcp.json`, project skills) | `0` (the cell fails and is reported), `1` with `--fail-fast` | No change |

### Error contract

- `ConfigError` is a subclass of `ValueError` (`src/airedale/config/__init__.py:16`). Code that catches `ValueError` still catches the error.
- The message does not change: `Scenario '<name>' cannot run with pi: <reason>`. The CLI prints `error: <message>` and returns `2` (`src/airedale/cli.py:152-154`).
- `from error` stays. The `__cause__` is the `ValueError` of `PiRunner.check_scenario`.
- The new import makes no import cycle. `src/airedale/harness/__init__.py` already imports `airedale.config.experiment`, which imports `airedale.config`. No module of `airedale.config` imports `airedale.harness`.

### Only the wrapper changes the error type

`PiRunner.check_scenario` (`src/airedale/harness/pi.py:636-650`) continues to raise `ValueError`. `PiRunner` does not know where its inputs come from: code can make a `PiRunner` directly. Also, the run uses the same checks together with checks of the repo (`_check_before_probe`, `pi.py:652-658`), and a problem in the repo is not a configuration error. `check_scenario_for_pi` is the function that reads a `ScenarioConfig`, so it is the correct place to say "configuration error". With this rule, `src/airedale/harness/pi.py` continues to have no import of `airedale.config`, and `tests/test_harness_pi.py` does not change.

### The check stays after the `--dry-run` return

`run_experiments` calls the check after the `--dry-run` return (`src/airedale/experiment.py:136-138`) and after the empty-matrix return (`:140-141`). This order does not change, for 3 reasons:

1. The goal is the exit code. The order is a different behavior.
2. The README says that `--dry-run` prints the matrix and exits without running (`README.md:569`). The Pi check is not only a check of values: it reads the skill directories of the scenario, and it makes a temporary directory (`pi.py:649-650`). In `run_experiments`, the checks before `--dry-run` read only values (the `--judge-model` check, `experiment.py:120-123`). The [design of the Codex `effort` check](https://github.com/DataDog/airedale/blob/8822dd9e3ce46075d9a2e2bc870b4eec22719c00/_docs/design.md#L31) in [DataDog/airedale#83](https://github.com/DataDog/airedale/pull/83) uses the same rule, and keeps the Pi check after `--dry-run`.
3. `src/airedale/experiment.py` does not change. Two other changes edit `run_experiments` (see "Files and overlap with open pull requests").

### The MCP server specs stay before the `try`

`check_scenario_for_pi` makes the server specs with `McpServerSpec.from_config` before the `try` (`src/airedale/harness/__init__.py:141`). This call stays where it is, because it cannot raise `ValueError`:

- `from_config` only copies the fields (`src/airedale/mcp.py:84-96`). `McpServerSpec.__post_init__` only sets a missing `type` (`mcp.py:79-82`).
- The `ValueError`s of `mcp.py:106-184` are in the methods that write a server for an engine. The Pi check calls `to_pi_config` inside the `try` (`_scenario_pi_configs(strict=True)`, `pi.py:689-713`).
- Invalid server fields raise `ConfigError` before, when the `McpServerConfig` is made (`src/airedale/config/experiment.py:64-101`). This is also true for a configuration that code makes.
- The `PiRunner(...)` constructor raises nothing (`pi.py:247-288`, `src/airedale/harness/base.py:579-597`).

A move into the `try` would change no behavior, and no test could show it.

### Documentation

- The docstring of `check_scenario_for_pi` names `ConfigError`.
- `AGENTS.md:716` ("Pi checks before managed servers"): add that `check_scenario_for_pi` raises `ConfigError` (CLI exit code `2`) and runs after the `--dry-run` return. `AGENTS.md:717` is about `PiRunner` and stays correct.
- `README.md`: no change. It already says that `2` is a configuration error (`:578`), and that Airedale checks the MCP servers of a pi scenario before a run starts (`:57-61`).

## Edge cases and invariants

- **Message and cause:** the same text and the same `__cause__` as today.
- **Scenarios that do not use pi:** not checked, as today.
- **Empty matrix, or a scenario that a filter removes:** not checked, as today.
- **`--dry-run`:** the check does not run. An invalid pi scenario prints the matrix and exits with code `0`, as today.
- **First error stops the experiment:** the first invalid scenario stops the loop, as today (`experiment.py:147-149`).
- **Checks that need the repo of the run** (`.pi/mcp.json` name collisions, `pi.py:582-602`; project skill collisions, `pi.py:658`): they continue to raise `ValueError` inside the run. They depend on the repo, not on the configuration file.
- **Direct users of `PiRunner`:** `check_scenario` and `_check_before_probe` continue to raise `ValueError`.

## Verification and scope

### Acceptance criteria

Tags: `[unit test]` (a pytest test of one function), `[CLI test]` (a test of `airedale.cli.main`), `[static check]` (ruff, pyright), `[review]` (the reviewer reads the diff).

**Error type.** In `tests/test_experiment.py`, class `TestPiScenarioRefusedBeforeStart` (`:365`).

- [ ] `[unit test]` `test_run_experiments_starts_nothing`, `test_builtin_tool_entry_with_pi_cli_syntax_starts_nothing` and `test_possible_tool_name_collision_starts_nothing` expect `ConfigError` in place of `ValueError`. They keep their `match` text, and they still check that the spy records no call. `test_run_experiments_starts_nothing` still checks the text `Scenario 's' cannot run with pi`.
- [ ] `[unit test]` New test: `check_scenario_for_pi` with a pi scenario that has `allowed_builtin_tools=("read,bash",)` raises `ConfigError`. Its `__cause__` is a `ValueError` that is not a `ConfigError`.

**CLI exit code.** In `tests/test_cli.py`.

- [ ] `[CLI test]` New test, with and without `--dry-run`. The configuration has this scenario:

  ```toml
  [scenarios.pi_bad]
  harness = "pi"
  allowed_builtin_tools = ["read,bash"]
  ```

  `enable_llmobs` and `get_or_create_dataset` are mocks, as in `test_decisions_rejects_judge_model_override` (`:155-173`).
  - Without `--dry-run`: `main` returns `2`. Stderr starts with `error: Scenario 'pi_bad' cannot run with pi:`. The mocks are not called.
  - With `--dry-run`: `main` returns `0`, and stdout has `Matrix:`.

**No other change.**

- [ ] `[unit test]` `tests/test_harness_pi.py` passes with no change. `PiRunner.check_scenario` still raises `ValueError` (`:1936-1938`).
- [ ] `[static check]` `ruff check`, `ruff format --check` and `pyright` pass.
- [ ] `[review]` In `src/`, only `src/airedale/harness/__init__.py` changes: the import, the docstring and one `raise`. `src/airedale/experiment.py` and `src/airedale/harness/pi.py` do not change.
- [ ] `[review]` `AGENTS.md:716` names `ConfigError`, exit code `2`, and the place after the `--dry-run` return.

Commands:

```sh
uv run pytest tests/test_experiment.py tests/test_cli.py tests/test_harness_pi.py
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

### Main risk

**The exit code changes from `1` to `2`** for an invalid pi scenario. A script that expects `1` for this case must change. The risk is low: the README already documents `2` as the code of a configuration error, and the message does not change.

A second risk: if a later change raises `ValueError` again, the current tests do not fail, because a test that expects `ValueError` also passes with `ConfigError`. The tests that expect `ConfigError` and the CLI exit-code test fail in that case.

### Files and overlap with open pull requests

This change edits `src/airedale/harness/__init__.py`, `tests/test_experiment.py`, `tests/test_cli.py` and `AGENTS.md`.

- [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) (per-run timeout) adds tests to `tests/test_cli.py`. The tests are different. If git shows a conflict, keep the tests of both changes.
- [DataDog/airedale#83](https://github.com/DataDog/airedale/pull/83) (Codex `effort` check, only a design today). Its design adds the same `ConfigError` import to `src/airedale/harness/__init__.py`, new functions next to `check_scenario_for_pi`, tests in `tests/test_experiment.py` and `tests/test_cli.py`, and a line next to `AGENTS.md:716`. If git shows a conflict, keep one import and the lines of both changes. The two changes can merge in any order.
- [DataDog/airedale#77](https://github.com/DataDog/airedale/pull/77): its diff has no file in common today. Its plan names `tests/test_experiment.py` and `tests/test_cli.py`.
- Before the work starts: rebase on `main`, and read the diffs of these pull requests again.

### Out of scope

- A move of `check_scenario_for_pi` before the `--dry-run` return.
- A change to `PiRunner.check_scenario`, `_check_before_probe`, or their `ValueError`.
- The checks that need the repo of the run (`.pi/mcp.json` name collisions, project skill collisions).
- A change to `README.md`.
