# Multi-run experiment summary with score, interval, pass, and error reporting

This document covers items 1 and 2 of [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39). Facts were checked on `DataDog/airedale` `main` at `70deee5` and in `ddtrace` 4.17.2 (`ddtrace/llmobs/_experiment.py`).

## Problem

### The summary counts only the first repetition

`src/airedale/experiment.py` builds the rows of each cell from `result.get("rows", [])` only. In `ddtrace` 4.17.2, `Experiment._build_result` sets `rows` to `run_results[0].rows` (the first repetition only), and `runs` to the list of all repetitions. `ddtrace` plans to remove top-level `rows` in 5.x.

With `runs = 3`, the reproduction in [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39) prints `Runs 1`, `Input 100`, `Tools 1` and `Latency 2.0s`. The correct values are `Runs 3`, `Input 300`, `Tools 3`, and a mean score of `0.50`.

### The summary shows no evaluation result

`src/airedale/summary.py` shows token counts, tool calls and the **sum** of the latencies. It shows no score, no interval, no pass count and no error count. The scores are in each row (`row["evaluations"]`), but the summary does not read them.

## Why it matters

- Every experiment with `runs > 1` prints wrong run counts, token counts, tool calls and latency. Users who read the CLI summary get wrong numbers without a sign that they are wrong.
- When `ddtrace` removes top-level `rows`, the summary will show no rows at all.
- Users run an experiment to compare scenarios. Without a score and an interval, they cannot see from the CLI whether a difference between two scenarios is larger than the variation between runs. Today they must export the rows and compute the statistics with other tools.

## Solution

### Overview

The summary reads the rows of all repetitions. Each cell row of the table gets 4 new columns, and `Latency` becomes the mean per run:

| Column | Meaning |
| --- | --- |
| `Runs` | Number of rows read for the cell (dataset rows × repetitions). |
| `Score` | Mean evaluator score of the runs without errors. |
| `95% CI` | Hoeffding interval for the expected score of one run of the cell. |
| `Pass` | `n/N`: runs that passed, over all runs. |
| `Errors` | Runs with a task error or an evaluator error. |
| `Latency` | Mean latency per run. |

The `TOTAL` row shows the same columns for the whole table.

### Typical case

One cell, `runs = 3`, rubric evaluator (pass threshold 0.8). Each run uses 100 input tokens, 1 tool call and 2 seconds. The scores are `1.0`, `0.0` and `0.5`, so 1 run passes.

```text
Model                Scenario  Task  Runs  Score  95% CI     Pass  Errors  Latency  Input ...
anthropic/claude-x   baseline  t1    3     0.50   0.00-1.00  1/3   0       2.0s     300   ...
TOTAL                                3     0.50   0.00-1.00  1/3   0       2.0s     300   ...
```

The interval: mean 0.50, `n = 3`, half-width `sqrt(ln(40) / 6)` = 0.78, limited to 0.00–1.00.

### Reading all repetitions

- When `result["runs"]` is a non-empty list, it is the only source of rows. For each run, the summary reads its `.rows` attribute (the `ExperimentRun` object of `ddtrace`) or its `"rows"` key (a mapping).
- Top-level `result["rows"]` is used only when `runs` is absent, `None` or an empty list. Reason: top-level `rows` holds only the first repetition, so to use it as a replacement for a run that cannot be read brings back the bug without a sign.
- A run that has no rows in a supported shape (no `.rows`, no `"rows"`, or `rows` that is not a list) is not counted. A warning line under the table names the cell and the number of runs that were not counted. When `runs` is present but is not a list, all runs of the cell are counted as unreadable.

### Evaluators

Each row has one evaluator entry, selected by `judge_type`: `rubric_score` (`src/airedale/scoring/rubric.py`) or `decisions_rubric_score` (`src/airedale/scoring/decisions.py`). The summary reads the entry with one of these 2 names. Both evaluators set `value` (a score from 0 to 1) and `assessment` (`"pass"` or `"fail"`), so the summary handles them in the same way. Reason for a lookup by known name: an extra evaluator must not silently become the score.

### Row classes and errors

Each row goes into exactly one class, in this order:

1. **Task error:** `row["error"]["message"]` is not empty. This is the same test that `ddtrace` uses in its own summary.
2. **Evaluator error:** no task error, and the evaluator entry is missing, has an `error`, or has a `value` that is not a number.
3. **Scored:** all other rows.

Rules:

