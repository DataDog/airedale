# Plan: output checks for deterministic evaluators

## 1. Execution brief

- **Goal:** deliver the output-checks part of the approved design (`_docs/design.md`, `sha256: df44b76a1dc3df300fa33984b23580dc647e2bdd0becaa59b2bc12a1aa9a31bd`) on draft pull request [DataDog/airedale#94](https://github.com/DataDog/airedale/pull/94). The scope is the `evaluators` schema, criteria-free tasks, the `regex`, `json_match`, `tool_calls` and `latency` evaluators, `checks.run_ms`, the evaluator list of each cell, the experiment configuration record, the dry-run listing, the summary, the `--min-score` gate, the tests and the docs.
- **Not in scope:** the `command` and `python` types. In this pull request they are unknown types, and the load gives a `ConfigError` for them. They come in the second pull request (see "Follow-up").
- **Where:** jj bookmark `romain.marcadier/deterministic-evaluators`, on top of the commits that hold `_docs/design.md` and `_docs/plan.md`. Each step ends with one jj commit that has a conventional-commit subject.
- **First action:** step 1 (baseline). It takes about 10 minutes.
- **Size:** about one working day for the Implementer. Each step takes 30 to 90 minutes.
- **Riskiest step:** step 8 (summary). It changes how all rows are counted. The invariant is that a cell with only the judge gives the same text as on `main`. Step 8 proves this with an equality test, and step 11 proves it with the unchanged current tests.
- **Mapping of the design success criteria ("Output checks pull request") to steps:**
  - "A configuration without `evaluators` loads to the same objects and the same errors": steps 2 and 11.
  - "Each load rule gives a `ConfigError`": step 2.
  - "For `regex`, `json_match`, `tool_calls` and `latency`: the value, the assessment and the metadata" and the `json_match` cases: step 4.
  - "With the real `ddtrace` `Experiment.run`": steps 5 and 6.
  - "`sync_dataset_records` makes no update and no push": step 3.
  - "The summary and the gate": steps 8 and 9.
  - "`airedale --min-score 0.8` with a criteria-free task": step 9.
  - "`uv run ruff check .`, `uv run pyright` and `uv run pytest` pass": steps 11 and 12.
  - "The README documents the schema": step 10.

## 2. Starting conditions

- Verified: draft pull request [DataDog/airedale#94](https://github.com/DataDog/airedale/pull/94) is open from bookmark `romain.marcadier/deterministic-evaluators` to `main`. Its head `f7ee8fe` holds only `_docs/design.md`, and `main` is at `513c687` (`gh pr view 94 --repo DataDog/airedale --json headRefName,headRefOid,files`, 2026-12-10).
- Verified: all checks pass on head `f7ee8fe`, including `test-windows (py3.13)` (`gh pr checks 94 --repo DataDog/airedale`, 2026-12-10).
- Assumed: `_docs/plan.md` (this file) is committed on the bookmark before step 1. Check: `gh pr view 94 --repo DataDog/airedale --json files` lists `_docs/plan.md`. If false, stop and ask the Delivery Lead: the code must not start before the plan is in the pull request.
- Verified: `ddtrace==4.17.2` is pinned (`pyproject.toml:22`), and `uv run --frozen --offline python -c "import ddtrace; print(ddtrace.__version__)"` prints `4.17.2`.
- Verified: `async_experiment` accepts instances of `BaseEvaluator` and `BaseAsyncEvaluator`, and refuses an empty evaluator list (`ddtrace/llmobs/_llmobs.py:315-322`, `:1888-1891`). `ddtrace.llmobs.BaseEvaluator` is the same class as `ddtrace.llmobs._experiment.BaseEvaluator` (checked with `is` in the project environment).
- Verified: current tests build `TaskConfig`, `ExperimentRunSummary` and `ExperimentSummary` without the new fields (`tests/test_experiment.py:243`, `tests/test_cli.py:344`, `tests/test_summary.py:15-16`). So each new field needs a default that keeps the current behavior.
- Verified: `FakeExperimentService.evaluators` defaults to `()` and replaces the evaluators of the cell (`tests/conftest.py:284-288`, `:360-361`). `run_cell` always builds the task `t1` with `criteria=("c",)` (`tests/conftest.py:404`).
- Verified: `_check_json_value` refuses TOML dates and times, `inf` and `nan` (`src/airedale/config/gateway.py:76-100`).
- Verified: no test loads `examples/experiment.toml`. It loads without errors today (`load_experiment("examples/experiment.toml")` in the project environment).
- Verified: in the Planner sandbox, the tests of the files that this plan changes gave 473 passed and 5 failed. The 5 failures are in `tests/test_experiment_capture.py` and give `git_unsafe` (sandbox git rules). CI passes them on `f7ee8fe`.
- Unknown: the baseline on the machine of the Implementer. Step 1 records it.
- Verified: the other open pull requests change no file that this plan changes. [DataDog/airedale#96](https://github.com/DataDog/airedale/pull/96) changes `pyproject.toml` and `uv.lock` (no `ddtrace` change). [DataDog/airedale#91](https://github.com/DataDog/airedale/pull/91) changes `tests/test_pi_isolation.py` and a test support file. [DataDog/airedale#92](https://github.com/DataDog/airedale/pull/92) and [DataDog/airedale#93](https://github.com/DataDog/airedale/pull/93) change only `_docs/` files (`gh pr view <n> --json files`, 2026-12-10).
- Verified: CI runs `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest -rs` (`.github/workflows/ci.yml:36-108`).

## 3. Steps

1. **Baseline on the bookmark.** Run `jj git fetch`, then `jj new romain.marcadier/deterministic-evaluators@origin`, then `jj describe -m "wip: output checks for deterministic evaluators"` → run `uv run pytest -rs -p no:cacheprovider` and save the list of failed test ids → expect a run with no failures, or only failures that are not related to this work (in a sandbox, the 5 `git_unsafe` capture tests). Write the list into the hand-off comment.
   Proves: a later failure that is not in this list comes from this work.

2. **Parse evaluator entries** in `src/airedale/config/experiment.py`, with new tests in class `TestTaskEvaluators` of `tests/test_config_experiment.py` → `uv run pytest tests/test_config_experiment.py -q` → expect all current tests to pass without changes, and each new case to pass. The changes:
   - Add frozen dataclasses: a base `EvaluatorConfig` with `type`, `name`, `pass_threshold` (default `1.0`) and `report_only` (default `False`), and the subclasses `RegexEvaluatorConfig(pattern)`, `JsonMatchEvaluatorConfig(expected, mode)`, `ToolCallsEvaluatorConfig(forbid, require)` and `LatencyEvaluatorConfig(max_ms)`. Each one has `to_safe_dict()`, which returns the label, the type, `pass_threshold`, `report_only` and the keys of the type, as written.
   - `TaskConfig` gets `criteria: tuple[str, ...] = ()` and `evaluators: tuple[EvaluatorConfig, ...] = ()`. `TaskConfig.__post_init__` refuses a task that has no criteria and no evaluator that is not `report_only`, refuses a duplicate label, and refuses `rubric_score` and `decisions_rubric_score`. These checks also cover a configuration built in code.
   - Add `"evaluators"` to `_TASK_KEYS` and `_DEFAULTS_KEYS`. The value must be an array of tables.
   - `load_experiment` parses the `[defaults]` entries once without a task (unknown type, unknown key, values), and again for each task that does not set `evaluators`. Only the second parse applies the `latency` limit. A task with `evaluators = []` gets no entries.
   - The rules of the design section "Configuration schema" apply. `regex` patterns compile with `re.compile`. `json_match.expected` goes through `_check_json_value`, must not be an empty table, and `mode` is `subset` (default) or `exact`. `tool_calls` needs at least one non-empty list of strings, and a name can hold one `*`, only as its last character. `latency.max_ms` falls back to `latency_threshold_ms`, and both must be positive integers. The label pattern is `^[A-Za-z0-9_-]+$`, and the default label is the type. `command`, `python` and any other type give `unknown evaluator type '<type>' (supported: json_match, latency, regex, tool_calls)`.
   - Each error text names the task, the number of the entry (from 1), its label when known, and the key. Example: `Task 'count-files' evaluator 2 ('regex'): pattern is not a valid regular expression`.
   - The new cases: no `evaluators` (same `TaskConfig` as today); criteria-free with one evaluator; criteria-free with only `report_only` entries (error); `evaluators = []` with defaults (no entries); defaults inherited; defaults replaced; each error of the list above; `command` and `python` refused. Commit: `feat(config): parse deterministic evaluator entries for tasks`.
   Proves: the design criteria "A configuration without `evaluators` loads to the same objects and the same errors as `main`" and "Each load rule gives a `ConfigError` that names the task, the entry and the key".

3. **Pin the dataset records** in `tests/test_dataset.py` (no change to `src/airedale/dataset.py` is expected: `list(task.criteria)` already gives `[]`) → `uv run pytest tests/test_dataset.py -q` → expect three new tests to pass. For an unchanged task, `sync_dataset_records` calls no `append`, `update`, `delete` or `push` on a fake dataset that holds the current record. A task that only adds `evaluators` gets the same `task_to_record` value as without them. A criteria-free task stores `expected_output == {"criteria": []}`. If `dataset.py` needs a change, stop and report: the design says the record does not change. Commit: `test(dataset): pin records for tasks with evaluators`.
   Proves: the design criterion "`sync_dataset_records` makes no update and no push for an unchanged task, and for a task that only adds evaluators. A criteria-free task stores `{"criteria": []}`".

4. **Add the evaluators** in `src/airedale/scoring/deterministic.py` (new file with the license header, year 2026), export `build_evaluator` from `src/airedale/scoring/__init__.py`, and add `tests/test_deterministic.py` → `uv run pytest tests/test_deterministic.py -q` → expect all table cases to pass. The changes:
   - `RegexEvaluator`, `JsonMatchEvaluator`, `ToolCallsEvaluator` and `LatencyEvaluator` subclass the synchronous `ddtrace.llmobs.BaseEvaluator`, with `name` set to the label. `build_evaluator(config)` returns the right one.
   - The rules of the design sections "Evaluator results in LLM Observability" and "Scoring rules of each type" apply. A result is `EvaluatorResult(value=float, assessment="pass" | "fail", reasoning=<fixed text>, metadata=..., tags={"evaluator_type": <type>})`. With `output_data is None`, the result is `0.0`, `fail` and `The run failed: there is no output to check.` A missing or wrong field raises `DeterministicEvaluatorError` with a fixed text, for example `checks.run_ms is missing`. The evaluators keep no state between calls.
   - `json_match` uses one recursive equality function, one leaf-path function (a path is a tuple of keys), and one answer parser (whole answer, then exactly one fenced block).
   - The cases: `regex` found, not found, empty answer, inline flag. `tool_calls` exact, prefix, nested records, records with an error, a record without a string name, and the metadata with at most 50 distinct names. `latency` at the limit, above the limit, and `checks` missing (error). `json_match`: `expected = { a = {} }` gives `1.0` for `{"a": {}}` and `0.0` for `{"a": {"b": 1}}`; in `exact` mode `{ a = 1 }` gives `0.5` for `{"a": 1, "extra": {}}`; `[true]` does not match `[1]`; `[{"x": true}]` does not match `[{"x": 1}]`; `12` matches `12.0`; `NaN` in the answer matches nothing; a key `"a.b"` is not the path `a` then `b`; one fenced block is parsed and two are not; a scalar `expected`.
   - A marker test: the answer, the tool arguments and the JSON keys of the answer hold the string `MARKER-7f3a`. No `reasoning`, no error text and no metadata value holds it. Commit: `feat(scoring): add regex, json_match, tool_calls and latency evaluators`.
   Proves: the design criteria "For `regex`, `json_match`, `tool_calls` and `latency`: the value, the assessment and the metadata match a table of cases. No reasoning text holds a marker string" and the `json_match` cases criterion.

5. **Add `checks.run_ms` to the task output** in `src/airedale/types.py` (`HarnessResult.checks: dict[str, Any] | None = None`; `to_output_data()` adds `checks` when it is not `None`) and in `_task_body` of `src/airedale/experiment.py`. Read `time.monotonic()` right after `runner.run(...)` returns, and set `result.checks = {"run_ms": <ms>}` only when the task has a `latency` entry. In `tests/conftest.py`, add `task` and `config` parameters to `run_cell` (default: the current `t1` task), add `FakeExperimentService.use_cell_evaluators` (default `False`; when `True`, `async_experiment` uses the evaluators that `_run_cell` passes), and keep the keyword arguments of `async_experiment` in `service.experiment_kwargs` → `uv run pytest tests/test_experiment_evaluators.py tests/test_experiment_capture.py -q` → expect two results. With a `latency` entry and a fake runner that sleeps 0.05 seconds, `rows[0]["output"]["checks"]["run_ms"]` is a float of at least 50. Without a `latency` entry, the output has no `checks` key, and `tests/test_experiment_capture.py:107-111` passes unchanged. Commit: `feat(experiment): record the agent run time for latency checks`.
   Proves: the design invariant "the same output keys" for configurations without the new evaluators, and the `latency` input.

6. **Build the evaluator list of each cell** in `_run_cell` of `src/airedale/experiment.py`: the judge first (only when `task.criteria` is not empty), then `build_evaluator(entry)` for each entry. The changes:
   - When the task has entries, `config["evaluators"]` gets the `to_safe_dict()` values.
   - A cell without a judge has no `judge_model` and no `judge_type` in its `tags`, and no `judge_model`, `judge_type` or `decisions_threshold` in its `config`.
   - `ExperimentRunSummary` gets `scored_labels: tuple[str, ...] | None = None` and `report_only_labels: tuple[str, ...] = ()`. `_run_cell` fills them in.

   Tests in `tests/test_experiment_evaluators.py`, with `use_cell_evaluators = True` and the judge replaced by a fake `rubric_score` evaluator (monkeypatch `experiment_module.RubricEvaluator`) → `uv run pytest tests/test_experiment_evaluators.py -q` → expect these cases to pass:
   - With criteria, `regex` and `tool_calls`, each row has the labels `rubric_score`, `regex` and `tool_calls`.
   - A criteria-free task never constructs the fake judge, and its rows have no `rubric_score`.
   - A runner that raises gives `value 0.0` and `assessment "fail"` for each deterministic label.
   - `service.experiment_kwargs["config"]["evaluators"]` holds the safe dicts.
   - A task without entries gives `tags` and `config` key sets equal to the current ones (a literal set in the test).
   - The summary has `scored_labels == ("rubric_score", "regex", "tool_calls")`.

   Commit: `feat(experiment): run deterministic evaluators next to the judge`.
   Proves: the design criterion "With the real `ddtrace` `Experiment.run`, a cell with criteria, `regex` and `tool_calls` gives rows with the three labels. A criteria-free cell has no judge label and makes no judge call. A failed run gives `0.0` and `fail` for each deterministic label", and the invariant "the same experiment `config` and tags".

7. **List the labels in the dry run.** In `_print_matrix` of `src/airedale/experiment.py`, add ` [evaluators=<labels joined by commas>]` after the task id, only when the task has entries or no criteria. `run_experiments` passes the judge type that the labels need → test with `capsys` in `tests/test_experiment.py` → `uv run pytest tests/test_experiment.py -q -k dry_run` → expect three results. A configuration without entries prints the same line as today (a literal string in the test). A task with criteria and a `regex` entry prints `[evaluators=rubric_score,regex]`. A criteria-free task prints `[evaluators=regex]`. Commit: `feat(experiment): list evaluator labels in the dry-run matrix`.
   Proves: the design invariant "the same dry-run text", and that users can see the labels without a run.

8. **Aggregate several evaluators in the summary** in `src/airedale/summary.py`, with `_to_experiment_summaries` in `src/airedale/experiment.py` passing the labels. The changes:
   - `ExperimentSummary` gets `scored_labels: tuple[str, ...] | None = None`, `report_only_labels: tuple[str, ...] = ()`, and a per-label record of values (`None` for an error), passes and errors.
   - With `scored_labels is None`, `add_row` keeps the current code path (`EVALUATOR_NAMES`).
   - Otherwise the rules of the design section "Summary and `--min-score`" apply: a task error is one error; a missing, failed or invalid scored label makes the row an error; the row score is the lowest scored value; the row passes when all scored labels pass; `report_only` labels change only their own record.
   - `render_summary` adds an `  EVALUATORS` block after the TIMEOUTS block and before the closing separator, and the legend line of the design, only when a cell has more than one label. Each line is `  <model> | <scenario> | <task>: <label> <mean> (<passes>/<count> pass[, <n> errors][, report only]), ...`.

   Tests in `tests/test_summary.py` → `uv run pytest tests/test_summary.py -q` → expect these cases to pass:
   - `render_summary` gives equal lines for the same `rubric_score` rows with `scored_labels=None` and with `("rubric_score",)`, without the block or the legend line.
   - `rubric_score 0.9` and `regex 1.0` give `0.9`. `rubric_score 1.0` and `regex 0.0` give `0.0`.
   - Pass needs all scored labels.
   - A missing scored label is an error.
   - A `report_only` label with `0.0` or with an error leaves the score and the error count unchanged.
   - The block and the legend line show for a cell with two labels.

   Commit: `feat(summary): aggregate several evaluators for each run`.
   Proves: the design criterion "The summary and the gate: the output for one judge label is the same text as on `main`; the row score is the lowest scored value; a row passes only when all scored labels pass; a missing scored label is an error; a `report_only` label changes nothing".

9. **Name the failed labels in the gate**, and test the gate from the CLI. In `src/airedale/score_gate.py`, `check_scores` keeps its pass rule. For a failed cell that has more than one scored label, `format_report` adds `evaluator errors: <label> in <n> of <m> runs` and `below <X>: <label> in <n> of <m> runs, ...`. Cells with one scored label keep the current text. Tests:
   - In `tests/test_score_gate.py`: labels `a` and `b`, five runs, `a` is `0.0` in run 1 and `b` is `0.0` in run 2.
   - In `tests/test_cli.py`: `main([<toml>, "--min-score", "0.8", "--no-progress"])` with a criteria-free task and `runs = 2`, in two configurations. In the single-label configuration, the task has one `regex` entry. In the two-label configuration, it has the same `regex` entry and a `tool_calls` entry with `forbid = ["Write"]`; the fake runner records no tool call, so that entry passes in both runs. The test patches `experiment_module.enable_llmobs`, `experiment_module.dataset_module.get_or_create_dataset` (returns `ddtrace_experiment.dataset`), `experiment_module.find_launcher`, `experiment_module.managed_servers` and `experiment_module.create_runner`, as `tests/test_experiment.py:704-730` does. It also sets `use_cell_evaluators = True`.

   → `uv run pytest tests/test_score_gate.py tests/test_cli.py -q` → expect these results:
   - The two-label case fails the gate, and the report has `below 0.80: a in 1 of 5 runs, b in 1 of 5 runs`.
   - The current report assertions pass unchanged.
   - In both configurations, the CLI exits `0` when the answer matches in both runs.
   - Single-label configuration, answer of run 2 does not match: the CLI exits `3`. The stderr line that starts with `score gate: FAIL` is exactly `score gate: FAIL <model> / <scenario> / <task>: mean 0.50 < 0.80 (2 scored)`, with no label, because a cell with one scored label keeps the current report text (`src/airedale/score_gate.py:84-86`).
   - Two-label configuration, answer of run 2 does not match: the CLI exits `3`. The stderr line that starts with `score gate: FAIL` has `mean 0.50 < 0.80 (2 scored)` and `below 0.80: regex in 1 of 2 runs`, and does not name `tool_calls`.

   Commit: `feat(score-gate): name the evaluators that fail the gate`.
   Proves: the gate part of the design criterion "The summary and the gate" (the two-label example), and the criterion "`airedale --min-score 0.8` with a criteria-free task and a fake runner exits `0` when all checks pass in all runs, and `3` when one check fails in one run".

10. **Write the docs and the example.**
    - `README.md`: the task fields table (`criteria` is optional; add `evaluators`), the `[defaults]` table (`evaluators` defaults the task field and is replaced, not merged), and a new subsection "Deterministic evaluators" after the task fields. It has the schema tables, the label rules, the scoring rules, a table of tool names for each engine, the `checks` field, and the summary and gate rules. Also update the `--min-score` lines of the CLI reference and of "Run in CI".
    - `AGENTS.md`: section 2.1 (example and notes), section 3 (`scoring/deterministic.py`), section 5 (evaluator list, `config["evaluators"]`, `checks`) and section 7 (gate rule).
    - `examples/experiment.toml`: one task with a `json_match` and a `tool_calls` entry.
    - A test in `tests/test_config_experiment.py` loads `examples/experiment.toml` and checks the labels of that task.

    → run `uv run pytest tests/test_config_experiment.py -q -k example` and `grep -nE 'type = "(command|python)"' README.md AGENTS.md examples/experiment.toml` → expect the test to pass and the grep to print nothing, because these types come in the second pull request. Commit: `docs: document deterministic evaluators`.
    Proves: the design criterion "The README documents the schema, the defaults rule, the label rules, the score rule, the tool names of each engine and the `checks` field. `AGENTS.md` sections 2.1, 3, 5 and 7 and `examples/experiment.toml` match the code".

11. **Run the full local checks:** `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright`, and `uv run pytest -rs -p no:cacheprovider` → expect format, lint and pyright with no findings, and a list of failed test ids equal to the baseline list of step 1. No current test may have a changed assertion: `jj diff --from romain.marcadier/deterministic-evaluators@origin --to @ tests/` must show only added tests, the fixture parameters of step 5, and new imports.
    Proves: the design criteria "A configuration without `evaluators` ... All current tests pass without changes to their assertions" and the local part of "`uv run ruff check .`, `uv run pyright` and `uv run pytest` pass on Linux".

12. **Push and update the pull request.** Set the bookmark on the last commit, and run `jj git push --bookmark romain.marcadier/deterministic-evaluators` (this signs the commits). Then update the description of [DataDog/airedale#94](https://github.com/DataDog/airedale/pull/94): why, then what, with no reference to the internal tracker → `gh pr view 94 --repo DataDog/airedale --json headRefOid,isDraft,files` → expect the new head, `isDraft: true`, and the files of steps 2 to 10 plus `_docs/design.md` and `_docs/plan.md`. The CI jobs `checks (format, lint)`, `test (py3.11)` to `test (py3.14)` and `test-windows (py3.13)` start on that head. Do not wait for them: the Reviewer's readiness check reads the result. No new CI step for Windows.
    Proves: the delivery on the pull request, and the CI part of the design criterion "`uv run ruff check .`, `uv run pyright` and `uv run pytest` pass on Linux. The Windows job passes, without new Windows-only steps" (read by the Reviewer).

## 4. Safe stop and recovery

- **Safe stop points:** after each commit of steps 2 to 10. Each commit leaves the tests of its step passing. Stop with a hand-off comment that names the last commit, the next step, and the failed test ids compared with the baseline of step 1.
- **A step fails twice:** two attempts at the same failing test. Stop. Report the test id, the observed value, the expected value and the cause if known. Do not change the design to make a test pass.
- **The code differs from the design premises:** for example, `ddtrace` does not run a `BaseEvaluator` in a thread, the row shape is not `evaluations[<label>]`, or `dataset.py` needs a change in step 3. Stop and report to the Delivery Lead with the file and line. The design decides; the plan does not change it.
- **An existing test needs a changed assertion:** stop. This breaks the invariant of the design. Report the test and the reason.
- **A dependency seems necessary:** stop. This plan adds no dependency, and `CONTRIBUTING.md` asks for minimal dependencies.
- **Undo a step:** `jj undo` for the last operation, or `jj abandon <change>` for an unpushed change. Do not rewrite pushed commits without asking Romain.
- **`main` moves:** update the bookmark with a merge commit, not a rebase (the `jj-pr-update` skill). Then run step 11 again.
- **The design and plan files:** `_docs/design.md` and `_docs/plan.md` stay in the pull request until the workflow step that removes them.

## 5. Follow-up

- **Second pull request: `command` and `python` evaluators.** What: the command runner in the live workspace (`src/airedale/workspace_checks.py`), the `checks.commands` record, the private report, and the `python` evaluator boundary of the approved design. Why: the design delivers them separately so that their security review does not block the output checks. Evidence: `_docs/design.md`, sections "Delivery in two pull requests", "Command execution boundary" and "Python evaluator boundary", and the success criteria under "Workspace and code checks pull request".
