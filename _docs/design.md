# Deterministic evaluators next to the rubric judge

## 1. Problem statement

### Current behavior

All facts in this section are observed on `main` at `513c687`, unless the text says "inferred".

- Each experiment cell gets exactly one evaluator: `RubricEvaluator` (label `rubric_score`) or `DecisionsRubricEvaluator` (label `decisions_rubric_score`), selected by `judge_type` (`src/airedale/experiment.py:564-569`).
- Each task must have `criteria`. The task keys are a closed set (`src/airedale/config/experiment.py:815-826`), and `TaskConfig.__post_init__` refuses an empty list (`src/airedale/config/experiment.py:298-301`).
- The dataset record of a task holds `expected_output = {"criteria": [...]}` and `latency_threshold_ms` in its metadata (`src/airedale/dataset.py:37-50`). The sync compares the whole `input_data`, `expected_output` and `metadata` values of each record and pushes a new dataset version when one differs (`src/airedale/dataset.py:80-111`, `:161-166`).
- `latency_threshold_ms` is stored, but no code reads it (README task table, `README.md:459`).
- The workspace is removed when the `async with workspace_manager.workspace(...)` block exits (`src/airedale/experiment.py:422-534`, `src/airedale/workdir.py:106-138`). The task returns its output after that block (`src/airedale/experiment.py:536-543`). `ddtrace` 4.17.2 runs the evaluators of a row only after the task of that row returns (`ddtrace/llmobs/_experiment.py:3079-3094`). So an evaluator cannot read the live workspace.
- The summary reads one evaluation per row, from a fixed list of two labels, and counts a row without one of them as an error (`src/airedale/summary.py:25`, `:56-86`). The `--min-score` gate uses the same row rules (`src/airedale/score_gate.py:37-64`, `src/airedale/cli.py:203-208`).

### Impact

