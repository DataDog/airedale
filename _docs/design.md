# Design — revision 1

**Document tier: Small.** One PR. Expected work: about 4 hours (about 2 hours for code and tests, about 2 hours for docs).

## Brief

- **Outcome.** Users can see which scenario limits each engine applies. CI users get a recipe and an opt-in flag, `--min-score`, that makes the CLI exit with `3` when a cell's mean score is below the threshold.
- **First action.** Add `--min-score` to `src/airedale/cli.py` and the score collection to `src/airedale/experiment.py`. Then write the tests in `tests/test_cli.py`.
- **Main risk.** A false pass in CI. The gate prevents it: it reads every repetition (`result["runs"]`), and it fails a cell that has a missing score, a task error, or no data.

Verified against `main` at `70deee5`. Pinned versions in `uv.lock`: `ddtrace` 4.17.2, `openai-codex` 0.171.0, `claude-agent-sdk` 0.2.187.

## Decisions

Each decision has 1 selected choice and its reason.

### 1. Owner of the Codex `effort` pass-through and the Codex `max_turns` warning

**Decision:** this PR does not change the Codex engine. The Codex engine work ([DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31)) owns the `effort` pass-through, the `max_turns` warning or cap, and the tool mapping. This PR only documents what Codex does today.

Reasons:
- DataDog/airedale#31 must already design the turn cap (`thread.turn()` and `interrupt()`) and the effort check at config load. If this PR adds only the `effort` line, the Codex behavior is split across 2 PRs, and the docs change 2 times.
- The `effort` line needs a Codex runner test with a fake client and a check of the `openai-codex` 0.171.0 parameter. That work belongs to the engine owner, not to a docs and CLI change.
- The docs here state the current gap. When DataDog/airedale#31 lands, it updates the Codex column of the new engine table (see decision 3). `AGENTS.md` gets a rule that says so.

Rejected: add the 1-line `effort` pass-through here. Reason: small gain, and it splits one engine change across 2 PRs.

### 2. Score-based exit code

| Item | Decision | Reason |
|---|---|---|
| Flag name | `--min-score X` | Short and clear. It is the name that DataDog/airedale#44 proposes. |
| Default | Not set. When it is not set, the gate does not run, and exit codes do not change. | Opt-in. Existing users see no change. |
| Valid range | A finite float in `[0, 1]`, both ends included. Any other value (`-0.1`, `1.5`, `nan`, `inf`, `abc`) is an argparse error, exit `2`. | Both evaluators (`rubric_score`, `decisions_rubric_score`) give a score in `[0, 1]`. Argparse already exits `2` on a bad flag, and `2` already means "configuration error". |
| Score source | The `value` of the configured evaluator (`rubric_score` or `decisions_rubric_score`) in each row of **each run** in `result["runs"]`. | `result["rows"]` holds only the first repetition (ddtrace `_build_result`). A gate on it can pass when later repetitions fail. |
| Aggregation | For each cell (model × scenario × task): the arithmetic mean of the scores of all its repetitions. The gate passes when **each** cell mean is `>= X`. | A mean over the whole matrix hides one bad cell. A check of each single repetition is too sensitive to model noise; repetitions exist to average that noise. `>=` matches the rubric `pass_threshold` rule (`score >= threshold`). |
| Float tolerance | Compare `mean >= X - 1e-9`. | A mean such as `(0.8 + 0.8 + 0.8) / 3` can be a little below `0.8` in float math. |
| Missing score | A repetition has a missing score when the row has no evaluation for the evaluator, the evaluation has an error, or the `value` is not a finite number (`bool` is not a number here). With the flag, a cell with 1 or more missing scores **fails**. | The gate must not pass on data that it does not have. |
| `runs` missing in the result | All scores of that cell are missing, so the cell fails. There is no fallback to `result["rows"]`. | A fallback reads only the first repetition, which is the bug that the gate must not have. |
| Task error, with the flag | A repetition with a task error (`row["error"]["message"]` is set) counts as a missing score, also when the evaluator gave a value. So the cell fails. | The score of a failed task does not measure an answer of the agent. |
| Task error, without the flag | No change: exit `0`. | Opt-in scope. `--fail-fast` already exists for "fail on the first error". Changing the default is a separate decision (see Follow-up). |
| Empty matrix (filters select no cell), with the flag | Exit `3`. | In CI, a typo in `--task` or `--model` must not pass in silence. |
| `--dry-run` with the flag | Exit `0`. The gate does not run. | A dry run does not run cells, so it has no scores. |
| `--fail-fast` with the flag | The first task or evaluator error stops the run and exits `1`, as today. The gate does not run. | No change to the `--fail-fast` contract. |
| Interrupted run (first Ctrl+C), with or without the flag | Exit `130`. | Today the CLI exits `0` after the first Ctrl+C. A cancelled CI job then looks like a success. `130` is the code that the CLI already uses for a force-quit (second Ctrl+C). On an interrupt, the summary list is always empty today (the cancelled `gather` never assigns it), so the change loses no data. |
| Gate failure exit code | `3`. | `1` already means "runtime error". A different code lets a CI step tell "the scores are low" from "airedale crashed" (for example, retry on `1`, do not retry on `3`). |
| Gate report | Lines on `stderr`, prefixed `score gate:`. One line for each failed cell, then 1 result line. | `stderr` is where the CLI writes diagnostics. `stdout` keeps only the experiment URLs. |

