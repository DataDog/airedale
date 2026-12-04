# Plan: Pi scenario errors exit with code 2

## Execution brief

- **Outcome:** one commit on this pull request. After it, an invalid pi scenario exits with code `2`, with the same message as today. `--dry-run` does not change.
- **First action:** in `tests/test_experiment.py:13`, add `from airedale.config import ConfigError` (step 1).
- **Main risk:** the tests of today pass with `ValueError` and with `ConfigError`. So step 1 runs the new tests **before** the code change, and they must fail.
- **Time:** about 45 minutes in total. The full test suite runs in about 3 minutes.

The expected results below come from one test run of all the steps on a local copy of `0a25ea0`. `main` at `977c27a` has the same `src/` and `tests/` (see "Starting point"). The changes of that run were then removed.

## Goal

Make `check_scenario_for_pi` raise `ConfigError` in place of `ValueError`, as the design in `_docs/design.md` says. Add the tests that prove the new exit code, and one sentence in `AGENTS.md`.

## Approach

- **Tests first, then the code.** `ConfigError` is a subclass of `ValueError`, so the tests of today cannot fail on this change. Only a test run before the code change shows that the new tests find the old behavior.
- **One commit** for the code, the tests and `AGENTS.md`. Separate commits are not better here: a commit with only the new tests fails CI.
- **New tests go at the end of their class.** The open pull request DataDog/airedale#78 adds tests at the start of `TestMainDryRun`. The end of the file has no overlap.

## Starting point (checked on `main` at `977c27a`)

- `main` has 2 new commits after `0a25ea0` (the base of this pull request): `64af19e` (dependency updates) and `977c27a` (license tool). They do not change `src/`, `tests/`, `AGENTS.md` or `README.md`. So all line numbers of the design are still correct, and no update of the branch is necessary.
- DataDog/airedale#77, DataDog/airedale#78 and DataDog/airedale#83 are not merged. See "Risks" for their overlap.

## Steps

### 1. Write the tests, and see them fail (about 15 minutes)

In `tests/test_experiment.py`:

- `:13`: add `from airedale.config import ConfigError` before the `airedale.config.experiment` import.
- `:426`, `:440`, `:453`: change `pytest.raises(ValueError` to `pytest.raises(ConfigError`. Keep each `match` text. Keep the other lines of these tests.
- After `test_a_valid_pi_scenario_passes` (`:463-467`, the end of the file): add the test below, in class `TestPiScenarioRefusedBeforeStart`.

<details>
<summary>New test in <code>tests/test_experiment.py</code></summary>

```python
class TestPiScenarioRefusedBeforeStart:
    ...  # the tests of today

    def test_the_error_is_a_config_error_caused_by_the_runner_error(self):
        from airedale.harness import check_scenario_for_pi

        scenario = ScenarioConfig(name="s", harness="pi", allowed_builtin_tools=("read,bash",))
        with pytest.raises(ConfigError, match="^Scenario 's' cannot run with pi: allowed_builtin_tools entry") as error:
            check_scenario_for_pi(scenario)
        cause = error.value.__cause__
        assert isinstance(cause, ValueError)
        assert not isinstance(cause, ConfigError)
```

</details>

In `tests/test_cli.py`, after `test_invalid_toml_returns_exit_2` (`:194-198`, the end of the file): add the helper and the test below, in class `TestMainDryRun`. They use the imports that the file already has (`Mock`, `pytest`, `write_experiment_toml`, `main`).

<details>
<summary>New test in <code>tests/test_cli.py</code></summary>