- `Errors` counts the rows of classes 1 and 2. A row with a task error **and** an evaluator error counts once. Thus scored rows = `Runs` − `Errors`.
- Only scored rows are in `Score` and in the interval. Reason: `ddtrace` runs the evaluator on a failed task with `output=None`, so the judge gives a score to an empty answer, and that score tells nothing about answer quality.
- A scored row is a pass when its `assessment` is `"pass"`. Errored rows are never a pass.
- `Pass` is `n/N`, where `N` = `Runs` (errored rows included). Reason: an errored run did not pass, and `n/N` shows the sample size, which a percentage hides.
- `Errors` is one number, not two. Reason: the table is already wide, and the type of each error is in LLM Observability.

Example: `runs = 3`. Run 1 has a task error (the judge gave `0.0` to the empty output). Run 2 has an evaluator error. Run 3 scores `0.9` and passes. Result: `Runs 3`, `Score 0.90`, `95% CI -`, `Pass 1/3`, `Errors 2`.

### Interval for a cell

- **What it estimates:** the expected score of one run of this cell (same model, scenario, task and judge), over the runs that did not fail.
- **Method:** Hoeffding interval, mean ± `sqrt(ln(40) / (2n))`, where `n` is the number of scored rows, then limited to 0–1. For independent values in 0–1, it covers the true mean at least 95% of the time, for any score distribution and any `n`. It uses no random numbers, so the output is the same each time, and no `--seed` flag is needed.
- **Width:** the half-width is 0.78 with 3 runs, 0.43 with 10 runs and 0.25 with 30 runs. A narrower interval needs an assumption about the score distribution, and that assumption is false for scores near 0 or 1, which are common for both evaluators.
- **Few scores:** with 0 scored rows, `Score` and `95% CI` show `-`. With 1 scored row, `Score` shows the value and `95% CI` shows `-`, because the Hoeffding interval for 1 value always covers all of 0–1.

### `TOTAL` row

- `Runs`, `Errors`, token counts and tool calls are sums. `Pass` is the sum of `n` over the sum of `N`. `Latency` is the mean over all rows.
- `Score` is the mean of the cell scores, over the cells with at least 1 scored row. Each such cell has the same weight, so a cell with fewer errors does not count more.
- **What the interval estimates:** the mean, over the cells with at least 1 scored row, of the expected score of each cell. The cells are a fixed set: the interval says nothing about other models, scenarios or tasks.
- **Method:** Hoeffding interval for a weighted mean. A scored row of cell `k` has the weight `1 / (K × n_k)`, where `K` is the number of cells with at least 1 scored row, and `n_k` is the number of scored rows of cell `k`. The half-width is `sqrt(ln(40) / 2 × (1 / K²) × sum of 1 / n_k)`, then the interval is limited to 0–1. It shows `-` when these cells have fewer than 2 scored rows in total.
- When a cell has no scored row, it is not in the `TOTAL` `Score` or interval. The legend line then says how many cells `TOTAL` `Score` covers (for example, `TOTAL Score covers 1 of 2 cells`).

### Latency

`Latency` is the mean latency of all rows of the cell, errored rows included. Reason: a failed run also costs time, and the denominator is then the same `Runs` that the table shows.

### Table layout

- Column order: `Model`, `Scenario`, `Task`, `Runs`, `Score`, `95% CI`, `Pass`, `Errors`, `Latency`, then the token columns (`Input`, `Output`, `Total`, `CacheR`, `CacheW`) and `Tools`. Reason: the quality columns stay visible when a narrow terminal wraps the line.
- Each column is as wide as its longest value or its header. `Model`, `Scenario` and `Task` keep their current limits (24, 16 and 18 characters), and longer values are cut. Numbers are never cut. Reason: fixed widths for 4 more columns give a table of about 180 characters, and the current code can cut a value such as `100/100`.
- A legend line under the table explains the columns: `Score` is the mean of runs without errors; `95% CI` is a Hoeffding interval that assumes independent runs; `TOTAL` gives the same weight to each cell with a score; `Pass` is passed runs over all runs; `Latency` is the mean per run.
- Warning lines for runs that were not counted come after the legend line.

## Data flow