Exit codes after this change:

| Code | Meaning |
|---|---|
| `0` | Success. With `--min-score`: each cell mean is `>= X`, and no score is missing. |
| `1` | Runtime error (also the first error with `--fail-fast`). |
| `2` | Configuration error or a bad flag value. |
| `3` | `--min-score` gate failed: a cell mean is below `X`, a score is missing, or no cell ran. |
| `130` | Interrupted (Ctrl+C). |

Example gate report:

```text
score gate: FAIL anthropic/claude-sonnet-4-6 / default / task1: mean 0.60 < 0.80 (3 scored)
score gate: FAIL openai/gpt-4.1 / default / task1: 1 of 3 repetitions have no score
score gate: 2 of 4 cells failed (min score 0.80)
```

On success: `score gate: all 4 cells passed (min score 0.80)`. With no cell: `score gate: no cell ran; --min-score needs scores`.

Rejected alternatives:
- Read `result["rows"]` only. Reason: false pass when `runs > 1`.
- Use exit `1` for a gate failure. Reason: CI cannot tell a crash from a low score.
- Make collected task errors fail by default. Reason: it changes the default for all users; it is out of the opt-in scope.

### 3. Documentation and CI recipe

**Decision:** one new table in `README.md`, "Engine support for scenario limits", is the single source for each engine. The other places link to it. A new `README.md` section, "Run in CI", has the recipe. `AGENTS.md` gets the same facts in its contract style.

Reasons:
- One table is easier to keep correct than notes in 3 places. When the Codex engine work lands, it changes 1 table.
- The CI recipe is user-facing, so it goes in `README.md`. `AGENTS.md` only records the CLI contract.

The exact text changes are in "Documentation changes" below.

## Approach

### Interface

`src/airedale/experiment.py`:

```python
class EvaluationInterrupted(Exception):
    """The matrix run was interrupted (first Ctrl+C); cleanup is complete."""

@dataclass
class ExperimentRunSummary:
    ...  # existing fields; `rows` stays the first repetition (display is not changed here)
    scores: list[float | None] = field(default_factory=list)  # 1 entry per repetition, all runs
```

`src/airedale/score_gate.py` (new module):

```python
@dataclass(frozen=True)
class CellScore:
    model: str
    scenario: str
    task: str
    mean: float | None  # None when no repetition has a score
    scored: int
    missing: int
    passed: bool

def check_scores(summaries: Sequence[ExperimentRunSummary], min_score: float) -> list[CellScore]: ...
def format_report(results: Sequence[CellScore], min_score: float) -> list[str]: ...
```

A cell passes when `missing == 0`, `scored > 0`, and `mean >= min_score - 1e-9`.

`src/airedale/cli.py` flow, after `run_experiments` returns:

```python
except EvaluationInterrupted:
    return 130
...
if args.min_score is not None and not args.dry_run:
    results = check_scores(summaries, args.min_score)
    for line in format_report(results, args.min_score):
        print(line, file=sys.stderr)
    if not results or not all(r.passed for r in results):
        return 3
return 0
```

