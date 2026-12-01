# Design — revision 2

### Changes from revision 1

- The interval is now a Hoeffding interval, not a Student t interval. Reason: for 3 scores that are each 0 or 1 with equal chance, the clipped t interval covers the true mean only 75% of the time; the Hoeffding interval covers it at least 95% of the time for any score distribution in 0–1, when the runs are independent.
- The design now states what each interval estimates and the conditions for it to be valid. The legend line names the method.
- The `TOTAL` interval now treats the cells as a fixed set (no sampling of cells). It is a Hoeffding interval for the mean of the cell means, built from the runs of all cells.
- A non-empty `runs` list is now the only source of rows. A run with an unsupported shape adds a warning under the table and is never replaced by top-level `rows`.
- The `TOTAL` test now uses cells with 2 and 8 valid rows, and checks the score and the interval against the values that pooling all rows would give.

Tier: Medium. Risk classification: standard (reason: the change affects only the local CLI summary text; it sends no new data, changes no configuration, API or dependency, and a revert removes it fully).

Tracks items 1 and 2 of [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39). Facts were checked on `DataDog/airedale` `main` at `70deee5` and in `ddtrace` 4.17.2 (`ddtrace/llmobs/_experiment.py`).

## Decision requested

Approve this behavior for the CLI summary table:

1. The summary reads the rows of **all** repetitions from `result["runs"]`. It uses the top-level `result["rows"]` only when `runs` is absent or empty.
2. Each cell gets 4 new columns: `Score` (mean evaluator score), `95% CI` (Hoeffding interval, inside 0–1), `Pass` (`passed/runs`), and `Errors` (rows with a task error or an evaluator error). `Latency` becomes the mean per run.

Recommendation: approve. The main costs:

- Rows with a task error or an evaluator error are not in `Score`. A scenario that fails often can show a good `Score`; the `Pass` and `Errors` columns show the failures.
- The interval is wide for few runs (half-width 0.78 with 3 runs, 0.43 with 10 runs, 0.25 with 30 runs). Reason: it gives the 95% guarantee without an assumption about the score distribution; a narrower interval needs such an assumption, and that assumption is false for scores near 0 or 1.

There is no `--seed` flag, because the interval does not use random resampling.

## Decisions

Each line gives the selected behavior and its reason.

