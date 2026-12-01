# Plan: multi-run experiment summary with score, interval, pass, and error reporting

## Execution brief

- **Outcome:** the CLI summary reads the rows of all repetitions, and shows `Score`, `95% CI`, `Pass`, `Errors` and mean `Latency` for each cell and for `TOTAL`, as the approved design `_docs/design.md` describes (pull request [DataDog/airedale#79](https://github.com/DataDog/airedale/pull/79), head `0ebb645`).
- **Scope:** `src/airedale/experiment.py`, `src/airedale/summary.py`, `tests/conftest.py`, `tests/test_experiment.py`, a new `tests/test_summary.py`, and one line of `AGENTS.md`.
- **Not in scope:** the paired scenario comparison and `--seed` (item 3 of [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39)), per-run JSONL export ([DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36)), CI exit codes ([DataDog/airedale#44](https://github.com/DataDog/airedale/issues/44)), and any change to the evaluators or to the data sent to LLM Observability.
- **Riskiest step:** step 6, the multi-run test on the real `ddtrace` experiment code. It is the only check that the real `ddtrace` result shape matches what the reader expects.
- **First action:** on the branch of [DataDog/airedale#79](https://github.com/DataDog/airedale/pull/79), run `uv sync --locked --prerelease=allow && uv run pytest -q` and record that the suite passes before any code change.

The functions below are the new interfaces. They fix names so that the tests in the steps can call them; the bodies follow the design.

```python
# src/airedale/experiment.py
def _collect_rows(result: Any) -> tuple[list[dict[str, Any]], str | None]:
    """Return the rows of all runs, and a warning text when a run could not be read."""

# src/airedale/summary.py
EVALUATOR_NAMES = ("rubric_score", "decisions_rubric_score")

def hoeffding_interval(scores: Sequence[float]) -> tuple[float, float] | None:
    """mean ± sqrt(ln(40) / (2n)), limited to 0..1; None when len(scores) < 2."""

def total_score(cells: Sequence[ExperimentSummary]) -> tuple[float | None, tuple[float, float] | None, int]:
    """Mean of the cell scores, weighted Hoeffding interval, and K (cells with a score)."""

def render_summary(summaries: list[ExperimentSummary]) -> list[str]:
    """Lines of the table, the legend and the warnings; print_summary prints them."""
```

## Starting conditions

- Verified (`gh pr view 79 -R DataDog/airedale --json files,headRefName`): the branch is `romain.marcadier/complete-experiment-summary`, and its only change from `main` (`70deee5`) is `_docs/design.md`.
- Verified (`gh pr checks 79 -R DataDog/airedale`): at head `0ebb645`, `test (py3.11)` to `test (py3.14)`, `test-windows (py3.13)` and `checks (format, lint)` pass. The CI commands are `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest` (`.github/workflows/ci.yml`).
- Verified (`gh pr checks` on [DataDog/airedale#77](https://github.com/DataDog/airedale/pull/77), [DataDog/airedale#78](https://github.com/DataDog/airedale/pull/78) and [DataDog/airedale#79](https://github.com/DataDog/airedale/pull/79)): `verify LICENSE-3rdparty.csv` fails on all 3 open pull requests, and #79 changes only a Markdown file. This plan does not fix that check, and does not change dependencies.
- Verified (`ddtrace` `v4.17.2`, `ddtrace/llmobs/_experiment.py`): `Experiment.run` loops `for run_iteration in range(self._runs)` and appends one `ExperimentRun` (with `.rows`) for each repetition; `_build_result` returns `rows = run_results[0].rows` and `runs = run_results`. Each row has `error` (a mapping with `message`), and each evaluator entry is `{"value": ..., "error": ..., **extras}`, where the extras hold `assessment`.
- Verified (`src/airedale/scoring/rubric.py:281`, `src/airedale/scoring/decisions.py:120`): both evaluators give a `value` in 0–1 and set `assessment` to `"pass"` or `"fail"`.
- Verified (`tests/conftest.py:336`): the `run_cell` fixture always passes `runs=1` to `_run_cell`.
- Verified (`grep -rn '"rows"' tests`): 4 tests mock `experiment.run` with `{"rows": []}` (`tests/test_experiment.py:161`, `tests/test_experiment_errors.py:247` and `:450`, `tests/test_decisions_integration.py:240`). No test reads the output of `print_summary`.
- Verified (`python3`, `math.log(40)`): the half-widths of the test values are 0.4295 (10 scores), 0.6791 (4 scores), 0.7841 (3 scores), 0.1358 (100 scores), and 0.5368 for the `TOTAL` weighting case.
- Assumed: the Implementer has `uv` and network access for `uv sync`, as for earlier pull requests in this repository.
- Unknown: whether `FakeExperimentService` (`tests/conftest.py:203`) supports `runs > 1` without a change → step 6 shows it; if `ddtrace` calls a method that the fake does not have, add that method to the fake as a no-op, and do not change `src/`.

## Steps

1. **Baseline recorded** — on the pull request branch, run the commands of the first action → `uv sync --locked --prerelease=allow && uv run pytest -q` → expect all tests pass, and note the count of passed tests.
   Proves: a later failure comes from this change, not from the starting state.

2. **All repetitions are read** — in `src/airedale/experiment.py`, add `_collect_rows`, add `row_warning: str | None = None` to `ExperimentRunSummary`, make `_run_cell` (line 299–306) use `_collect_rows` for `rows` and `row_warning`; in `src/airedale/summary.py`, add the field `warning: str | None = None` to `ExperimentSummary` (line 22); in `_to_experiment_summaries` (line 374), copy `row_warning` to `ExperimentSummary.warning`; add class `TestCollectRows` to `tests/test_experiment.py` and change the mock of `TestPerRunWorkspaces::test_fresh_workspace_and_runner_per_run` (line 161) to return 3 mapping runs → `uv run pytest tests/test_experiment.py -q` → expect all pass.
   Rules for `_collect_rows`: a non-empty list in `result["runs"]` is the only source; a mapping run gives its `"rows"`, another run gives its `.rows`; a run whose rows are missing, are not a list, or hold an item that is not a mapping is skipped. The warning text is `1 of 3 runs has an unsupported shape and was not counted` (with the real counts), or `the runs value is not a list, so no runs were counted`. Top-level `rows` is read only when `runs` is absent, `None` or `[]`. A `result` that is not a mapping gives `([], None)`, as today.
   Tests: `test_fallback_to_top_level_rows[absent]`, `[none]` and `[empty]` (rows equal top-level `rows`, warning `None`); `test_non_empty_runs_ignore_top_level_rows`; `test_attribute_and_mapping_runs_give_same_rows`; `test_unsupported_run_is_skipped_with_warning` (3 runs, run 2 without rows, top-level `rows` = rows of run 1 → rows of runs 1 and 3, and the warning `1 of 3 runs has an unsupported shape and was not counted`); `test_runs_not_a_list_reads_no_rows` (rows `[]`, the warning, top-level `rows` not read); `test_run_cell_passes_warning_to_cell_summary` (a fake `LLMObs.async_experiment`, as in `TestPerRunWorkspaces`, whose `run()` returns 3 mapping runs of 1 row each, with run 2 without rows → `_run_cell` gives `row_warning` `1 of 3 runs has an unsupported shape and was not counted`, and `_to_experiment_summaries` gives 1 cell with `num_runs == 2` and the same text in `warning`). The changed per-run test asserts `len(summary.rows) == 3`.
   Proves: all repetitions are read; top-level `rows` is never read when `runs` is a non-empty list; a run that cannot be read gives a warning on the cell summary, and the cell counts only the readable runs, not the first run only. This step is a complete commit: the field that it writes is declared in this step.

3. **Rows are classified** — in `src/airedale/summary.py`, add `EVALUATOR_NAMES` and the fields `scores: list[float]`, `passes: int` and `errors: int` to `ExperimentSummary`, and make `add_row` (line 42) put each row in one class in this order: task error (`row["error"]["message"]` is not empty), evaluator error (no entry with a name in `EVALUATOR_NAMES`, a non-empty `error`, or a `value` that is not an `int` or `float`, is a `bool`, or is not finite), scored; tokens, tool calls and latency are added for every row, as today → add classes `TestRowClasses`, `TestEvaluators` and `TestPass` to the new file `tests/test_summary.py` → `uv run pytest tests/test_summary.py -q` → expect all pass.
   Tests: `TestRowClasses::test_task_error_with_judge_score_is_an_error_not_a_score` (task error with `value 0.0` → `errors 1`, `scores []`); `TestRowClasses::test_evaluator_failures_count_as_errors[error]`, `[missing]` and `[none-value]` (each → `errors 1`, `scores []`); `TestRowClasses::test_row_with_both_errors_counts_once` (`errors 1`); `TestEvaluators::test_rubric_and_decisions_give_same_score_and_pass` (same rows under each name → same `scores` and `passes`); `TestPass::test_pass_counts_all_runs_in_denominator` (1 pass, 1 fail, 1 task error → `passes 1`, `num_runs 3`).
   Proves: both evaluators are read the same way; errored rows are not in `Score` and are never a pass; a row counts as at most 1 error, so scored rows = `Runs` − `Errors`.

4. **Intervals are computed** — in `src/airedale/summary.py`, add `hoeffding_interval` and `total_score` (only the standard library: `math`, `statistics.fmean`), with the formulas of the design → add classes `TestCellInterval` and `TestTotal` (number-level tests) to `tests/test_summary.py` → `uv run pytest tests/test_summary.py -q` → expect all pass.
   Tests: `TestCellInterval::test_unclipped_interval` (10 × `0.5` → about `(0.0705, 0.9295)`); `TestCellInterval::test_upper_end_is_limited` (`0.6, 0.8, 0.7, 0.9` → mean `0.75`, interval `(0.0709, 1.0)`); `TestCellInterval::test_one_score_has_no_interval` (`None`); `TestCellInterval::test_coverage_for_three_binary_scores` (the 8 possible outcomes of 3 scores that are each 0 or 1, with a true mean of `0.50`: each outcome gives an interval that contains `0.50`; this is the case where a Student t interval has only 75% coverage); `TestTotal::test_weights_each_cell_the_same` (cells of 2 × `0.2` and 8 × `0.6` → score `0.40`, half-width about `0.5368`, `K = 2`; the test also asserts that the score is not `0.52`); `TestTotal::test_cell_without_score_is_left_out` (100 × `1.0` and an all-error cell → score `1.0`, interval about `(0.8642, 1.0)`, `K = 1`).
   Proves: each interval uses the Hoeffding formula of the design and stays inside 0–1; for 3 runs with scores of 0 or 1 and a true mean of 0.50, all 8 outcomes are covered; `TOTAL` gives each cell with a score the same weight and leaves out cells without a score. The tests do not prove 95% coverage for every score distribution: that claim comes from Hoeffding's inequality, which holds when the scored runs are independent, come from the same distribution, and have scores in 0–1 (the assumptions of the design).

5. **Table shows the new columns** — in `src/airedale/summary.py`, add `render_summary` and make `print_summary` (line 114) print its lines; remove the fixed `columns` widths (line 119) and `_format_row` cutting (line 184): each column is as wide as its longest value or header, and only `Model`, `Scenario` and `Task` are cut (24, 16, 18); column order, legend and warning lines as in the design; `Latency` is `total_latency_ms / num_runs` (`-` when `num_runs` is 0) → add classes `TestFormat`, `TestSameOutput`, `TestTotalRow` and `TestIssueReproduction` to `tests/test_summary.py`, with a local helper that cuts each table line at the start positions of the headers → `uv run pytest tests/test_summary.py -q` → expect all pass.
   Legend lines: `Score: mean of runs without errors. 95% CI: Hoeffding interval, assumes independent runs.` and `Pass: passed runs / all runs. Latency: mean per run. TOTAL: same weight for each cell with a score.`; when `K` is smaller than the number of cells, a third line `TOTAL Score covers K of M cells.` (real numbers). Each warning line is `warning: <model> / <scenario> / <task>: <text>` and comes after the legend.
   Tests: `TestFormat::test_numbers_are_not_cut` (a cell with 100 runs and 100 passes shows `100/100`); `TestFormat::test_long_model_name_is_cut_to_24`; `TestFormat::test_latency_is_the_mean` (2 rows of 1 s and 3 s → `2.0s`); `TestFormat::test_legend_names_hoeffding_interval`; `TestFormat::test_warning_line_after_legend`; `TestFormat::test_dashes_for_one_and_zero_scores` (1 score → `95% CI -`; 0 scores → `Score -` and `95% CI -`); `TestFormat::test_printed_cell_intervals` (10 × `0.5` → `Score 0.50`, `95% CI 0.07-0.93`; `0.6, 0.8, 0.7, 0.9` → `Score 0.75`, `95% CI 0.07-1.00`); `TestSameOutput::test_same_rows_print_same_text`; `TestTotalRow::test_total_weighting_row` (cell of 4 runs with 2 task errors and 2 × `0.2`, cell of 8 × `0.6` → `TOTAL` `Runs 12`, `Errors 2`, `Score 0.40`, `95% CI 0.00-0.94`, not `0.52` or `0.09-0.95`, and `Latency` = mean of the 12 rows); `TestTotalRow::test_total_without_score_cell` (`Score 1.00`, `95% CI 0.86-1.00`, legend `TOTAL Score covers 1 of 2 cells.`); `TestTotalRow::test_printed_pass_ratios` (cell one has 1 pass, 1 fail and 1 task error; cell two has 2 passes → the cell rows show `Pass 1/3` and `Pass 2/2`, and the `TOTAL` row shows `Pass 3/5` (all passes over all runs) and `Errors 1`); `TestIssueReproduction::test_issue_reproduction_counts_all_runs` (the 3 runs of the script in [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39), built with `Experiment._build_result`, go through `_collect_rows`, `ExperimentRunSummary`, `_to_experiment_summaries` and `print_summary` → `Runs 3`, `Input 300`, `Tools 3`, `Score 0.50`, `95% CI 0.00-1.00`, `Pass 0/3`, `Latency 2.0s`).
   Proves: the table shows the columns, widths, legend and warnings of the design; `Pass` prints the passes over all runs, errored runs included, for each cell and for `TOTAL`; numbers are never cut; the same rows always print the same text; the reproduction of the bug now gives the correct counts through the real reader.

6. **Real multi-run experiment is summarized** — in `tests/conftest.py`, add a `runs: int = 1` keyword to the `run()` function of the `run_cell` fixture (line 321) and pass it at line 336; add `TestMultiRun::test_summary_counts_all_repetitions` to `tests/test_summary.py`: `ddtrace_experiment.evaluators` holds one `BaseAsyncEvaluator` named `rubric_score` that returns `EvaluatorResult` values `1.0`, `0.0`, `0.5` in order (`assessment` `"pass"` when the value is at least 0.8), and the runner returns 100 input tokens and 1 tool call → `uv run pytest tests/test_summary.py::TestMultiRun tests/test_experiment_errors.py -q` → expect all pass, and the printed cell row has `Runs 3`, `Input 300`, `Tools 3`, `Score 0.50`, `95% CI 0.00-1.00`, `Pass 1/3`, `Errors 0`.
   Proves: with the real `ddtrace` 4.17.2 `Experiment.run` and `runs = 3`, `_run_cell` gives the rows of all 3 repetitions to the summary, and the existing error tests still pass with the changed fixture.

7. **Documentation matches the code** — change `AGENTS.md:501` to `summary.py             post-run summary table: score, interval, pass, errors, latency, tokens` and the module docstring of `src/airedale/summary.py` (lines 5–11) to name the new columns → `uv run ruff format --check . && uv run ruff check --no-fix .` → expect no finding.
   Proves: contributors read the correct role of `summary.py`.

8. **Whole change is verified end to end** — run every CI command on the final tree → `uv run ruff format --check . && uv run ruff check --no-fix . && uv run pyright && uv run pytest -q`, then `git diff origin/main -- pyproject.toml uv.lock` and `git diff origin/main -- src/airedale/cli.py` → expect all commands pass, the test count is the baseline of step 1 plus the new tests, and both diffs are empty.
   Proves: the suite, lint, format and type checks pass offline; no new dependency and no new CLI flag.

Make one commit with `jj commit` after step 2 (`fix(experiment): read the rows of all repetitions`), one after step 6 (`feat(summary): report score, interval, pass, errors and mean latency`), and one after step 7 (`docs: describe the new summary columns`). Each commit body says what and why, as the "Version control" section of `AGENTS.md` asks.

### Acceptance criteria map

Each design acceptance criterion, with its check and its step.

- Multi-run integration test → `tests/test_summary.py::TestMultiRun::test_summary_counts_all_repetitions` → step 6.
- Adapted reproduction → `tests/test_summary.py::TestIssueReproduction::test_issue_reproduction_counts_all_runs` → step 5.
- Fallback → `tests/test_experiment.py::TestCollectRows::test_fallback_to_top_level_rows` (3 cases) and `::test_non_empty_runs_ignore_top_level_rows` → step 2.
- Run shapes → `tests/test_experiment.py::TestCollectRows::test_attribute_and_mapping_runs_give_same_rows` → step 2.
- Unsupported shape → `tests/test_experiment.py::TestCollectRows::test_unsupported_run_is_skipped_with_warning`, `::test_runs_not_a_list_reads_no_rows` and `::test_run_cell_passes_warning_to_cell_summary` (step 2), and `tests/test_summary.py::TestFormat::test_warning_line_after_legend` (step 5).
- Both evaluators → `tests/test_summary.py::TestEvaluators::test_rubric_and_decisions_give_same_score_and_pass` → step 3.
- Error classes → `tests/test_summary.py::TestRowClasses` (3 tests, 5 cases) → step 3.
- Cell interval → `tests/test_summary.py::TestCellInterval` (step 4), and `::TestFormat::test_printed_cell_intervals` and `::TestFormat::test_dashes_for_one_and_zero_scores` (step 5).
- Coverage → `tests/test_summary.py::TestCellInterval::test_coverage_for_three_binary_scores` → step 4. It checks the 8 outcomes of 3 binary scores with a true mean of 0.50; the general 95% claim comes from Hoeffding's inequality and its assumptions.
- `Pass` → `tests/test_summary.py::TestPass::test_pass_counts_all_runs_in_denominator` (step 3, counters) and `::TestTotalRow::test_printed_pass_ratios` (step 5, printed `Pass 1/3` on the cell row and `Pass 3/5` on the `TOTAL` row).
- `TOTAL` weighting → `tests/test_summary.py::TestTotal::test_weights_each_cell_the_same` (step 4) and `::TestTotalRow::test_total_weighting_row` (step 5).
- `TOTAL` with a cell that has no score → `tests/test_summary.py::TestTotal::test_cell_without_score_is_left_out` (step 4) and `::TestTotalRow::test_total_without_score_cell` (step 5).
- Format → `tests/test_summary.py::TestFormat` → step 5.
- Same output → `tests/test_summary.py::TestSameOutput::test_same_rows_print_same_text` → step 5.
- Command check → step 8 commands.
- Diff check → step 8 `git diff` commands.
- No top-level `rows` read when `runs` is non-empty → step 2 tests, and the Reviewer checks that `_collect_rows` is the only reader of `result["rows"]` (`grep -n '"rows"' src/airedale/experiment.py`).

## Safe stop and recovery

- **Invariants:** no change to the evaluators, to the data sent to LLM Observability, to `pyproject.toml`, to `uv.lock` or to the CLI flags; unit tests stay offline.
- **Stop conditions:** stop and send the issue back to design if one of these occurs: the real `ddtrace` rows in step 6 have no `assessment` for a rubric result (`Pass 0/3` instead of `1/3`); `runs` is not a list in the real result; a hand computation of an interval differs from a design value. In each case, the design rule is wrong for the real data, and the plan cannot fix that alone.
- **Resume:** each of steps 2 to 8 ends with passing tests; after a stop, start again from the last commit and rerun the command of the next step.
- **Last reversible point:** all steps are reversible until the pull request is merged; after the merge, revert the commits. No data or configuration depends on the table, so no forward recovery is necessary.