### Change list

1. `src/airedale/cli.py:94-99`: add `--min-score` with a type function that accepts a finite float in `[0, 1]` and raises `argparse.ArgumentTypeError` for other values.
2. `src/airedale/cli.py:130-163`: catch `EvaluationInterrupted` and return `130`. Run the gate as shown above.
3. `src/airedale/experiment.py:184-186`: after cleanup, keep the "Evaluation interrupted; partial results discarded." message, then raise `EvaluationInterrupted` instead of `return summaries`.
4. `src/airedale/experiment.py:250-306`: keep the evaluator in a local variable. Add `_collect_scores(result, evaluator_name)`, which reads each `run.rows` in `result["runs"]` (ddtrace `ExperimentRun` objects), and set `scores=` on `ExperimentRunSummary`. Do not change `rows=`.
5. `src/airedale/score_gate.py`: new module with `CellScore`, `check_scores`, and `format_report`.
6. Docs: `README.md` and `AGENTS.md`, as described in the next section.

## Documentation changes

<details>
<summary>README.md: exact changes</summary>

1. **`[defaults]` table (`README.md:256-260`).**
   - `max_turns` row: "Default outer agent loop cap (default `64`). Not applied by every engine: see [Engine support for scenario limits](#engine-support-for-scenario-limits)."
   - `effort` row: replace `"low"` / `"medium"` / `"high"` with "Reasoning effort hint (default `"medium"`). The valid values depend on the engine: see [Engine support for scenario limits](#engine-support-for-scenario-limits)."
   - `allowed_builtin_tools` row: add the same link.
2. **Scenario fields table (`README.md:271-273`).** Add the same link to the 3 rows.
3. **New subsection after the scenario fields table: `#### Engine support for scenario limits`.**

   | Field | Claude (`anthropic/` models, native) | Codex (`openai/` models, native) | Pi (`harness = "pi"`) |
   |---|---|---|---|
   | `allowed_builtin_tools` | Applied. The tools are pre-approved under the `dontAsk` permission mode; other built-in tools cannot run. Omitted = the full Claude built-in set. | **Not applied.** Codex keeps its own built-in tools. The value is informational. | Applied. The list becomes `--tools` (Claude names are mapped to pi names). |
   | `max_turns` | Applied (SDK `max_turns`). | **Not applied.** Codex has no turn cap. The value only shows as `max_iterations` in the LLM Observability agent manifest. | Applied. The runner stops pi when the turns go above the cap. |
   | `effort` | Applied. Values: `low`, `medium`, `high`, `xhigh`, `max`. Another value makes the run fail. | **Not applied.** Codex uses its default reasoning effort. | Applied as `--thinking`. Values: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`. Another value logs a warning, and pi uses its default. |

   Then 1 paragraph: "Because of the Codex gaps, an `openai/` cell and an `anthropic/` cell of the same scenario do not run with the same limits. Compare their scores with care."
4. **CLI reference (`README.md:540-560`).**
   - Add the line `--min-score X  exit 3 when a cell's mean score (all repetitions) is below X (0 to 1)`.
   - Replace `Exit codes: 0 success, 1 runtime error, 2 configuration error.` with the exit code table from decision 2, and 1 paragraph on the gate rules (mean per cell over all repetitions, missing score or task error fails the cell, no cell fails, `--fail-fast` exits `1` first).