- **Evaluators:** read the row entry named `rubric_score` or `decisions_rubric_score` (only one of the two runs in a cell, selected by `judge_type`). Reason: these are the 2 names that Airedale sets; a known-name lookup makes sure that an extra evaluator does not silently become the score.
- **Task errors:** a row with a task error (`row["error"]["message"]` is not empty, the same test that `ddtrace` uses in its own summary) counts as 1 error. It is not in `Score` and does not count as a pass. Reason: `ddtrace` runs the evaluator on a failed task with `output=None`, so the judge gives a score to an empty answer; that score tells nothing about answer quality.
- **Evaluator errors:** a row without a task error, but with no evaluator entry, an evaluator `error`, or a `value` that is not a number, counts as 1 error. It is not in `Score` and does not count as a pass. Reason: there is no valid score to use.
- **Rows with both errors:** count once, as a task error. Reason: the evaluator error is then a result of the task error, and one count per row keeps this rule true: scored rows = `Runs` − `Errors`.
- **`Errors` column:** one number (task errors plus evaluator errors). Reason: the table is already wide; the error type of each row is in LLM Observability.
- **`Runs` column:** the number of rows that the summary read for the cell (dataset rows × repetitions). Each cell uses a single-record dataset view, so this is the number of repetitions. Reason: it is the denominator of `Pass` and of mean latency, so the user can check both.
- **Source of rows:** when `result["runs"]` is a non-empty list, it is the only source. For each run, the summary reads its `.rows` attribute or its `"rows"` key. A run with neither, or with `rows` that is not a list, is counted as unreadable: its rows are not used, and a warning line under the table names the cell and the count of unreadable runs. When `runs` is present but not a list, all runs of the cell are unreadable. Top-level `rows` is used only when `runs` is absent, `None` or an empty list. Reason: top-level `rows` holds only the first run, so using it as a replacement brings back the bug without a sign.
- **Cell interval, what it estimates:** the expected score of one run of this cell (same model, scenario, task and judge), over the runs that did not fail. Valid when the runs of the cell are independent and come from the same distribution, and when a failure does not depend on the score that the run would have had.
- **Cell interval, method:** Hoeffding interval: mean ± `sqrt(ln(40) / (2n))`, where `n` is the number of valid scores, then limited to 0–1. Only the standard library is used. Reason: for independent values in 0–1, it covers the true mean at least 95% of the time, for any distribution and any `n`; it is deterministic. Drawback: it is wide for few runs.
- **0 or 1 valid scores:** 0 valid scores shows `-` in `Score` and `95% CI`. 1 valid score shows the score and `-` in `95% CI`. Reason: with 1 value, the Hoeffding interval always covers all of 0–1, so it gives no information.
- **`--seed`:** not added. Reason: the issue requires `--seed` only if resampling is used, and this design uses no resampling. The paired comparison follow-up adds it if it uses a bootstrap.
- **Latency:** mean of all rows of the cell, errored rows included. Reason: a failed run also costs time, and the denominator is then the same `Runs` that the table shows.
- **`TOTAL` counts:** `Runs`, `Errors`, tokens and tool calls are sums. `Pass` is the sum of `n` over the sum of `N`. Latency is the mean over all rows. Reason: these are counts and costs, so a sum or a per-run mean is the plain reading.
- **`TOTAL` score:** the mean of the cell means, over the cells with at least 1 valid score. Reason: each cell has the same weight, so a cell with fewer errors does not count more.
- **`TOTAL` interval, what it estimates:** the mean, over the cells in this table, of the expected score of each cell. The cells are a fixed set; the interval does not say anything about other models, scenarios or tasks. Valid when all runs are independent, with the same failure condition as the cell interval.
- **`TOTAL` interval, method:** Hoeffding interval for a weighted mean: the score of a run of cell `k` has weight `1 / (K × n_k)`, where `K` is the number of cells with a valid score and `n_k` is the number of valid scores of cell `k`. Half-width: `sqrt(ln(40) / 2 × (1 / K²) × sum of 1 / n_k)`, then limited to 0–1. It shows `-` when the cells have fewer than 2 valid scores in total. Reason: it has the same 95% guarantee as the cell interval, and it does not need the cells to be a random sample.
- **Column widths:** each column is as wide as its longest value or its header. `Model`, `Scenario` and `Task` keep their current limits (24, 16 and 18 characters) and are cut above that. Numbers are never cut. Reason: fixed widths for 4 more columns make the table wider than necessary, and the current code can cut a number such as `100/100`.
- **Column order:** `Model`, `Scenario`, `Task`, `Runs`, `Score`, `95% CI`, `Pass`, `Errors`, `Latency`, then the token columns and `Tools`. Reason: the quality columns stay visible when a narrow terminal wraps the line.

## Problem, goals, and non-goals

### Current behavior

- `src/airedale/experiment.py` builds the cell rows from `result.get("rows", [])` only. In `ddtrace` 4.17.2, `_build_result` sets `rows` to `run_results[0].rows` (the first repetition) and `runs` to all repetitions. `ddtrace` plans to remove top-level `rows` in 5.x.
- With `runs = 3`, the reproduction in [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39) prints `Runs 1`, `Input 100`, `Tools 1`, `Latency 2.0s` and no score. The expected values are `Runs 3`, `Input 300` and a mean score of `0.50`.
- `src/airedale/summary.py` shows tokens, tool calls and summed latency only. It shows no score, interval, pass count or error count.

### Goals (observable success)

- For a cell with 3 repetitions, the table counts the rows, tokens, tool calls and latency of all 3.
- Each cell row and the `TOTAL` row show `Score`, `95% CI`, `Pass`, `Errors` and mean `Latency`.
- Each interval has at least 95% coverage under its stated conditions.
- The same output comes from the same data on each run (no random values).

### Non-goals