```mermaid
flowchart TD
    A["ddtrace Experiment.run result for one cell"] -->|"runs is a non-empty list"| B["Read .rows or 'rows' of each run"]
    A -->|"runs is absent, None or empty"| C["Read top-level rows"]
    B -->|"run with unsupported shape"| W["Count unreadable run for the warning line"]
    B -->|"rows of readable runs"| D["Rows of the cell"]
    C --> D
    D --> E{"Classify each row"}
    E -->|"task error"| F["Errors + 1"]
    E -->|"evaluator error or no valid value"| F
    E -->|"scored"| G["Score list, pass if assessment is pass"]
    D -->|"every row"| H["Tokens, tool calls, latency"]
    F --> I["Cell statistics: Runs, Score, 95% CI, Pass, Errors, mean Latency"]
    G --> I
    H --> I
    I -->|"all cells"| J["TOTAL: sums, pass ratio, mean latency, mean of cell scores, weighted Hoeffding interval"]
    I --> K["CLI table: cell rows"]
    J --> K
    W --> L["Legend line and warning lines under the table"]
    K --> L
```

1. Each cell is one `ddtrace` experiment. When it finishes, the summary takes its rows from `runs`, or from top-level `rows` only when `runs` is absent or empty. A run that cannot be read is not counted, and is reported in a warning line.
2. Each row goes into one class: task error, evaluator error, or scored. Every row adds its tokens, tool calls and latency to the cell, whatever its class.
3. The cell statistics come from the scored rows (`Score`, `95% CI`, `Pass` `n`) and from all rows (`Runs`, `Pass` `N`, `Errors`, `Latency`, tokens).
4. The `TOTAL` row comes from the cell statistics. The table prints the cell rows, the `TOTAL` row, the legend line and the warning lines.

An interrupted matrix, or a stop caused by `--fail-fast`, prints no summary, as today.

## Assumptions and constraints

### Assumptions

- **Independent runs.** The 95% coverage of both intervals needs independent runs. Each run uses a new workspace and a new runner, which supports this. A shared cache or a rate limit can make runs of one cell alike; then the interval can be too narrow. The legend line states this condition.
- **Failures do not depend on the score.** `Score` and its interval describe only the runs that did not fail. If a run fails more often when its answer would be bad, `Score` is too high. `Pass` and `Errors` are in the same row, so the failures stay visible.
- **Fixed set of cells for `TOTAL`.** The models, scenarios and tasks of a matrix are selected, not sampled. The `TOTAL` interval applies only to the cells with at least 1 scored row in this table.
- **One record per cell.** Each cell uses a single-record dataset view (`dataset_for_task` in `src/airedale/dataset.py`), so `Runs` equals the number of repetitions.
- **Row shape.** In `ddtrace` 4.17.2, each run is an `ExperimentRun` with `.rows`; each row has `error` (a mapping, always present) and `evaluations` (a mapping keyed by evaluator name, with `value`, `error` and `assessment`).

### Constraints

- Standard library only; no new dependency.
- Unit tests run fully offline.
- The summary must work with a `ddtrace` that has no top-level `rows`.
- No change to the evaluators, to their pass rules, or to what goes to LLM Observability.

### Out of scope