5. **New section `## Run in CI`, after "CLI reference" and before "Contributing".** Subsections, in this order:
   1. **Runner.** The runner must reach the private AI gateway (for example a self-hosted runner in the right network). The `claude-agent-sdk` wheel bundles the Claude Code CLI, and `openai-codex-cli-bin` bundles the Codex CLI, so `uv sync` installs both. Pi is not bundled: install it, or set `AIREDALE_PI_COMMAND`, only for `harness = "pi"`.
   2. **Secrets.** Store `DD_API_KEY`, `DD_APP_KEY`, and the gateway key as CI secrets. In `gateway.toml`, use `api_key_env = "<VAR>"`, or a `credentials_helper` that never prompts (no browser, no TTY).
   3. **Credential cache.** Airedale caches the helper token for 30 minutes (judge and Codex). Claude Code runs the helper again after 2 hours (`CLAUDE_CODE_API_KEY_HELPER_TTL_MS`). The token must stay valid for the full cache time.
   4. **Command.** `airedale experiment.toml --gateway-config gateway.toml --no-progress --jobs 4 --min-score 0.8`. `--no-progress` keeps the CI log readable. `--jobs N` sets the number of agent runs at the same time.
   5. **Threshold.** The rubric marks one run as `pass` at a score of `0.8` (`pass_threshold`). `--min-score 0.8` uses the same value for the mean of each cell.
   6. **Exit codes.** Link to the CLI reference table. Say which codes a CI step can retry (`1`) and which it must not retry (`2`, `3`).
   7. **Example GitHub Actions workflow.** A short YAML file: `runs-on` set to a self-hosted label placeholder, `actions/checkout`, `astral-sh/setup-uv`, `uv sync --frozen`, then the command above with the 3 secrets in `env`. A note says that the example is not run by the CI of this repository.

</details>

<details>
<summary>AGENTS.md: exact changes</summary>

1. **`AGENTS.md:141-142`** (`[defaults]` example comments): `max_turns` comment becomes "outer agent loop cap (Claude, pi; not Codex)". `effort` comment becomes "reasoning effort hint (Claude, pi; not Codex)".
2. **`AGENTS.md:209-223`** (notes): add 1 bullet, "Engine support for `max_turns` and `effort`", with the same facts as the README table: Claude applies both (effort `low`/`medium`/`high`/`xhigh`/`max`, another value raises); pi caps turns in the runner and maps effort to `--thinking` (another value logs a warning); Codex applies neither and only reports `max_turns` as `max_iterations`. Add the rule: "When you change how an engine applies `allowed_builtin_tools`, `max_turns` or `effort`, update this bullet and the README table 'Engine support for scenario limits'."
3. **`AGENTS.md:388`** (pi note): keep it; it already matches the code.
4. **`AGENTS.md:452-503`** (module layout): add `score_gate.py  --min-score gate: mean score per cell over all repetitions`.
5. **`AGENTS.md:639-661`** (CLI contract): add the `--min-score X` line. Replace "Exit non-zero on config errors or when `--fail-fast` and a cell fails." with the exit code table and the gate rules from decision 2.

</details>

## Tests

New tests in `tests/test_cli.py`. Most tests replace `airedale.experiment.run_experiments` with a fake that returns `ExperimentRunSummary` objects with set `scores`, so the tests run offline.

<details>
<summary>Test list</summary>

`tests/test_cli.py`:
1. Parser: `--min-score` default is `None`. `0`, `0.8`, `1` are accepted.
2. Parser: `-0.1`, `1.1`, `nan`, `inf`, `abc` cause `SystemExit` with code `2`.
3. No flag, low scores and a task error: exit `0`.
4. Flag `0.8`, all cell means `>= 0.8`: exit `0`, and `stderr` has `score gate: all`.
5. Flag `0.8`, one cell mean below `0.8`: exit `3`, and `stderr` names the cell.
6. All repetitions are used: scores `[0.9, 0.3]`, flag `0.8`: exit `3` (the first repetition alone passes).
7. Mean of all repetitions: scores `[1.0, 0.6]`, flag `0.8`: exit `0`.
8. Exact threshold: scores `[0.8, 0.8, 0.8]`, flag `0.8`: exit `0`.
9. Missing score (`None` in `scores`): exit `3`.
10. Empty summary list (not a dry run), with the flag: exit `3`.
11. `--dry-run` with the flag: exit `0`.
12. Interrupted: the fake raises `EvaluationInterrupted`: exit `130`, with and without the flag.

`tests/test_score_gate.py` (new): `check_scores` and `format_report` for pass, fail, missing, and empty input.

`tests/test_experiment.py`:
1. `_collect_scores` with fake ddtrace `ExperimentRun`-like objects (attribute `rows`), 2 runs: returns 1 score per repetition across both runs.
2. `_collect_scores`: a row with a task error, an evaluation with an error, a `None` value, a `bool` value, and a `nan` value each give `None`.
3. `_collect_scores`: a result without `runs` returns no scores.
4. `run_experiments` raises `EvaluationInterrupted` when the matrix is cancelled. Replace `_run_cell` with a coroutine that raises `asyncio.CancelledError`, and replace `enable_llmobs` and `dataset_module.get_or_create_dataset` with mocks (as in the existing tests at `tests/test_experiment.py:313-346`).