- An exact check (a JSON value, a pattern, a forbidden tool) costs one judge call for each criterion and each run, and the judge can be wrong ([DataDog/airedale#37](https://github.com/DataDog/airedale/issues/37)).
- A check on the result of the work (tests pass in the workspace, no diff) is not possible in Airedale.
- A task cannot be graded without a judge.

### Goals

- Configure deterministic evaluators for each task, and as defaults for all tasks, next to the judge or without it.
- Support the evaluator types of the GitHub issue: `regex`, `json_match`, `tool_calls`, `command`, `python`, and `latency`.
- Report each evaluator to LLM Observability under its own label, with a score, an assessment, a reasoning text and metadata.
- Make the summary and the `--min-score` gate aggregate rows with more than one evaluator, or with no judge, without false errors.
- Keep the behavior of configurations that do not use the new keys the same.

### Exclusions

- Passing tool calls or the workspace diff to the judge: [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38).
- Tool-call guards before execution, and sandbox policy: [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).
- Local export of results (`--out DIR`): [DataDog/airedale#36](https://github.com/DataDog/airedale/issues/36).
- A mapping of tool names between engines (each engine records its own names; see the `tool_calls` rules).
- Summary evaluators (`summary_evaluators` of `ddtrace`).

## 2. Proposed solution

### Overview

Each task gets an optional `evaluators` array of tables. `[defaults]` can give the same array to all tasks. At load, Airedale makes one typed, frozen configuration object for each entry, and checks its keys, its label and its values. For each cell, `_run_cell` makes one `ddtrace` evaluator for each entry, after the judge when the task has criteria. The dataset does not get the evaluator configuration. Two checks need data that only the task body has: the agent run time (`latency`) and the result of a command in the live workspace (`command`). The task body measures or runs them before the workspace is removed, and puts the results in a new `checks` field of the task output. The evaluators read that field later. The summary takes the lowest score of the scored evaluators of a row as the row score. The gate uses this row score without other changes.

```mermaid
flowchart TD
    toml["experiment.toml: tasks with criteria and evaluators, defaults with evaluators"] --> load["load_experiment: parse entries, apply defaults, check labels and criteria rule"]
    load --> dataset["dataset record: prompt, criteria, metadata. No evaluator configuration"]
    load --> cell["_run_cell: judge if the task has criteria, then one evaluator for each entry"]
    cell --> task["experiment_task"]
    subgraph live["live workspace"]
        task --> agent["agent run, run time measured"]
        agent --> capture["workspace capture, when on"]
        capture --> commands["command checks, in configuration order"]
    end
    commands --> output["task output: answer, usage, tool_calls, harness, workspace, checks"]
    output --> evaluators["ddtrace evaluators of the row: one label each"]
    evaluators --> llmobs["LLM Observability: one score metric for each label"]
    evaluators --> rows["experiment rows"]
    rows --> summary["summary: row score is the lowest scored value"]
    summary --> gate["--min-score gate: cell mean of row scores"]
```

### Delivery in two pull requests

Deliver the feature in two pull requests, in this order. Each one can be merged and verified alone.

1. **Output checks:** the configuration schema, criteria-free tasks, `regex`, `json_match`, `tool_calls`, `latency`, the `checks.run_ms` field, the evaluator list of each cell, the experiment configuration record, the dry-run listing, the summary and the gate. These evaluators are pure functions of the task output. They run no code that the configuration supplies.
2. **Workspace and code checks:** `command` and `python`. They start processes in the live workspace or load user code into the Airedale process. They need a focused security review.

Reason: the first part gives deterministic grading to users without the new execution surface. A slow security review of the second part does not block it. The split is by user-visible behavior, not by layer: each part has its own types, tests and documentation. Until the second part merges, `type = "command"` and `type = "python"` are unknown types and give a `ConfigError`.

### Configuration schema

```toml
# Defaults for every task that does not set `evaluators`.
[[defaults.evaluators]]
type = "tool_calls"
name = "no_writes"
forbid = ["Write", "Edit", "write", "edit", "apply_patch"]

[tasks.count-files]
prompt = "Count the Python files under src/ and answer as JSON: {\"count\": N}."
# criteria is optional here: the task has an evaluator that is not report_only.
# This task sets its own list, so the default `no_writes` does not apply to it.

[[tasks.count-files.evaluators]]
type = "json_match"
expected = { count = 12 }      # mode = "subset" (default) or "exact"

[[tasks.count-files.evaluators]]
type = "regex"
pattern = '"count"\s*:\s*12'

[[tasks.count-files.evaluators]]
type = "latency"
max_ms = 60000                 # default: the latency_threshold_ms of the task
report_only = true

[[tasks.count-files.evaluators]]
type = "command"               # second pull request
name = "tests"
run = ["python", "-m", "pytest", "-q"]
timeout_seconds = 300

[[tasks.count-files.evaluators]]
type = "python"                # second pull request
file = "checks/count.py"       # relative to the directory of experiment.toml
function = "score"
```

Keys of every entry:

| Key | Required | Rule |
|---|---|---|
| `type` | yes | One of the types below. Another value is a `ConfigError`. |
| `name` | no | The LLM Observability label. Default: the `type` value. |
| `pass_threshold` | no | A number in `[0, 1]`, default `1.0`. The assessment is `pass` when the value is at or above it. |
| `report_only` | no | Boolean, default `false`. When `true`, the result goes to LLM Observability but not to the row score, the pass count, the error count or the gate. |

Keys of each type:

| Type | Keys | Value |
|---|---|---|
| `regex` | `pattern` (required string, compiled at load) | `1.0` when `re.search` finds the pattern in the answer, else `0.0`. Inline flags such as `(?i)` work. |
| `json_match` | `expected` (required: a non-empty table, an array or a scalar), `mode` (`"subset"` or `"exact"`) | The fraction of leaf paths that match. Rules below. |
| `tool_calls` | `forbid`, `require` (lists of names; at least one non-empty) | The fraction of rules that hold. Rules below. |
| `latency` | `max_ms` (positive integer) | `1.0` when the agent run time is at or below the limit, else `0.0`. |
| `command` | `run` (required non-empty list of non-empty strings), `timeout_seconds` (number in `(0, 3600]`, default `300`), `output_tail_bytes` (integer in `[0, 16384]`, default `0`) | `1.0` when the exit code is `0`, else `0.0`. |
| `python` | `file` (required path), `function` (required identifier) | The value that the function returns. Rules below. |

Rules for the list:

- **Defaults replace, they do not merge.** A task that sets `evaluators` uses only its own list. `evaluators = []` turns the defaults off for that task. Reason: every other `[defaults]` field uses this rule (`AGENTS.md:215`, `README.md:250-255`), so users learn no new merge rule, and the complete list of a task is in one place.
- **Labels.** A label must match `^[A-Za-z0-9_-]+$`, the rule that `ddtrace` applies to evaluator names (`ddtrace/llmobs/_experiment.py:262-276`). The labels of one task must be unique, because `ddtrace` keeps only the last result of a repeated label (`ddtrace/llmobs/_experiment.py:3021-3039`). `rubric_score` and `decisions_rubric_score` are reserved for the judge, also on a task without criteria. When two entries of a task get the same default label, the error asks for a `name` on each. Reason: a label that comes from the position of the entry would change when the user moves an entry, and the LLM Observability metric would break.
- **Criteria rule.** `criteria` becomes optional. A task must have a non-empty `criteria` list, or at least one evaluator that is not `report_only`. Otherwise the load fails, because the row would have no score. When `criteria` is empty or absent, the cell has no judge: no judge call, no judge cost, no judge label.
- **Latency limit.** `max_ms` falls back to the `latency_threshold_ms` of the task. When neither is set, or the value is not a positive integer, the load fails. So a `latency` entry in `[defaults]` uses the limit of each task. Reason: the GitHub issue asks the `latency` evaluator to use the existing key, and an explicit entry keeps the current "reported only" meaning of `latency_threshold_ms` for configurations without it.
- **Validation at load.** Every rule above, the regex compile, the `json_match` values (a TOML date or time, `inf` and `nan` have no JSON form and are refused, with the check that `pi_models` already uses: `_check_json_value`, `src/airedale/config/gateway.py:76-100`) and the `python` file path (resolved relative to the directory of `experiment.toml`, like the other file paths, `AGENTS.md:469`) give a `ConfigError` that names the task, the entry and the key. The CLI exits with code `2`.

### Evaluator results in LLM Observability

- **One `ddtrace` evaluator for each entry.** Its name is the label. Reason: `ddtrace` runs each evaluator in its own call and keeps the error of one evaluator out of the results of the others (`ddtrace/llmobs/_experiment.py:2909-3022`).
- **Pure checks run in a thread.** `regex`, `json_match`, `tool_calls`, `latency` and `command` subclass the synchronous `BaseEvaluator`, which `ddtrace` runs with `asyncio.to_thread` (`ddtrace/llmobs/_experiment.py:2946-2963`). Reason: a slow pattern does not block the event loop of the other cells. The evaluators keep no state between calls, because `ddtrace` can call `evaluate` from several threads at the same time (`ddtrace/llmobs/_experiment.py:404`).
- **Result shape.** Each evaluator returns `EvaluatorResult(value=<float in [0, 1]>, assessment="pass" | "fail", reasoning=<fixed text>, metadata=<details>, tags={"evaluator_type": <type>})`. Reason: a number becomes a score metric, which LLM Observability can average next to the judge score. A Boolean becomes a different metric type (`ddtrace/llmobs/_experiment.py:2233-2243`).
- **No raw text in errors and reasoning.** `ddtrace` copies `str(error)` of an evaluator to LLM Observability (`AGENTS.md`, "Errors that reach ddtrace"). So the built-in evaluators never put the answer, a tool argument or command output in an error or in the reasoning. The reasoning has only counts, labels and values from the configuration. For example: `2 of 3 expected values match`.
- **A failed run.** `ddtrace` also evaluates a row whose task raised, with `output_data = None` (`ddtrace/llmobs/_experiment.py:2781-2830`, `:3079-3094`). Then each deterministic evaluator returns `0.0`, `fail`, and the reasoning `The run failed: there is no output to check.` The summary counts that row as an error, as today.
- **A broken output.** When the output exists but a field that the evaluator needs is missing or has the wrong type, the evaluator raises a fixed-text error (for example `checks.run_ms is missing`). The row is an error. Reason: this is a defect, not a result of the agent.

Scoring rules of each type:

- **`regex`:** the pattern is searched in `output["answer"]`. Python's `re` cannot stop a search; the pattern is configuration, which Airedale trusts.
- **`json_match`:** Airedale parses the stripped answer as JSON. When that fails and the answer has exactly one fenced code block, it parses that block. When that fails too, the value is `0.0`. The rules use three terms:
  - **JSON equality** is recursive. Two values are equal only when they have the same JSON kind (null, Boolean, number, string, array, object). A Boolean never equals a number, so `[true]` does not equal `[1]`. Two finite numbers are equal when `==` says so, so `12` equals `12.0`. A number that is not finite (the answer can hold `NaN` or `Infinity`) equals nothing. Two arrays are equal when they have the same length and each pair of elements is equal by this rule. Two objects are equal when they have the same keys and the values of each key are equal by this rule.
  - **Leaf paths.** An object with at least one key adds each key to the path and continues into its value. Each other value is a leaf: a scalar, an array (with all its content), and an empty object `{}`. So `expected = { a = {} }` has one leaf path, `a`, that matches only an empty object. A path is the list of its keys, so a key that holds a dot (`"a.b"`) is not the same path as a nested key `b` under `a`.
  - **A matched path** is a path that is a leaf path on both sides, with JSON-equal leaves.

  In `subset` mode, the value is the matched paths divided by the leaf paths of `expected`; extra keys in the answer do not count. In `exact` mode, the divisor is the union of the leaf paths of `expected` and of the answer, so an extra key in the answer (also `"extra": {}`) lowers the value. A scalar or array `expected` has one leaf path, the root, and gives `1.0` or `0.0`. Each `expected` has at least one leaf path, because an empty top-level table is refused at load, so the divisor is never zero. The metadata lists the missing and the different expected paths, and the count of unexpected paths (not their names: they come from the model). Reason for `subset` as the default: models often add explanation keys, and the GitHub issue asks for both modes.
- **`tool_calls`:** each name in `forbid` and in `require` is one rule. A `forbid` rule holds when no record in `output["tool_calls"]` matches. A `require` rule holds when at least one record matches. All records count: nested calls, and calls that ended with an error. A name matches exactly and with the same case, or as a prefix when the entry ends with one `*` (for example `mcp.apm.*`). The metadata lists the rules that do not hold and the distinct tool names of the run (at most 50), so that a user can fix a name that does not match.
- **`latency`:** the value compares `checks.run_ms` with the limit. `run_ms` is the wall-clock time of `runner.run` (`src/airedale/experiment.py:457-503`), not the time of the whole task span. Reason: the span also holds workspace setup, capture and command checks, which are not the work of the agent.
- **`command`:** the evaluator reads `checks.commands[<label>]`. Exit code `0` gives `1.0`. Another exit code or a timeout gives `0.0`. A command that could not start raises the fixed error `command could not start (<reason>)`, so the row is an error and the gate says that the check did not run.
- **`python`:** rules in "Python evaluator boundary" below.

### The `checks` field of the task output

The task output gets a `checks` object only when the cell has a `latency` or a `command` evaluator. Reason: configurations without them keep the same four or five output keys (`tests/test_experiment_capture.py:107-111` checks the exact keys).

```json
{
  "run_ms": 41234.5,
  "commands": {
    "tests": {
      "exit_code": 1,
      "timed_out": false,
      "duration_ms": 5321.0,
      "stdout_bytes": 18233,
      "stderr_bytes": 0,
      "report": "written"
    }
  }
}
```

- `report` is `written`, `not_written` or `none`, as for the workspace capture report (`src/airedale/workspace_capture.py:56-69`). The path of the file goes to a local log line only.
- A command that could not start has `"error": "not_found" | "permission_denied" | "start_failed" | "internal_error"` and no exit code.
- With `output_tail_bytes = N` (N > 0), the record also has `stdout_tail` and `stderr_tail`: the last N bytes of each stream, decoded as `UTF-8` with replacement characters.

### Order in the task body

`HarnessResult` (`src/airedale/types.py:250-270`) gets a `checks` field, which `to_output_data()` adds when it is set.

```mermaid
sequenceDiagram
    participant Task as experiment_task
    participant Work as workspace
    participant Agent as agent runner
    participant Capture as workspace capture
    participant Check as command runner
    participant Eval as ddtrace evaluators
    Task->>Work: make a fresh workspace and apply setup steps
    Task->>Agent: run the agent (the run timeout covers only this)
    Agent-->>Task: result, run_ms
    Task->>Capture: capture the changes of the agent (when capture is on)
    loop each command entry, in configuration order
        Task->>Check: start the argv in the workspace, own process group, filtered environment
        Check-->>Task: exit code, timed_out, byte counts
        Check->>Check: stop and reap the whole process group
    end
    Task->>Work: remove the workspace
    Task-->>Eval: output with checks
    Eval->>Eval: score each label (the workspace does not exist now)
```

- **Commands run after the capture.** Reason: the capture records what the agent changed. Files that a command makes (build output, test caches) must not show as changes of the agent.
- **Commands run only after a successful agent run.** When the run fails or times out, the task raises before the commands, as today. Reason: the summary counts that row as an error in all cases, and a half-done workspace can make a command hang.
- **A capture error does not stop the commands.** Reason: a capture failure never replaces the run outcome (`AGENTS.md`, section 5).
- **A failure of the command runner does not fail the run.** An internal error gives `"error": "internal_error"` for that label. A cancellation (Ctrl+C) is not caught: the runner stops the process group and the cancellation continues, before the workspace is removed.
- **Commands run one after the other.** Each one sees the files of the earlier ones. A timeout of one command does not stop the next.

### Command execution boundary

- **No shell.** `run` is an argv list. A string is refused at load. Reason: no quoting rules that differ between POSIX and Windows, and no injection through the configuration. A user who wants a shell writes `["sh", "-c", "..."]`.
- **Program lookup.** On POSIX, Python looks up `run[0]` in the `PATH` of the child environment (CPython `subprocess.py:1917`). On Windows, Airedale resolves it with `_resolve_windows_program` of the pi runner (`src/airedale/harness/pi.py:1134`), because Windows looks in the `PATH` of the parent.
- **Working directory:** the root of the workspace of the run. With `repo = "self"`, this is a worktree of a cached clone, never the checkout of the user (`AGENTS.md:329`).
- **Environment.** Airedale builds it with `agent_env.resolve` (`src/airedale/agent_env.py:143-179`), with the `env` rules of the scenario (`allow`, `deny`, `set`), `gateway_credential=True`, all gateway key names and `pi=True`. So every provider credential, every gateway key variable, the pi session variables and every `DD_*`, `DATADOG_*` or `_DD_*` variable that an exact `allow` entry does not name are removed (`src/airedale/agent_env.py:98-126`). No runner value is added (no `CODEX_HOME`, no gateway token). Reason: the command sees the same tool environment as the commands of the agent, and a check needs no model or Datadog credential.
- **Input:** `stdin` is closed (`DEVNULL`).
- **Time limit:** `timeout_seconds` for each command, default 300 seconds. Reason: `--run-timeout` covers only the agent run, so an unbounded command could stop the matrix. A slow test suite can set a higher value, up to one hour.
- **Process tree.** The command starts in its own process group on POSIX, and in a Job Object on Windows. On a timeout, on a cancellation and also after a normal exit, Airedale stops the whole group (SIGTERM, a 5-second grace, then SIGKILL) and reaps the process. It reuses these pi helpers by import: `_wait_for_exit` and `_finish_cleanup` (`src/airedale/harness/pi.py:921-944`), `_stop_process_group` (`:1300-1390`), `_resolve_windows_program` (`:1134`), and `WindowsJob` (`src/airedale/windows_job.py`). Reason: these helpers already handle a child that keeps a pipe open, a second cancellation and Windows. An import keeps pi and its tests the same; `src/airedale/experiment.py:43` already imports a private pi helper.
- **Memory and pipes.** `src/airedale/workspace_checks.py` has its own tail buffer and drain function. They count all bytes of each stream, keep only the last 64 KiB in memory, and do not strip the text. Reason: the pi `_TailBuffer` and `_drain` keep no byte count, and `_TailBuffer.text()` strips white space (`src/airedale/harness/pi.py:1273-1297`), but the `checks` record needs exact byte counts and an exact tail. When the command exits but a child keeps a pipe open, Airedale reads for at most the grace time, then stops the group, as the pi runner does (`src/airedale/harness/pi.py:885-889`).
- **Output that leaves the machine.** By default, LLM Observability gets only the exit code, `timed_out`, the duration, the byte counts and the report status. When a command fails or times out, the two tails go to a private report `command-check-<time>-<id>.log` through `open_private_report` (mode 0600, `src/airedale/private_report.py:31-64`). On Windows no file is written, and `report` is `not_written`. `output_tail_bytes` is an explicit opt-in to send a raw tail to LLM Observability.
- **No pattern redaction.** Airedale does not search the output for secrets. Reason: the repository removed its known-secret redaction because a match list cannot be complete (`AGENTS.md`, "Raw values of a failed run"). The protection is a filtered environment, no raw output by default, and a private file.
- **Trust.** The command runs as the same OS user, without a sandbox, like the commands of the agent. It can read files outside the workspace, for example `~/.codex/auth.json` or the copy of it in the isolated Codex home under the workspace (`src/airedale/harness/codex.py:456-477`). This is the trust level of the model and the repository today (`AGENTS.md:462`). The README must say that `output_tail_bytes` sends what the command prints, without changes.
- **Concurrency:** the commands run inside the cell, so `--jobs N` also limits the number of commands at the same time.
- **Progress:** one progress line for each command, with the label and the exit code only.

### Python evaluator boundary

- **Loading.** The load checks that `file` exists. `run_experiments` imports each file of the selected tasks once, after the `--dry-run` return and before LLM Observability starts, under a private module name, with `importlib.util.spec_from_file_location`. It does not change `sys.path`. An import error, a missing attribute or an attribute that cannot be called is a `ConfigError` (exit code `2`). Reason: a dry run must not run user code, like the pi checks (`AGENTS.md`, "Pi checks before managed servers"), and a change to `sys.path` could hide standard modules for all of Airedale.
- **A failed run.** When `context.output_data` is `None`, the wrapper does not call the function. It returns `0.0`, `fail` and the same fixed reasoning as the built-in evaluators. Reason: user code that expects an output would raise on `None`, which would give an evaluator error, and with `--fail-fast` it would stop the matrix for a row that is already an error.
- **Call.** The function gets the `ddtrace` `EvaluatorContext`: `output_data` (answer, usage, tool calls, workspace capture, checks), `input_data`, `expected_output` and `metadata`. It cannot see the live workspace: a check of live files is a `command`. A coroutine function is awaited. Another function runs in a thread.
- **Return value.** The wrapper always returns an `EvaluatorResult` whose value is a `float` in `[0, 1]` and whose assessment is `pass` or `fail`. Reason: `ddtrace` makes a Boolean value a Boolean metric (`ddtrace/llmobs/_experiment.py:2235-2236`), the summary counts a Boolean value as an error (`src/airedale/summary.py:81`), and it counts a pass only for the assessment `pass` (`src/airedale/summary.py:85`). The rules:
  - A Boolean gives `1.0` for `True` and `0.0` for `False`.
  - A finite `int` or `float` in `[0, 1]` (not a Boolean) gives `float(value)`.
  - An `EvaluatorResult` gets the same rules for its `value`. Its `reasoning` and `metadata` are kept. Its `assessment` is kept when it is `pass` or `fail`. When it is `None`, the wrapper sets `pass` if the value is at or above `pass_threshold`, else `fail`. Its tags are kept, and the wrapper sets `evaluator_type = "python"`.
  - A bare Boolean or number gets its assessment from `pass_threshold` in the same way.
  - Any other value raises the fixed error `python evaluator returned an unsupported value`: a number out of range or not finite, a string, `None`, an assessment other than `pass`, `fail` or `None`, and a `MultiEvaluatorResult`.
- **Errors.** An exception of the function becomes a `PythonEvaluatorError` with only the type and place, through `safe_error` (`src/airedale/safe_log.py:94`), as `RubricEvaluator` does (`src/airedale/scoring/rubric.py:130-145`).
- **Trust.** The function runs in the Airedale process with its full environment (Datadog keys, provider keys). This is the trust level of `experiment.toml`, which already starts MCP server commands. The README must say so.

### Dataset records

The dataset record does not change, except that a task without criteria stores `expected_output = {"criteria": []}`. The evaluator configuration is never written to the dataset. Reason: the sync pushes a new dataset version when any field of a record differs (`src/airedale/dataset.py:161-166`). Evaluator configuration in the record would make a new version for each change of a pattern or an expected value, and would mix grading configuration with task data. `_run_cell` already has the `TaskConfig` of the cell, so the evaluators do not need the dataset to get their configuration. A task that adds evaluators and keeps its criteria has the same record as before, so an existing dataset is not changed.

### Experiment configuration, tags and dry run

- When the task has evaluators, the `config` of its experiments gets an `evaluators` list: label, type, `pass_threshold`, `report_only` and the keys of the type. The `run` argv of a command is reported as written, like the command of a scenario MCP server (`AGENTS.md:840`). The `file` of a `python` evaluator is reported as written in `experiment.toml`, not as the resolved local path. Reason: the configuration is visible next to the results in Datadog, without a change to the dataset, and a resolved path can show the home directory of the operator.
- A cell without a judge has no `judge_model` and no `judge_type` in its `config` and its tags.
- `--dry-run` adds ` [evaluators=<labels>]` to the line of a cell only when its task has evaluators or no judge. Reason: users can check labels without a run, and the dry-run output of current configurations stays the same.

### Summary and `--min-score`

- `ExperimentRunSummary` and `ExperimentSummary` get the scored labels and the `report_only` labels of the cell, from the evaluator list that `_run_cell` made.
- **Row error:** the task failed, or a scored label is missing, has an error, or has a value that is not a number in `[0, 1]`. This is the current rule, applied to each scored label.
- **Row score:** the lowest value of the scored labels. Reason: a deterministic check is usually a must-pass check. With the lowest value, a failed check gives the row a low score, and the gate fails for it. A mean would hide it: with five evaluators, one failed check still gives `0.8`. With only the judge, the lowest value is the judge score, so the current results do not change.
- **Row pass:** every scored label has the assessment `pass`.
- **`report_only` labels** do not change the row score, the pass count, the error count or the gate. Their means, passes and errors are shown in the evaluator lines.
- **Evaluator lines.** When a cell has more than one label, the summary prints one line for each such cell after the table, for example `anthropic/claude-sonnet-4-6 | baseline | count-files: rubric_score 0.85 (5/5 pass), json_match 1.00 (5/5), tool_calls 0.80 (4/5), latency 1.00 (5/5, report only)`. The legend gets one more line: `With several evaluators, the score of a run is its lowest evaluator score, and a run passes when all its evaluators pass.` Both appear only when a cell has more than one label. Reason: the summary of current configurations stays the same.
- **Gate.** `check_scores` keeps its rule: no warning, all repetitions counted, no error row, and the cell mean of row scores at or above X. For a failed cell, `format_report` also names each label with errors (with the number of repetitions), and each scored label that is below X in at least one counted repetition (with the number of those repetitions), for example `below 0.80: a in 1 of 5 runs, b in 1 of 5 runs`. Reason: a CI log must show which check failed. A rule that names only the labels whose cell mean is below X can name no label: with `a` failing in run 1 and `b` failing in run 2 of 5, both label means are `0.80`, but the cell mean of row scores is `0.60`.

### Components

- **Change** `src/airedale/config/experiment.py`: the entry types, the `evaluators` key in tasks and `[defaults]`, the label and criteria rules.
- **Add** `src/airedale/scoring/deterministic.py`: the evaluator classes of all six types.
- **Add (second pull request)** `src/airedale/workspace_checks.py`: the command runner, with its own counting tail buffer and drain function.
- **Change** `src/airedale/experiment.py`: the evaluator list of each cell, `run_ms`, the command checks in the task body, the experiment `config`, the dry-run line, the Python file import.
- **Change** `src/airedale/types.py`: `HarnessResult.checks`.
- **Change** `src/airedale/summary.py` and `src/airedale/score_gate.py`: the row rules, the evaluator lines and the gate reasons.
- **Change** `src/airedale/dataset.py`: an empty criteria list.
- **Reuse** `agent_env.resolve`, `_check_json_value`, the pi process helpers named in "Command execution boundary", `WindowsJob`, `open_private_report`, `safe_error`.
- **Change** `README.md`, `AGENTS.md` (sections 2.1, 3, 5, 7) and `examples/experiment.toml`.

## 3. Edge cases and invariants

### Invariants

- A configuration without `evaluators` gives the same dataset records, the same evaluator list, the same experiment `config` and tags, the same output keys, the same dry-run text, the same summary text and the same gate result as `main`.
- The labels of a cell are unique, match the `ddtrace` name rule, and never use a judge label for another evaluator.
- No built-in evaluator puts the answer, a tool argument, command output or the text of a user exception in an error or a reasoning text.
- The evaluator configuration is never in the dataset.
- A command runs only while the workspace exists, after the capture. Its whole process group is stopped and reaped before the workspace is removed, also on a timeout or a cancellation.
- The command environment never holds a provider credential, a gateway key variable, a gateway token or a `DD_*` variable that an exact `allow` entry does not name.
- Without `output_tail_bytes`, no raw command output leaves the machine.

### Edge cases

- **Empty answer:** `regex` searches the empty string (a pattern such as `^$` matches). `json_match` gives `0.0`.
- **JSON details:** duplicate keys keep the last value (Python `json`). A number in the answer that is not finite equals nothing. TOML has no null, so an expected JSON `null` cannot be written; a `python` evaluator can check it.
- **Empty tables in `json_match`:** an empty top-level `expected = {}` is refused at load, because it has no leaf path. A nested `{}` is a leaf that matches only `{}`.
- **Tool names differ between engines:** Claude records `Write`, `Bash` and `mcp.<server>.<tool>` (`src/airedale/harness/claude.py:1091-1096`). Codex records `shell`, `apply_patch`, `web_search` and `mcp.<server>.<tool>` (`src/airedale/harness/codex.py:576-706`). Pi records its own names, for example `write` and `bash` (`src/airedale/harness/pi.py:1955`). A `forbid` name for one engine does not match on another. The README lists the names, and the metadata shows the names of each run.
- **A tool record without a string name** matches no rule.
- **The latency of a timed-out run:** no output, so the row is an error. The summary Latency column stays the time of the whole span.
- **All entries `report_only` and no criteria:** refused at load.
- **A task-level list and a `[defaults]` list:** only the task list is used.
- **A command that prints gigabytes:** read to the end; only the last 64 KiB of each stream stay in memory. The byte counts are exact.
- **A command that starts a background child:** the group is stopped after the exit of the command. A child that leaves the group (`setsid`) on POSIX is not stopped. This is the same limit as for pi.
- **A command that edits the workspace:** later commands see the edit. The capture does not, because it ran before.
- **A missing executable:** an evaluator error, so the row is an error and the gate fails with the label named.
- **Windows:** the Job Object stops the tree. No private report is written. The workspace capture is not supported there (`AGENTS.md`, section 2.1), but the commands still run.
- **The same Python file in two entries:** imported once.
- **`--fail-fast`:** a failed check (`0.0`) is not an error and does not stop the matrix. An evaluator error stops it, as today. This is also true for a `report_only` evaluator: `ddtrace` raises on the first evaluator error when `raise_errors` is on, and it does not know about `report_only` (`ddtrace/llmobs/_experiment.py:2996-2999`).
- **`--judge-model` with criteria-free tasks:** accepted. It changes nothing for cells without a judge.

## 4. Alternatives considered

- **One pull request for all types.** Rejected: the security review of `command` and `python` would block the output checks, which carry no execution risk.
- **The mean of the evaluator scores as the row score.** Rejected: a failed must-pass check is hidden. With five evaluators, one failure still gives `0.8`, which passes `--min-score 0.8`.
- **A gate for each label (each label mean at or above X).** Rejected: it needs a new gate rule and new summary columns, the summary and the gate would no longer share one row score, and it does not need all checks to hold in the same run.
- **Weights for each evaluator.** Rejected: a new key with no data that shows a need. `report_only` covers the "observe only" case.
- **The judge as the only scored evaluator, deterministic results as information only.** Rejected: criteria-free tasks would have no score, and the checks could not gate CI.
- **Defaults that merge with the task list by label.** Rejected: no other `[defaults]` field merges, and removing one default from a task would need a new syntax.
- **A named registry of evaluators referenced from tasks.** Rejected: most entries hold values for one task (an expected JSON, a pattern), so a registry adds a level without reuse.
- **Evaluator configuration in the dataset `expected_output`.** Rejected: each configuration change makes a new dataset version and changes the records of existing datasets.
- **One composite evaluator that returns a `MultiEvaluatorResult`.** Rejected: one exception in any check removes the results of all checks of the row, because `ddtrace` then records one error under the evaluator name (`ddtrace/llmobs/_experiment.py:3001-3007`).
- **`command` as a normal evaluator after the task.** Rejected: the workspace is removed before evaluators run (`src/airedale/experiment.py:422-543`, `ddtrace/llmobs/_experiment.py:3079-3094`).
- **Commands before the capture.** Rejected: command side effects would show as changes of the agent.
- **Commands also after a failed or timed-out run.** Rejected: the row is an error anyway, and a half-done workspace can make a command hang.
- **A shell string for `run`.** Rejected: shell rules differ between platforms, and quoting errors are silent.
- **The full Airedale environment for commands.** Rejected: it holds Datadog keys, provider keys and gateway key variables that a check does not need.
- **A raw output tail in LLM Observability by default.** Rejected: the repository sends no raw subprocess output to LLM Observability by default (`AGENTS.md`, "Raw values of a failed run"). It stays an opt-in.
- **Secret pattern redaction of command output.** Rejected: the repository removed this approach because a match list cannot be complete.
- **CPU and memory limits (`setrlimit`).** Rejected: `preexec_fn` is not safe in a process with threads, Windows has no equivalent here, and the agent already runs commands without limits in the same workspace.
- **`callable = "module:function"` for `python`.** Rejected: the module must be on `sys.path`, which the `airedale` console script does not set to the configuration directory. Adding the directory to `sys.path` could hide standard modules.
- **Moving the pi process helpers to a shared module now.** Rejected for this work: 16 test lines use them through `airedale.harness.pi`, and 10 of them patch that module with `monkeypatch.setattr` (`PI_TERMINATE_GRACE_SECONDS` and `_stop_process_group`, in `tests/test_harness_pi.py` and `tests/test_windows_job.py`). A move would change what those patches reach.
- **A latency evaluator that turns on by itself when `latency_threshold_ms` is set.** Rejected: current configurations would get a new score and could fail their gate.
- **Boolean values for pass or fail checks.** Rejected: LLM Observability stores a Boolean as another metric type, which cannot be averaged with the judge score.

## 5. Assumptions and risks

### Assumptions

- **The row shape of `ddtrace` 4.17.2:** `row["evaluations"][<label>]` holds `value`, `error` and `assessment` (observed: `ddtrace/llmobs/_experiment.py:2996-3012`, `:2185-2205`, in an installed 4.17.2 package). Check: the summary tests run the real `ddtrace` `Experiment.run` through the `ddtrace_experiment` fixture (`tests/conftest.py:335-365`). If a later `ddtrace` changes the shape, these tests fail before users see wrong summaries.
- **The fixture replaces the evaluator list** with `service.evaluators` (observed: `tests/conftest.py:360-361`). Decision: the fixture uses the list that `_run_cell` passes when `service.evaluators` is not set. Reason: the real evaluator list of a cell then runs through the real `ddtrace` runner, and the current tests, which set `service.evaluators`, do not change.
- **The engines record tool names as listed under Edge cases** (observed in the runner code; not checked against live runs). If a name is different in a live run, only the README table changes.
- **Users trust their `experiment.toml`, the repository and the model** (observed: `AGENTS.md:462`). If a user needs to run untrusted repositories, `command` needs an OS sandbox, which is out of scope ([DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41)).
- **LLM Observability shows a score metric for each new label without setup** (inferred from the [Datadog evaluation developer guide](https://docs.datadoghq.com/llm_observability/investigate/evaluations/evaluation_developer_guide/)). If not, the results stay in the experiment rows, and the CLI summary is not affected.

### Risks and mitigations

- **A `forbid` list misses a tool name of another engine, so the check passes when it should fail.** Mitigation: the README name table, the tool names in the metadata of each result, and a `require` rule fails clearly when its name does not match.
- **The lowest-score rule lowers the scores of users who add evaluators.** Mitigation: this is the purpose of a must-pass check. `report_only` keeps a check out of the score. Unchanged configurations keep their results.
- **A command leaks a secret through the opt-in tail.** Mitigation: the opt-in is off by default, the environment has no credentials, and the README says that the tail is raw.
- **A command leaves a process that outlives the run.** Mitigation: group stop after every exit, the Job Object on Windows, and a test with a child process. Limit: a child that calls `setsid`.
- **A slow pattern or Python function keeps a thread busy.** Mitigation: the configuration is trusted. Ctrl+C cancels the cell. Thread work cannot be stopped in Python, and this is documented.
- **The second pull request is late.** Mitigation: the first pull request is complete without it, and unknown types give a clear `ConfigError`.

### Escalations

None. All choices are inside the authority of the project maintainers, with the approvals that "Review requirements" lists.

## 6. Success criteria

### Output checks pull request

- **[Unit test]** A configuration without `evaluators` loads to the same objects and the same errors as `main`. All current tests pass without changes to their assertions, including `tests/test_experiment_capture.py:107-111` (four output keys) and the summary tests.
- **[Unit test]** Each load rule gives a `ConfigError` that names the task, the entry and the key: an unknown type or key, a bad or duplicate or reserved label, criteria-free without a scored evaluator, a bad pattern, an empty expected table, a TOML date in `expected`, a threshold out of range, `latency` without a limit, `command` and `python` before the second pull request.
- **[Unit test]** For `regex`, `json_match`, `tool_calls` (exact, prefix, nested, failed calls) and `latency`: the value, the assessment and the metadata match a table of cases. No reasoning text holds a marker string that the test puts in the answer or in a tool argument.
- **[Unit test]** `json_match` cases: `expected = { a = {} }` gives `1.0` for `{"a": {}}` and `0.0` for `{"a": {"b": 1}}`; in `exact` mode `expected = { a = 1 }` gives `0.5` for `{"a": 1, "extra": {}}`; `[true]` does not match `[1]`, and `[{"x": true}]` does not match `[{"x": 1}]`; `12` matches `12.0`; a fenced block is parsed; `inf`, `nan` and a TOML date in `expected` are refused at load.
- **[ddtrace runner test]** With the real `ddtrace` `Experiment.run`, a cell with criteria, `regex` and `tool_calls` gives rows with the three labels. A criteria-free cell has no judge label and makes no judge call. A failed run gives `0.0` and `fail` for each deterministic label.
- **[Unit test]** `sync_dataset_records` makes no update and no push for an unchanged task, and for a task that only adds evaluators. A criteria-free task stores `{"criteria": []}`.
- **[Unit test]** The summary and the gate: the output for one judge label is the same text as on `main`; the row score is the lowest scored value; a row passes only when all scored labels pass; a missing scored label is an error; a `report_only` label changes nothing in the score, the errors or the gate; with `--min-score 0.8`, five runs, label `a` failing in run 1 and label `b` failing in run 2, the gate fails and its reason names `a` and `b`, each below `0.80` in 1 of 5 runs.
- **[CLI test]** `airedale --min-score 0.8` with a criteria-free task and a fake runner exits `0` when all checks pass in all runs, and `3` when one check fails in one run.
- **[CI]** `uv run ruff check .`, `uv run pyright` and `uv run pytest` pass on Linux. The Windows job (`test-windows (py3.13)`) passes, without new Windows-only steps.
- **[Docs review]** The README documents the schema, the defaults rule, the label rules, the score rule, the tool names of each engine and the `checks` field. `AGENTS.md` sections 2.1, 3, 5 and 7 and `examples/experiment.toml` match the code.

### Workspace and code checks pull request

- **[ddtrace runner test]** A command that writes a marker file runs after the capture and before the removal: the capture does not list the marker, the evaluator gets the exit code, and the workspace path does not exist after the task.
- **[Unit test]** A command that starts a child process and sleeps is stopped at its timeout: the result has `timed_out = true`, and the child process does not exist after the run. A cancellation during a command stops the group and re-raises the cancellation. The tests use `sys.executable -c ...`, so they run on Linux and on Windows.
- **[Unit test]** With provider credential names, a gateway key name and `DD_API_KEY` set in the parent environment, the command environment has none of them. With `allow = ["*", "DD_ENV"]`, `DD_ENV` goes through, because it is an exact entry.
- **[Unit test]** By default the output has no `stdout_tail` or `stderr_tail`. With `output_tail_bytes = 8`, each tail is the last 8 bytes, with leading and trailing white space kept. `stdout_bytes` and `stderr_bytes` are the exact counts, also for output larger than 64 KiB. A failed command on POSIX writes a 0600 private report and records `report = "written"`. A missing executable is an evaluator error with the fixed text.
- **[Unit test]** A `python` evaluator: `True`, `0.9`, `EvaluatorResult(value=True)` and `EvaluatorResult(value=0.9)` with no assessment each give a `float` value and an assessment from `pass_threshold`; an out-of-range value, an unknown assessment and a `MultiEvaluatorResult` are errors; with `output_data = None` the function is not called and the result is `0.0` and `fail`; an exception gives only the type and place; an import failure is a `ConfigError` with exit code `2` before LLM Observability starts; `--dry-run` does not import the file; `sys.path` does not change; the experiment `config` holds the `file` value as written.
- **[Docs review]** The README states the trust level of `command` and `python`, the time limit, the environment rules and that `output_tail_bytes` is raw.

## 7. Review requirements

- **Romain approves this design** before the plan, because it changes a public configuration schema, the meaning of the summary score and the gate with several evaluators, and it adds process execution and user code loading.
- **The Adversarial Reviewer challenges** the lowest-score rule, the `[defaults]` replace rule, the command environment and output boundary, the process cleanup on a timeout and a cancellation, and dataset compatibility.
- **Each pull request** gets the standard review. The issue is risky, so each pull request also gets the adversarial review. The second pull request needs Romain's approval of the security behavior in the README text before merge.