```python
class TestMainDryRun:
    ...  # the tests of today

    def _write_invalid_pi_config(self, tmp_path):
        config = write_experiment_toml(tmp_path)
        pi_scenario = '[scenarios.pi_bad]\nharness = "pi"\nallowed_builtin_tools = ["read,bash"]'
        config.write_text(config.read_text().replace("[scenarios.default]", pi_scenario))
        return config

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_invalid_pi_scenario_exits_2_but_not_on_dry_run(self, tmp_path, capsys, monkeypatch, dry_run):
        config = self._write_invalid_pi_config(tmp_path)
        enable_llmobs = Mock()
        monkeypatch.setattr("airedale.experiment.enable_llmobs", enable_llmobs)
        dataset = Mock(side_effect=AssertionError("dataset creation must not run"))
        monkeypatch.setattr("airedale.experiment.dataset_module.get_or_create_dataset", dataset)
        args = [str(config), "--no-progress"]
        if dry_run:
            args.append("--dry-run")

        exit_code = main(args)

        captured = capsys.readouterr()
        if dry_run:
            assert exit_code == 0
            assert "Matrix:" in captured.out
        else:
            assert exit_code == 2
            assert captured.err.startswith("error: Scenario 'pi_bad' cannot run with pi:")
        enable_llmobs.assert_not_called()
        dataset.assert_not_called()
```

</details>

Run:

```sh
uv run pytest tests/test_experiment.py -k TestPiScenarioRefusedBeforeStart
uv run pytest tests/test_cli.py -k invalid_pi
```

Expected, before step 2:

- `tests/test_experiment.py`: `14 failed, 2 passed`. The 13 cases of the 3 changed tests and the new test fail with `ValueError: Scenario 's' cannot run with pi: ...`.
- `tests/test_cli.py`: `1 failed, 1 passed`. The `[False]` case fails with `assert 1 == 2`. The `[True]` case (`--dry-run`) passes.

If a test does not fail as written here, stop: the test does not check the new behavior.

### 2. Change `check_scenario_for_pi` (about 5 minutes)

In `src/airedale/harness/__init__.py`:

- `:21`: add `from airedale.config import ConfigError` before `from airedale.config.experiment import HARNESS_PI`.
- `:133`: in the docstring, change ``Raise :class:`ValueError` `` to ``Raise :class:`ConfigError` ``.
- `:152`: change `raise ValueError(` to `raise ConfigError(`. Keep the message and `from error`.

Do not change other lines. The call `McpServerSpec.from_config` (`:141`) stays before the `try`.

Run the 2 commands of step 1 again. Expected: `16 passed` and `2 passed`.

### 3. Update `AGENTS.md` (about 5 minutes)

In `AGENTS.md:716` ("Pi checks before managed servers"), add these 2 sentences before "The checks that need the repo of a run stay in the run":

> A refused scenario raises `ConfigError` (CLI exit code `2`); `PiRunner.check_scenario` keeps `ValueError`. The call is after the `--dry-run` return, because the check reads the scenario skill directories: a dry run does not check pi scenarios.

Do not change `AGENTS.md:717`: it is about `PiRunner`, which keeps `ValueError`.

### 4. Run the full local check (about 10 minutes)

```sh
uv run pytest tests/test_experiment.py tests/test_cli.py tests/test_harness_pi.py
uv run pytest
uv run ruff format --check .
uv run ruff check --no-fix .
uv run pyright
```

Expected: the first command gives `739 passed`. The full suite gives `2047 passed` in about 3 minutes. `ruff format` gives `72 files already formatted`. `ruff check` gives `All checks passed!`. `pyright` gives `0 errors`. (The counts are from the test run on `0a25ea0` with this change. A change that merges later can make them different, but there must be no failure.)

Then check the CLI by hand, with a file `experiment.toml` that has the content of `write_experiment_toml` (`tests/test_cli.py:21-35`), with `[scenarios.default]` replaced by the `pi_bad` scenario of step 1:

```sh
uv run airedale experiment.toml --no-progress; echo "exit=$?"
uv run airedale experiment.toml --dry-run; echo "exit=$?"
```

Expected: `error: Scenario 'pi_bad' cannot run with pi: allowed_builtin_tools entry 'read,bash' is not an exact tool name: ...` and `exit=2`. Then the matrix (`Matrix: 1 cell(s)`) and `exit=0`. This run makes no network call: the check stops it before LLM Observability starts.

### 5. Commit, push, and check the file list (about 10 minutes)

Commit message subject: `fix(pi): raise ConfigError for invalid pi scenario config`. In the body, say why: the CLI maps only `ConfigError` to exit code `2`, the code of a configuration error.

After the push:

```sh
gh api repos/DataDog/airedale/pulls/84/files --jq '.[] | "\(.filename) +\(.additions) -\(.deletions)"'
```

Expected: 6 files. `_docs/design.md`, `_docs/plan.md`, `AGENTS.md +1 -1`, `src/airedale/harness/__init__.py +3 -2`, `tests/test_cli.py`, `tests/test_experiment.py`. There is no other file in `src/`, and `tests/test_harness_pi.py` is not in the list.

## Acceptance criteria and their checks

Each criterion of the design (`_docs/design.md`, "Acceptance criteria") has one check:

| Criterion of the design | Step | Check | Expected result |
|-------------------------|------|-------|-----------------|
| `[unit test]` The 3 refusal tests expect `ConfigError`, keep their `match` text, and the spy records no call | 1, 2 | `uv run pytest tests/test_experiment.py -k TestPiScenarioRefusedBeforeStart` | Before step 2: they fail. After step 2: they pass. |
| `[unit test]` `check_scenario_for_pi` raises `ConfigError`, and its `__cause__` is a `ValueError` that is not a `ConfigError` | 1, 2 | The same command | Before step 2: it fails. After step 2: it passes. |
| `[CLI test]` Without `--dry-run`: exit code `2`, the `error: Scenario 'pi_bad' cannot run with pi:` text, no mock called. With `--dry-run`: exit code `0` and `Matrix:` | 1, 2 | `uv run pytest tests/test_cli.py -k invalid_pi` | Before step 2: `[False]` fails, `[True]` passes. After step 2: both pass. |
| `[unit test]` `tests/test_harness_pi.py` passes with no change | 4, 5 | `uv run pytest tests/test_harness_pi.py`, and the file list of step 5 | All pass. The file is not in the list. |
| `[static check]` `ruff check`, `ruff format --check` and `pyright` pass | 4 | The commands of step 4 (CI uses `ruff check --no-fix`) | No error. |
| `[review]` In `src/`, only `src/airedale/harness/__init__.py` changes: the import, the docstring and one `raise` | 2, 5 | The file list of step 5, and the diff of the file | `src/airedale/harness/__init__.py +3 -2`, with only these 3 changes. |
| `[review]` `AGENTS.md:716` names `ConfigError`, exit code `2`, and the place after the `--dry-run` return | 3 | `grep -n "Pi checks before managed servers" AGENTS.md` | The line has `ConfigError`, `` `2` `` and `--dry-run`. |

## Risks

- **The tests cannot find the old behavior.** Step 1 runs the new tests before the code change and gives the exact failures to expect. If a test passes too early, the step stops.
- **A script expects exit code `1` for this case.** This is the change that the design accepts. The README already says that `2` is a configuration error (`README.md:578`). The CLI test pins the new code.
- **Overlap with open pull requests.** None of them is merged today. If one merges first, merge `main` into this branch and run step 4 again:
  - DataDog/airedale#78 changes `AGENTS.md` (at `:206`, `:653`, and the "Errors that reach ddtrace" line) and adds tests at the start of `TestMainDryRun` in `tests/test_cli.py`. This change edits `AGENTS.md:716` and the end of `tests/test_cli.py`, so the lines do not touch.
  - DataDog/airedale#83 is only a design today. Its design adds the same `ConfigError` import to `src/airedale/harness/__init__.py`, functions next to `check_scenario_for_pi`, and a line next to `AGENTS.md:716`. If git shows a conflict, keep one import and the text of both changes.
  - DataDog/airedale#77 changes `src/airedale/mcp.py` and `tests/test_mcp.py` today. Its plan also names `AGENTS.md`, `README.md` (the exit codes), `tests/test_cli.py` and `tests/test_experiment.py`. If it merges first, make sure that the README still says that `2` is a configuration error.

## Out of scope

- A change to `README.md`, `src/airedale/experiment.py`, `src/airedale/harness/pi.py` or `tests/test_harness_pi.py`.
- A move of `check_scenario_for_pi` before the `--dry-run` return.
- The checks that need the repo of the run (`.pi/mcp.json` name collisions, project skill collisions). They keep `ValueError`.