</details>

Commands:

```bash
uv run pytest tests/test_cli.py tests/test_score_gate.py tests/test_experiment.py
uv run pytest
uv run ruff format --check .
uv run ruff check --no-fix .
uv run pyright
```

## Acceptance criteria

Tags: `unit test` = a test in the list above passes; `docs check` = the Reviewer compares the text with the cited code lines; `CI` = the required CI checks pass; `review` = the Reviewer checks it by reading the diff.

- [ ] `unit test` `--min-score` accepts only finite values in `[0, 1]`; other values exit `2`.
- [ ] `unit test` Without `--min-score`, exit codes `0`, `1`, `2` do not change for completed runs.
- [ ] `unit test` With `--min-score`, the gate uses the scores of all repetitions; the `[0.9, 0.3]` case exits `3`.
- [ ] `unit test` A missing score, a task error, or an empty matrix makes the gate exit `3`.
- [ ] `unit test` `--dry-run` with `--min-score` exits `0`.
- [ ] `unit test` An interrupted run exits `130`, with and without the flag.
- [ ] `unit test` `_collect_scores` reads `result["runs"]` and never falls back to `result["rows"]`.
- [ ] `review` `ExperimentRunSummary.rows` and the summary table do not change.
- [ ] `review` `src/airedale/harness/codex.py` does not change.
- [ ] `docs check` The README engine table matches `claude.py:283-294` and `:1048-1053`, `codex.py:159-183`, `pi.py:98-100`, `:836-841`, `:199`, and `base.py:469`.
- [ ] `docs check` README and AGENTS.md list the same 5 exit codes and the same gate rules.
- [ ] `docs check` The "Run in CI" section has the 7 subsections in decision 3, with the 30-minute and 2-hour cache times (`gateway.py:28`, `claude.py:80`).
- [ ] `docs check` No Multica issue key or Multica URL in the repository files or in the PR text.
- [ ] `CI` `ruff format`, `ruff check`, `pyright`, and `pytest` pass on all supported Python versions.

## Review requirements

- Reviewer: the standard review of the PR, with the `docs check` items above. Required.
- Adversarial Reviewer: not required. Reason: the issue is classified as standard risk, the gate is opt-in, and only the interrupt exit code changes for existing users.
- Romain: approves this design, then the plan, and merges the PR.

## Risks

| Risk | How the design reduces it |
|---|---|
| A false pass in CI. | Scores come from all runs. A missing score, a task error, or no cell fails the gate. There is no fallback to `rows`. Tests 6, 9 and 10 cover it. |
| ddtrace changes the shape of `result["runs"]`. | `ddtrace` is pinned (4.17.2). When the shape is not readable, the scores are missing, so the gate fails (no false pass). A unit test uses the `ExperimentRun` shape. |
| Merge conflict with the summary-display fix (DataDog/airedale#39), which also edits `_run_cell`. | This PR adds a new `scores` field and does not change `rows`. The conflict, if any, is a few lines. |
| The engine table becomes wrong when the Codex engine work (DataDog/airedale#31) lands. | `AGENTS.md` gets a rule to update the table with any engine change. |
| A script depends on exit `0` after Ctrl+C. | Low probability: a cancelled run is not a success. The change is in the README exit code table. |

## Out of scope

- Any change to `src/airedale/harness/codex.py` (`effort`, `max_turns`, tools). Owner: DataDog/airedale#31.
- Changes to the summary table, `rows`, counts, or score columns. Owner: DataDog/airedale#39.
- Making collected task errors fail by default, without the flag.
- A CI workflow file in this repository's `.github/workflows`. The recipe is only an example in `README.md`.

## Follow-up

- Decide if a completed run with collected task errors must exit non-zero by default. Reason: today such a run exits `0` without `--fail-fast` (`experiment.py:295`, `cli.py:163`); this design keeps that behavior to stay opt-in.