- Paired scenario comparison (`B - A`, a bootstrap interval of the difference, win/tie/loss counts) and an optional aggregate JSON summary: item 3 of [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39), a separate follow-up.
- Per-run local JSONL export: [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36).
- CI exit codes: [DataDog/airedale#44](https://github.com/DataDog/airedale/issues/44).
- No change to the evaluators, to their pass rules, or to what goes to LLM Observability.

### Hard constraints

- Standard library only; no new dependency.
- Unit tests run fully offline.
- The summary must work with a `ddtrace` that has no top-level `rows`.

## Proposed behavior and design

### Data flow

1. A cell finishes. Its result has `runs`, a list of run objects; each has `.rows`. The summary reads the rows of each run in order. If `runs` is absent, `None` or empty, it reads top-level `rows`. A run that it cannot read is counted for the warning line, and its rows are not used.
2. Each row goes into one of 3 classes, in this order: task error, evaluator error, scored. A scored row adds its value to the score list, and counts as a pass when its `assessment` is `"pass"`.
3. Each row adds its tokens, tool calls and latency to the cell, as today.
4. The table computes the cell statistics and the `TOTAL` row, and prints them, then the legend line, then any warning lines.

### Typical case

Input: 1 cell, `runs = 3`, rubric evaluator (pass threshold 0.8). Each run uses 100 input tokens, 1 tool call and 2 seconds. Scores are `1.0`, `0.0`, `0.5`, so 1 run passes.

Result (token columns after `Latency` not shown):

```text
Model                  Scenario  Task  Runs  Score  95% CI     Pass  Errors  Latency  Input ...
anthropic/claude-x     baseline  t1    3     0.50   0.00-1.00  1/3   0       2.0s     300   ...
TOTAL                                  3     0.50   0.00-1.00  1/3   0       2.0s     300   ...
```

The interval: mean 0.50, `n = 3`, half-width `sqrt(ln(40) / 6)` = 0.78, limited to 0.00–1.00. `TOTAL` has 1 cell, so its interval is the same.

A legend line under the table explains the columns: `Score` is the mean score of runs without errors; `95% CI` is a Hoeffding interval for the expected score, which assumes independent runs; `TOTAL` gives each cell the same weight; `Pass` is passed runs over all runs; `Latency` is the mean per run.

### Failure case

Input: 1 cell, `runs = 3`. Run 1 has a task error; the judge gave it `0.0` on the empty output. Run 2 has an evaluator error. Run 3 scores `0.9` with `assessment = "pass"`.

Result: `Runs 3`, `Score 0.90`, `95% CI -` (1 valid score), `Pass 1/3`, `Errors 2`. The `0.0` of run 1 is not in `Score`.

### Unsupported run shape

Input: 1 cell. `runs` has 3 entries; entry 2 has no `.rows` and no `"rows"` key. Top-level `rows` holds the rows of entry 1.

Result: the cell counts the rows of entries 1 and 3 only (`Runs 2`). A warning line under the table says that 1 of 3 runs of this cell has an unsupported shape and is not counted. Top-level `rows` is not read.

### Guarantees

- `Runs` = all rows read; scored rows = `Runs` − `Errors`; `Pass` `N` = `Runs`.
- Top-level `rows` is never read when `runs` is a non-empty list; each run that is not counted produces a warning.
- Each interval is inside 0–1, and is `-` when fewer than 2 values exist.
- Under the stated conditions, each interval covers its target with at least 95% probability.
- The output is the same for the same rows.
- An interrupted matrix, or a `--fail-fast` stop, prints no summary, as today.

## Alternatives and trade-offs

Criteria: 95% coverage with 2 to 10 runs and scores near 0 or 1, deterministic, width, and the effort to read.

### Interval method

- **Hoeffding interval (selected):** at least 95% coverage for any distribution in 0–1 and any `n`, deterministic, one formula. Drawback: wide (0.78 half-width with 3 runs), and wider than needed when the scores vary little.
- **Student t interval, clipped (revision 1, rejected):** narrower, but it assumes a mean that is about normal. For 3 scores that are each 0 or 1 with equal chance, it misses the true mean whenever all 3 scores are the same, so its coverage is 75%. Scores near 0 or 1 are common for both evaluators.
- **Percentile bootstrap over repetitions (rejected):** the GitHub issue suggests it. With 3 runs, the bootstrap has only 10 distinct means, so its coverage is also low. It also needs `--seed` to give the same output twice.
- **Empirical Bernstein interval (rejected):** it is narrower when the scores vary little, with the same type of guarantee, but its fixed term `7 × ln(40) / (3 × (n − 1))` makes it wider than Hoeffding for fewer than about 45 runs, even when all scores are equal, and its formula is harder to check by hand. Evidence that would change the choice: typical runs counts above 45 with a small spread of scores.
- **Wilson interval on the pass rate (rejected):** correct for a pass/fail rate, but the issue asks for an interval on the score. Two intervals make the table too wide.
- **No interval (rejected):** the issue asks for one, and without it the user cannot see if a difference is larger than the run-to-run variation.

### `TOTAL` interval

- **Hoeffding over all runs, cells as a fixed set (selected):** valid without a random sample of cells, and uses the same weights as `TOTAL` `Score`.
- **t interval over the cell means (revision 1, rejected):** it treats the cells as a random sample from one population. The models, scenarios and tasks of a matrix are selected, not sampled, so that condition is false.
- **Hoeffding over all rows pooled (rejected):** it gives more weight to cells with more valid rows, so the interval does not match the `TOTAL` `Score`.
- **`-` in `TOTAL` (rejected):** the issue asks for the metrics in `TOTAL`, and a valid method exists.

### Scores of failed tasks

- **Leave task errors out of `Score` (selected):** `Score` tells answer quality; `Pass` and `Errors` tell reliability. Drawback: a scenario that fails often can show a high `Score`.
- **Count task errors as score 0 (rejected):** one number shows quality and reliability together, but a task error from the network or the gateway then lowers the quality score, and the 0 is a judge score of an empty answer. Evidence that would change the choice: users read only `Score` to compare scenarios.
- **Use the judge score of failed tasks as given (current data, rejected):** the rubric judge gives a score to `output=None`; that value mixes the two problems and depends on the judge.

### Unsupported run shape

- **Skip the run and print a warning (selected):** the other runs stay correct, and the user sees that the cell is not complete.
- **Use top-level `rows` instead (rejected):** it holds only the first run, so it shows the first-run bug again, without a sign.
- **Stop with an error (rejected):** the run already finished and sent its data to LLM Observability; an error hides the rows that the summary could read.

### `Pass` denominator

- **`N` = all runs (selected):** an errored run did not pass.
- **`N` = scored runs only (rejected):** the pass rate is too high when errors occur, and `N` then differs from `Runs`.

### Column widths

- **Width from content, with limits for name columns (selected):** a short matrix gives a narrow table, and no number is cut. Drawback: the table width changes from run to run.
- **Fixed widths for all columns (current, rejected):** about 180 characters with 4 more columns, and a number can be cut.
- **Two tables, one for quality and one for usage (rejected):** narrower, but the user must match rows between two tables.

### Errors column

- **One `Errors` count (selected):** narrow, and the rule scored rows = `Runs` − `Errors` is easy to check.
- **Separate task and evaluator error columns (rejected):** about 16 more characters. Evidence that would change the choice: users need to know from the CLI which side failed.

## Risks, proof, and escalations

### Risks and mitigations

- **Run object shape changes in `ddtrace`:** a later version can change `runs` to mappings, or remove `.rows`. Mitigation: the reader accepts `.rows` and `"rows"`. A run in any other shape is not counted, and a warning line shows it; top-level `rows` is not used as a replacement. A multi-run test runs the real `ddtrace` experiment code, so a shape change in a `ddtrace` update makes that test fail.
- **Runs are not independent:** for example, a shared cache or a rate limit makes runs of one cell alike. Then the interval can be too narrow. Mitigation: the legend line states the independence condition. Each run uses a new workspace and a new runner, which reduces this risk.
- **Failures depend on the task difficulty of a run:** then `Score` and its interval describe only the runs that did not fail. Mitigation: the legend line says that `Score` leaves out errored runs, and `Errors` is in the same row.
- **The interval is too wide to be useful with few runs:** mitigation: this is the correct result for few runs; the brief gives the half-width for 3, 10 and 30 runs, so the user can select `runs`.
- **The interval formula is wrong:** mitigation: unit tests check hand-computed values, including cases that are not limited by 0 or 1.
- **Existing tests stop covering the summary:** four tests mock `experiment.run` with only `{"rows": []}`. Mitigation: they get a `runs` value, and one test keeps the top-level-only shape for the fallback.

### Acceptance criteria

Each line gives the check type and the expected result.

- **Multi-run integration test** (real `ddtrace` `Experiment.run` on the fake LLM Observability service in `tests/conftest.py`, `runs = 3`, scores `1.0`, `0.0`, `0.5`): the printed cell row has `Runs 3`, input tokens 3 times one run, `Score 0.50`, `95% CI 0.00-1.00`, `Pass 1/3`, `Errors 0`.
- **Unit test, fallback:** a result with no `runs` key, with `runs = None`, and with `runs = []` uses top-level `rows`. A result with a non-empty `runs` uses `runs` and ignores top-level `rows`.
- **Unit test, run shapes:** a run with a `.rows` attribute and a run that is a mapping with `"rows"` give the same rows.
- **Unit test, unsupported shape:** `runs` has 3 entries and entry 2 has no rows; top-level `rows` holds the rows of entry 1. Expected: `Runs 2` (rows of entries 1 and 3), and one warning line that names the cell and says 1 of 3 runs is not counted. A `runs` value that is not a list gives `Runs 0`, a warning, and no read of top-level `rows`.
- **Unit test, both evaluators:** rows with `rubric_score` and rows with `decisions_rubric_score` give the same `Score` and `Pass`.
- **Unit test, error classes:** a task error with a judge score of 0 counts as 1 error and is not in `Score`; an evaluator error, a missing entry and a `None` value each count as 1 error; a row with both errors counts once.
- **Unit test, cell interval:** 10 scores of `0.5` give `Score 0.50` and `95% CI 0.07-0.93` (not limited). Scores `0.6`, `0.8`, `0.7`, `0.9` give `Score 0.75` and `95% CI 0.07-1.00` (upper end limited). 1 valid score gives `-` in `95% CI`; 0 valid scores give `-` in `Score` and `95% CI`.
- **Unit test, coverage:** for `n = 3` scores that are each 0 or 1, all 8 combinations give an interval that contains 0.50.
- **Unit test, `Pass`:** with 1 pass, 1 fail and 1 task error, `Pass` is `1/3`.
- **Unit test, `TOTAL`:** cell one has 4 runs with 2 task errors and 2 scores of `0.2`; cell two has 8 runs with 8 scores of `0.6`. Expected `TOTAL`: `Runs 12`, `Errors 2`, `Score 0.40`, `95% CI 0.00-0.94` (half-width 0.54). Pooling all rows would give `Score 0.52` and `95% CI 0.09-0.95`, so the test rejects pooling. Latency is the mean over all 12 rows.
- **Unit test, format:** a value such as `100/100` is not cut; a model name longer than 24 characters is cut to 24; `Latency` shows the mean, not the sum; the legend line names the Hoeffding interval.
- **Unit test, determinism:** two calls with the same rows print the same text.
- **Command check:** the full offline test suite, `ruff check`, `ruff format --check` and `pyright` pass.
- **Diff check:** no new dependency in `pyproject.toml` or `uv.lock`, and no new CLI flag.
- **Manual check:** the offline reproduction script of [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39) prints `Runs 3`, `Input 300` and `Score 0.50`.

### Review requirements

- The Reviewer does a standard review of the pull request.
- The Reviewer computes the cell interval of one test case and the `TOTAL` interval of the `TOTAL` test by hand, and compares them with the test values.
- The Reviewer checks that no code path reads top-level `rows` when `runs` is a non-empty list.
- The Reviewer checks that each acceptance criterion above has a test or a recorded check in the pull request.
- The Adversarial Reviewer does not run, because the risk is standard.
- Romain approves the design and the plan, and merges.

### Rollout and recovery

No live change. The new table appears in the next release. To recover, revert the commit; no data or configuration depends on the table.

### Risk-focused question

Is a `Score` that leaves out failed runs acceptable for your comparisons, given that `Pass` and `Errors` show the failures in the same row? If you compare scenarios mainly on `Score`, counting task errors as 0 is the safer choice.

Escalations: none.