- Paired scenario comparison (`B - A`, a bootstrap interval of the difference, win/tie/loss counts) and an optional aggregate JSON summary: item 3 of [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39), a separate follow-up. That work adds `--seed` if it uses a bootstrap.
- Per-run local JSONL export: [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36).
- CI exit codes: [DataDog/airedale#44](https://github.com/DataDog/airedale/issues/44).

## Alternatives considered

- **Student t interval:** narrower, but it assumes a mean that is about normal. For 3 scores that are each 0 or 1 with equal chance, it misses the true mean whenever all 3 scores are equal, so its coverage is 75%, not 95%.
- **Percentile bootstrap over repetitions:** suggested in the GitHub issue. With 3 runs it has only 10 distinct means, so its coverage is also low, and it needs `--seed` to give the same output twice.
- **Empirical Bernstein interval:** the same type of guarantee, but its fixed term `7 × ln(40) / (3 × (n − 1))` makes it wider than Hoeffding for fewer than about 45 runs, even when all scores are equal.
- **t interval over the cell means for `TOTAL`:** it treats the cells as a random sample of one population, which they are not.
- **Pool all scored rows for `TOTAL`:** it gives more weight to cells with more scored rows, so the interval does not match the `TOTAL` `Score`.
- **Count task errors as a score of 0:** one number shows quality and reliability together, but a network or gateway error then lowers the quality score, and the 0 is a judge score of an empty answer.
- **Use top-level `rows` when a run cannot be read:** it holds only the first run, so it brings back the first-run bug without a sign.
- **Fixed widths for all columns, or two separate tables:** fixed widths give a table of about 180 characters and can cut numbers; two tables make the user match rows between tables.

## Success criteria and verification

### Success criteria

- For a cell with 3 repetitions, the table counts the rows, tokens, tool calls and latency of all 3.
- Each cell row and the `TOTAL` row show `Score`, `95% CI`, `Pass`, `Errors` and mean `Latency`.
- Each interval covers its target with at least 95% probability under the assumptions above.
- The same rows always give the same output.
- No code path reads top-level `rows` when `runs` is a non-empty list.

### Acceptance criteria

Each line gives the check type and the expected result.

- **Multi-run integration test** (real `ddtrace` `Experiment.run` on the fake LLM Observability service in `tests/conftest.py`, `runs = 3`, scores `1.0`, `0.0`, `0.5`): the printed cell row has `Runs 3`, input tokens 3 times one run, `Score 0.50`, `95% CI 0.00-1.00`, `Pass 1/3`, `Errors 0`.
- **Adapted reproduction (unit test):** the 3 runs of the reproduction in [DataDog/airedale#39](https://github.com/DataDog/airedale/issues/39) go through the same reader that `_run_cell` uses, not through `result["rows"]`. Expected: `Runs 3`, `Input 300`, `Tools 3`, `Score 0.50`, `Pass 0/3` (the reproduction rows have no `assessment`). The original script builds the summary from `result["rows"]` directly, so it does not test the reader and is not an acceptance check.
- **Unit test, fallback:** a result with no `runs` key, with `runs = None`, and with `runs = []` uses top-level `rows`. A result with a non-empty `runs` uses `runs` and ignores top-level `rows`.
- **Unit test, run shapes:** a run with a `.rows` attribute and a run that is a mapping with `"rows"` give the same rows.
- **Unit test, unsupported shape:** `runs` has 3 entries and entry 2 has no rows; top-level `rows` holds the rows of entry 1. Expected: `Runs 2` (the rows of entries 1 and 3), and one warning line that names the cell and says that 1 of 3 runs was not counted. A `runs` value that is not a list gives `Runs 0`, a warning line, and no read of top-level `rows`.
- **Unit test, both evaluators:** rows with `rubric_score` and rows with `decisions_rubric_score` give the same `Score` and `Pass`.
- **Unit test, error classes:** a task error with a judge score of 0 counts as 1 error and is not in `Score`; an evaluator error, a missing entry and a `None` value each count as 1 error; a row with both errors counts once.
- **Unit test, cell interval:** 10 scores of `0.5` give `Score 0.50` and `95% CI 0.07-0.93` (not limited). Scores `0.6`, `0.8`, `0.7`, `0.9` give `Score 0.75` and `95% CI 0.07-1.00` (upper end limited). 1 scored row gives `-` in `95% CI`; 0 scored rows give `-` in `Score` and `95% CI`.
- **Unit test, coverage:** for `n = 3` scores that are each 0 or 1, all 8 combinations give an interval that contains 0.50.
- **Unit test, `Pass`:** with 1 pass, 1 fail and 1 task error, `Pass` is `1/3`.
- **Unit test, `TOTAL` weighting:** cell one has 4 runs with 2 task errors and 2 scores of `0.2`; cell two has 8 runs with 8 scores of `0.6`. Expected `TOTAL`: `Runs 12`, `Errors 2`, `Score 0.40`, `95% CI 0.00-0.94` (half-width 0.54). Pooling all rows would give `Score 0.52` and `95% CI 0.09-0.95`, so the test rejects pooling. `Latency` is the mean over all 12 rows.
- **Unit test, `TOTAL` with a cell that has no score:** cell one has 100 scores of `1.0`; cell two has only errors. Expected `TOTAL`: `Score 1.00`, `95% CI 0.86-1.00` (from cell one only, half-width 0.14), and the legend line says `TOTAL Score covers 1 of 2 cells`.
- **Unit test, format:** a value such as `100/100` is not cut; a model name longer than 24 characters is cut to 24; `Latency` shows the mean, not the sum; the legend line names the Hoeffding interval.
- **Unit test, same output:** two calls with the same rows print the same text.
- **Command check:** the full offline test suite, `ruff check`, `ruff format --check` and `pyright` pass.
- **Diff check:** no new dependency in `pyproject.toml` or `uv.lock`, and no new CLI flag.

### Review requirements

- The Reviewer does a standard review of the pull request.
- The Reviewer computes by hand the interval of one cell test and the interval of the `TOTAL` weighting test, and compares them with the test values.
- The Reviewer checks that no code path reads top-level `rows` when `runs` is a non-empty list.
- The Reviewer checks that each acceptance criterion above has a test or a recorded check in the pull request.
- Romain approves the design and the plan, and merges.

### Rollout and recovery

There is no live change. The new table appears in the next release. To recover, revert the commit: no data or configuration depends on the table.
