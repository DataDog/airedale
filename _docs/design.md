# Command and Python deterministic evaluators

## 1. Problem statement

### Current behavior

All facts in this document are observed on `main` at `cda14845`, with `ddtrace` 4.17.3 (`pyproject.toml:22`, `uv.lock:310`), unless the text says "inferred". The `ddtrace` line numbers are in `ddtrace/llmobs/_experiment.py` of the installed 4.17.3 package.

- The approved design of the deterministic evaluators ([DataDog/airedale#37](https://github.com/DataDog/airedale/issues/37)) has two parts. The first part merged in [DataDog/airedale#94](https://github.com/DataDog/airedale/pull/94): `regex`, `json_match`, `tool_calls`, `latency`, criteria-free tasks, the summary and the `--min-score` gate. This document is the second part: `command` and `python`. It keeps the decisions of the approved design, and it gives each one its source on the current code.
- `type = "command"` and `type = "python"` give a `ConfigError` "unknown evaluator type" (`src/airedale/config/experiment.py:895-904`, tested at `tests/test_config_experiment.py:1364-1365`).
- The workspace is removed when the `async with workspace_manager.workspace(...)` block exits (`src/airedale/experiment.py:424-538`, `src/airedale/workdir.py:106-138`). `ddtrace` runs the evaluators of a row only after the task of that row returns (`_experiment.py:3079-3094`). So an evaluator cannot read the live workspace.
- The task output has a `checks` object only for a `latency` evaluator: `result.checks = {"run_ms": ...}` (`src/airedale/experiment.py:471-472`, `src/airedale/types.py:259-273`).
- The capture finishes its child processes before it returns: `GitCapture.capture` closes the patch worker in a `finally` (`src/airedale/workspace_capture.py:2045-2048`). `recorder.close()` then removes the private Git directory and closes the reader (`src/airedale/workspace_capture.py:2050-2058`, `src/airedale/experiment.py:533-538`).
- [DataDog/airedale#92](https://github.com/DataDog/airedale/pull/92) changed three things that this work uses:
  - `WindowsJob.attach` has a keyword `role` (default `"agent process"`). The value goes only into the four warning log lines that `attach` writes when a step fails (`src/airedale/windows_job.py:114-151`). The pi runner uses the default (`src/airedale/harness/pi.py:863`). The capture uses `role="workspace capture child"` (`src/airedale/workspace_capture.py:672`, `:1111`).
  - The capture patch worker gets only the names `WINDOWS_REQUIRED_NAMES` of the Airedale environment, on Windows only (`src/airedale/workspace_capture.py:631-634`, `:663`). Before, it got an empty environment (`git show 750676b -- src/airedale/workspace_capture.py`).
  - `tests/support/processes.py:14` adds `assert_reaped(pid)`.

### Impact

- A check on the result of the work (the tests pass in the workspace, the build works) is not possible in Airedale.
- A check that needs code (a value computed from the output, a rule on the captured files) needs the judge, which costs a call and can be wrong.

### Goals

- `command`: run an argv in the live workspace after a successful agent run, and score its exit code.
- `python`: score the task output with a function from a file that the configuration names.
- Keep the security boundary of the approved design: a filtered environment, no raw output by default, a private report, a stop of the whole process tree on every path, and no user code on `--dry-run`.
- Keep the behavior of configurations without these two types the same.

### Exclusions

- Moving the pi process helpers to a shared module. This design imports them, as the approved design decided.
- A tool-call guard before execution, and an OS sandbox: [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).
- Tool calls or the workspace diff for the judge: [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38).
- CPU and memory limits for commands, and a time limit for Python functions (approved design, "CPU and memory limits").

## 2. Proposed solution

### Overview

A task (or `[defaults]`) can list `command` and `python` entries next to the other evaluators. At load, Airedale checks each entry and makes a frozen configuration object. After a successful agent run, and after the workspace capture and its cleanup, the task body runs the `command` entries in the live workspace, one after the other. It puts one record for each command in `checks.commands` of the task output. Then the workspace is removed. The `CommandEvaluator` scores the record later, like the other evaluators. A `python` entry names a file and a function. `run_experiments` imports each file once, after the `--dry-run` return and before LLM Observability starts. The `PythonEvaluator` calls the function with a copy of the `ddtrace` evaluator context and normalizes its return value.

```mermaid
flowchart TD
    toml["experiment.toml: command and python entries"] --> load["load_experiment: check keys and limits, resolve the python file"]
    load --> dry{"--dry-run?"}
    dry -- yes --> matrix["print the matrix; no user code runs"]
    dry -- no --> import["load_python_functions: import each file once, check each function"]
    import --> llmobs["LLM Observability starts"]
    llmobs --> cell["_run_cell: one evaluator for each entry"]
    cell --> task["_task_body"]
    subgraph live["live workspace"]
        task --> agent["agent run"]
        agent --> capture["workspace capture, then capture cleanup"]
        capture --> commands["command runner: filtered environment, one command at a time, whole tree stopped"]
    end
    commands --> report["private report of a failed command (POSIX, mode 0600)"]
    commands --> output["task output: checks.commands records"]
    output --> evals["ddtrace evaluators: CommandEvaluator, PythonEvaluator, the others"]
    import --> evals
    evals --> rows["rows, summary, --min-score gate: no change"]
```

### Configuration

Keys of the two types. The common keys (`type`, `name`, `pass_threshold`, `report_only`) and the label rules do not change (`src/airedale/config/experiment.py:884-930`, `:350-370`). The default label is the type, so two entries of the same type need a `name` each.

| Type | Key | Rule |
|---|---|---|
| `command` | `run` | Required. A non-empty array of non-empty strings, without NUL characters. A string is refused. |
| `command` | `timeout_seconds` | Optional. A number (not a Boolean) in `(0, 3600]`. Default `300`. |
| `command` | `output_tail_bytes` | Optional. An integer (not a Boolean) in `[0, 16384]`. Default `0`. |
| `python` | `file` | Required. A non-empty string that ends with `.py`. A relative path is resolved against the directory of `experiment.toml`; an absolute path is used as it is. The resolved path must be an existing regular file at load. |
| `python` | `function` | Required. A Python identifier that is not a keyword (`str.isidentifier()` and not `keyword.iskeyword()`). |

- **NUL is refused at load.** Reason: `subprocess` raises `ValueError` for a NUL in an argument, so the error would come only at run time, in every row.
- **`.py` is required.** Reason: `importlib.util.spec_from_file_location` selects the loader by the file suffix and returns `None` for another suffix.
- **The path is checked at load, also on `--dry-run`.** Reason: a wrong path is a configuration error that a dry run must show. Only the import waits until after the `--dry-run` return.
- `_parse_evaluators` and `_parse_task` get a `config_dir` argument, because `_parse_task` has none today (`src/airedale/config/experiment.py:965`). The `[defaults]` check (`src/airedale/config/experiment.py:1036`) gets it too.
- The unknown-type error lists all six types.

**Contract of `CommandEvaluatorConfig`** (add, `src/airedale/config/experiment.py`):

1. Shape: `@dataclass(frozen=True, kw_only=True) class CommandEvaluatorConfig(EvaluatorConfig)` with `run: tuple[str, ...]`, `timeout_seconds: float = 300.0`, `output_tail_bytes: int = 0`. `to_safe_dict()` returns the common keys plus `run` (a list, as written), `timeout_seconds` and `output_tail_bytes`.
2. Limits: as in the table. An integer `timeout_seconds` becomes a `float`. `nan` and `inf` are refused by the range check. The argv length has no limit at load: a list that the OS refuses gives `start_failed` at run time.
3. Errors: `ConfigError` with the existing prefix, for example `Task 't1' evaluator 2 ('tests'): timeout_seconds must be a number in (0, 3600]`. Nothing is loaded.
4. Memory and size: the argv strings of the configuration. Released with the configuration.
5. Concurrency: frozen and immutable. Many cells read it at the same time.

**Contract of `PythonEvaluatorConfig`** (add, `src/airedale/config/experiment.py`):

1. Shape: `@dataclass(frozen=True, kw_only=True) class PythonEvaluatorConfig(EvaluatorConfig)` with `file: str` (as written), `path: Path` (resolved, absolute) and `function: str`. `to_safe_dict()` returns the common keys plus `file` and `function`, never `path`. Reason: the resolved path can show the home directory of the operator (approved design, "Experiment configuration").
2. Limits: as in the table. An empty `file`, a directory, a missing file or another suffix is refused.
3. Errors: `ConfigError` with the existing prefix. Nothing is loaded.
4. Memory and size: three short values. Released with the configuration.
5. Concurrency: frozen and immutable.

### Order in the task body

```mermaid
sequenceDiagram
    participant Task as _task_body
    participant Work as workspace
    participant Agent as agent runner
    participant Cap as workspace capture
    participant Run as command runner
    participant Eval as ddtrace evaluators
    Task->>Work: fresh workspace, setup steps
    Task->>Agent: run (the run timeout covers only this)
    Agent-->>Task: result
    Task->>Cap: capture, then recorder.close()
    Note over Task: a failed or timed-out run raises here: no command runs
    Task->>Run: command_environment(), once
    loop each command entry, in configuration order
        Task->>Run: start argv in the workspace
        Run->>Run: wait, stop the whole tree, reap, count bytes
        Run-->>Task: one record
    end
    Task->>Work: remove the workspace
    Task-->>Eval: output with checks.commands
```

- **The commands run after `recorder.close()`**, still inside `async with workspace_manager.workspace(...)`: after the `try`/`finally` block that ends at `src/airedale/experiment.py:538`. Reasons: the capture records only what the agent changed (approved design); the capture children are already stopped (`src/airedale/workspace_capture.py:2045-2048`); the private Git directory, which holds a copy of the workspace bytes, is removed before user commands run; and on Windows the capture reader keeps directory handles open until `close` (`src/airedale/workspace_reader.py:489`), which can block the delete of a directory by a command (inferred from the Windows rule that an open handle keeps a directory from being removed).
- **The commands run only after a successful agent run.** The task raises the run error before them, at `src/airedale/experiment.py:531-532`, as today. Reason (approved design): the row is an error in all cases, and a half-done workspace can make a command hang.
- **A capture error does not stop the commands**, because a capture failure never replaces the run outcome (`AGENTS.md`, section 5).
- **`checks` merge.** The task body sets `result.checks = {**(result.checks or {}), "commands": records}` only when the task has at least one `command` entry. Reason: `run_ms` stays when a `latency` entry is also there, and configurations without commands keep their output keys (`tests/test_experiment_capture.py:107-111`).

### Command runner

`src/airedale/workspace_checks.py` (add) holds the runner. For each command:

1. **Program lookup.** POSIX: Python looks up `run[0]` in the `PATH` of the child environment (`os.get_exec_path(env)`, CPython 3.12 `subprocess.py:1882`). Windows: `_resolve_windows_program(run[0], env, cwd)` (`src/airedale/harness/pi.py:1134`), because Windows looks in the `PATH` of the parent. `None` gives `not_found`.
2. **Start.** `asyncio.create_subprocess_exec(*argv, cwd=<workspace>, env=<filtered>, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, start_new_session=not windows)`. `FileNotFoundError` gives `not_found`, `PermissionError` gives `permission_denied`, another `OSError` or a `ValueError` gives `start_failed`. No shell (approved design).
3. **Windows Job.** On Windows, right after the start: `job = WindowsJob.attach(process.pid, role="command check process")`. Reason: the role text goes only into the warning that `attach` writes when it cannot make or assign the job (`src/airedale/windows_job.py:124-150`). With the default, the warning would say "agent process" and send the operator to the wrong process. The text is fixed, not the label: the two existing roles are fixed texts, and the progress line next to it names the label. When `attach` returns `None`, the stop uses the `taskkill` fallback of `_stop_process_tree_windows` (`src/airedale/harness/pi.py:1331`). On POSIX, `attach` is not called.
4. **Read.** Two tasks read stdout and stderr in chunks of at most 65,536 bytes into two counting tails.
5. **Wait.** `asyncio.wait({_wait_for_exit(process)}, timeout=timeout_seconds)`. `_wait_for_exit` (`src/airedale/harness/pi.py:940`) reads `returncode` and does not wait for the pipes, which a child can keep open. When the command exits in time, the readers get at most `COMMAND_PIPE_GRACE_SECONDS` (5 seconds) more to reach the end of the pipes, as the pi runner does (`src/airedale/harness/pi.py:885-889`).
6. **Stop and reap, on every path.** In a `finally`, `_finish_cleanup` (`src/airedale/harness/pi.py:921`) runs to the end, also when the caller is cancelled: `_stop_process_group(process, job)` (`src/airedale/harness/pi.py:1300`: SIGTERM to the group, a 5-second grace, SIGKILL; on Windows the job or `taskkill`), then at most `COMMAND_DRAIN_SECONDS` (2 seconds) for the readers, then the readers are cancelled, then `job.close()`. Reason: these helpers already handle a child that keeps a pipe open, a second cancellation, and Windows. The stop also runs after a normal exit, because a background child can still run.
7. **Record and report.** Then the runner makes the record and, for a failed command, the private report.

The total time of one command is at most `timeout_seconds + 12` seconds, plus the time to write the report: 5 seconds of SIGTERM grace and 5 seconds of SIGKILL wait (or of the `taskkill` path) in `_stop_process_group`, and 2 seconds of drain. After a normal exit the bound is the exit time plus 7 seconds. This is below `CELL_CLEANUP_GRACE_SECONDS` (30 seconds, `src/airedale/experiment.py:125`), so a first Ctrl+C stops a command without the "did not stop" warning.

**Contract of `run_command_checks`** (add):

1. Signature: `async def run_command_checks(entries: Sequence[CommandEvaluatorConfig], *, cwd: Path, env: Mapping[str, str], cell: str, progress: ProgressCallback | None) -> dict[str, dict[str, Any]]`. `cell` is `"<model> / <scenario> / <task>"`. The result maps each label to its record, in configuration order.
2. Limits: an empty `entries` returns `{}` and starts nothing. Each command runs to its own `timeout_seconds`. The bound of the total time is the sum of the bounds of the commands.
3. Errors: the function does not raise an `Exception`. A start failure gives a record with `error` set. Any other `Exception` of the runner for one command gives `error = "internal_error"` for that label (after the stop and the reap), a warning `Command check <label> failed inside Airedale (<exception_summary>)`, and the next command still runs. A `CancelledError` (or another `BaseException`) is raised again after the stop and the reap of the current command; the later commands do not run, no record is returned and no report is written.
4. Memory and size: for the running command, two tails of at most 65,536 bytes each, plus two `asyncio` stream buffers. A stream buffer pauses the pipe above 2 × 64 KiB and gets at most 256 KiB in one read (CPython 3.12 `asyncio/streams.py:23`, `:510`, `asyncio/unix_events.py:462`, `asyncio/proactor_events.py:462`), so it holds at most 384 KiB. So at most about 900 KiB for each running command. The function releases its processes, pipes, tasks and job handle before it returns or raises. The records are small dictionaries that the task output keeps.
5. Concurrency: commands of one call run one after the other, so each one sees the files of the earlier ones. Calls from different cells run at the same time (at most `--jobs`), and share no state.

**Contract of the record `checks.commands.<label>`** (add, a fixed output format):

1. Shape: a JSON object with always these keys: `exit_code` (integer, or `null` when `error` is set), `timed_out` (Boolean), `duration_ms` (number, from the start to the moment Airedale sees the exit; for a timeout, the exit after the stop), `stdout_bytes` and `stderr_bytes` (integers: all bytes read), `report` (`"written"`, `"not_written"` or `"none"`). Also `error` (`"not_found"`, `"permission_denied"`, `"start_failed"` or `"internal_error"`) only when the command did not give an exit code. Also `stdout_tail` and `stderr_tail` (strings) only when `output_tail_bytes > 0`: the last N bytes of each stream, decoded as `UTF-8` with replacement characters, white space kept, an empty string when nothing was read. The approved design says "no exit code" for a start failure; `null` gives the record one shape for `python` functions.
2. Limits: on a timeout, `exit_code` is the code after the stop (a negative signal number on POSIX, `1` on Windows after `TerminateJobObject`, `src/airedale/windows_job.py:35`). A tail can start with a replacement character when the cut is inside a multi-byte character.
3. Errors: none; the record is data.
4. Memory and size: less than 300 bytes without tails; with tails, at most 2 × 16,384 more characters.
5. Concurrency: built and read by one task body; the evaluators read a copy that `ddtrace` holds.

**Contract of the counting tail** (add, internal class `_CountingTail` in `src/airedale/workspace_checks.py`):

1. Shape: `_CountingTail(limit: int = 65536)` with `append(chunk: bytes) -> None`, `total: int` and `tail(n: int) -> bytes`.
2. Limits: keeps the last `limit` bytes; `total` counts every byte (a Python integer, no overflow). `tail(n)` with `n > limit` returns at most `limit` bytes; `tail(0)` returns `b""`. It does not strip the text. Reason: the pi `_TailBuffer` keeps no count and strips white space (`src/airedale/harness/pi.py:1273-1297`).
3. Errors: none.
4. Memory and size: at most `limit` bytes plus one chunk while it appends. Released with the record.
5. Concurrency: one reader task writes it; read only after the reader stops.

**Contract of the private report `command-check-<time>-<id>.log`** (add, a file format):

1. Shape: created through `open_private_report` (`src/airedale/private_report.py:32`), name `command-check-<UTC %Y%m%dT%H%M%SZ>-<16 hex>.log`, mode 0600. Text header lines: `Raw output of a failed command check. It can hold credentials: keep this file private.`, `cell: <cell>`, `label: <label>`, `run: <argv as JSON>`, `exit code: <n or none>`, `timed out: yes|no`, `stdout: <n> bytes, last <k> kept`, `stderr: <n> bytes, last <k> kept`. Then `== stdout ==`, the raw kept bytes, `== stderr ==`, the raw kept bytes. Reason for raw bytes: the file is private and local, and an exact copy helps to find the failure.
2. Limits: written only when the record is not a pass (an exit code other than `0`, a timeout, or `internal_error`) and at least one stream has bytes; else `report = "none"`. Reason: a file with no output has nothing to say, the same rule as the other reports (`README.md:96-97`). Not written on a cancellation, as a cancellation writes no report today (`README.md:97`). At most 2 × 65,536 bytes plus the header.
3. Errors: any `Exception` while writing (Windows has no `dir_fd`, a refused directory) gives `report = "not_written"` and the fixed warning `Command check report could not be written`. Success logs `Command check report written to <path>` at info level, as the capture report does (`src/airedale/workspace_capture.py:70`). The path never goes to the task output or a span.
4. Memory and size: the file stays; Airedale does not delete it (`README.md:98`).
5. Concurrency: a unique name with `O_EXCL`, so concurrent cells never share a file.

**Contract of the progress line** (add, a fixed output format):

1. Shape: one line for each command, through the progress callback of the cell: `command check <label> exited with <code>: <cell>`, `command check <label> timed out after <T>s: <cell>`, `command check <label> could not start (<reason>): <cell>`, or `command check <label> failed inside Airedale: <cell>`.
2. Limits: it holds only configuration names, a number and a reason from the fixed list. Never output, never an exception message.
3. Errors: a progress callback error goes up as today for the other progress lines of the task body.
4. Memory and size: one short string.
5. Concurrency: the progress reporter already takes lines from concurrent cells (`src/airedale/progress.py`).

### Command environment and the Windows names of DataDog/airedale#92

The command environment comes from `agent_env.resolve` (`src/airedale/agent_env.py:143-179`), as the approved design decided. The Windows names that [DataDog/airedale#92](https://github.com/DataDog/airedale/pull/92) keeps for the patch worker have no interaction with it. Evidence:

- The patch worker environment is a new dictionary that `patch_worker_environment` builds from `os.environ` for one child (`src/airedale/workspace_capture.py:631-634`, `:663`). It does not change `os.environ` and does not call `resolve`. #92 does not change `src/airedale/agent_env.py` (`git show --stat 750676b`). It only reads `WINDOWS_REQUIRED_NAMES` from it. `src/airedale/nt_files.py` and `src/airedale/nt_storage.py` read no environment variable (`grep -nE "environ|getenv"` on both files gives no result).
- The patch worker stops inside `capture()` (`src/airedale/workspace_capture.py:2045-2048`), before the first command starts. So the two children never run at the same time.
- `resolve` already keeps the same five names on Windows before the `allow` and `deny` rules: `inherited` returns `True` for `WINDOWS_REQUIRED_NAMES` when the name is not in the fixed removals (`src/airedale/agent_env.py:98-103`, `README.md:334`). So a command check with `deny = ["*"]` still gets `SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`, `COMSPEC` and `PATHEXT`, which Windows programs need to start.

Decision: reuse `resolve` without a change, and do not use `patch_worker_environment` for commands. Reason: a command needs the tool environment of the scenario (`PATH`, `HOME`, `TEMP`), not only the five system names.

**Contract of `command_environment`** (add, `src/airedale/workspace_checks.py`):

1. Signature: `def command_environment(policy: EnvConfig, *, provider: str, gateway: GatewayConfig | None, parent: Mapping[str, str] | None = None, windows: bool | None = None) -> dict[str, str]`. It returns `resolve(parent or os.environ, provider=provider, gateway_credential=True, gateway_names=<every api_key_env of the gateway>, pi=True, allow=policy.allow, deny=policy.deny, set_values=policy.set, windows=windows).env`, with no `runner_values`.
2. Limits: with `gateway_credential=True`, every provider credential is removed whatever `provider` is (`src/airedale/agent_env.py:121-123`); the task body passes the provider of the cell. `pi=True` removes the pi session names. Names that start with `DD_`, `DATADOG_` or `_DD_` pass only by an exact `allow` entry (`src/airedale/agent_env.py:106-107`). On Windows the names are upper case, as for the agent CLIs.
3. Errors: `ValueError` when a `set` name is a gateway key name. `run_experiments` already refuses this with a `ConfigError` before any cell starts (`src/airedale/experiment.py:234-241`). The task body maps an error of this call to `internal_error` for every command of the task.
4. Memory and size: one copy of the environment, for the time of the commands of one task body.
5. Concurrency: reads `os.environ` once and changes nothing, so cells can call it at the same time.

- **No launcher.** Claude and Codex need the launcher because their SDKs add variables after Airedale builds the environment (`README.md:336`). Airedale starts the command itself, so the dictionary that it passes is the final environment.
- **Invariant (inferred from the rules above):** the command environment is never larger than the agent CLI environment of the same scenario. It has the same parent, the same `allow`, `deny` and `set`, more fixed removals (all credentials, all gateway key names, the pi session names), and no runner value (no gateway token, no `CODEX_HOME`, no `PI_CODING_AGENT_DIR`).

### Command evaluator

**Contract of `CommandEvaluator`** (add, `src/airedale/scoring/deterministic.py`):

1. Signature: `class CommandEvaluator(_Evaluator)`, `CommandEvaluator(config: CommandEvaluatorConfig)`, synchronous `evaluate(context: EvaluatorContext) -> EvaluatorResult`, which `ddtrace` runs in a thread (`_experiment.py:2946-2963`).
2. Limits: it reads `output["checks"]["commands"][<label>]`. `timed_out = true` gives `0.0` with the reasoning `The command timed out.`, also when the exit code is `0`. Reason: a command that catches SIGTERM and exits `0` must not pass. Else exit code `0` gives `1.0`, another exit code gives `0.0`, with the reasoning `The command exited with code <n>.`. The metadata holds `exit_code`, `timed_out`, `duration_ms`, `stdout_bytes`, `stderr_bytes` and `report`, never a tail. `output_data = None` gives `0.0` and `fail` through `_Evaluator` (`src/airedale/scoring/deterministic.py:32-39`).
3. Errors: `DeterministicEvaluatorError` with a fixed text, so the row is an error: `command could not start (<reason>)` for `not_found`, `permission_denied` and `start_failed`; `command check failed inside Airedale` for `internal_error`; `checks.commands entry is missing or invalid` for a missing record, a wrong type or an `error` value outside the list.
4. Memory and size: no state, no copy.
5. Concurrency: no state between calls, so `ddtrace` can call it from several threads at the same time.

### Python evaluator

**Loading.** After the `--dry-run` return, after `check_scenario_for_pi` (`src/airedale/experiment.py:266-267`) and before `enable_llmobs` (`src/airedale/experiment.py:300`), `run_experiments` calls `load_python_functions(selected_tasks)`. It imports each resolved file once with `importlib.util.spec_from_file_location` and `module_from_spec`, under the private module name `_airedale_python_check_<first 16 hex digits of the SHA-256 of the resolved path>`. The module is put in `sys.modules` before `exec_module`, and removed when the import fails. It does not change `sys.path`.

- **Register in `sys.modules`.** Reason: a probe on 2026-12-21 (Python 3.11, 3.12, 3.13 and 3.14) showed that a module with `from __future__ import annotations` and a `@dataclass` with a `ClassVar` field fails with `AttributeError: 'NoneType' object has no attribute '__dict__'` when it is not in `sys.modules`, and loads when it is. `sys.path` was the same after both imports.
- **A private, hashed name.** Reason: a name from the file stem (`json.py`, `tests.py`) could replace a real module in `sys.modules`.
- **One import for each call of `run_experiments`.** A second call imports again and replaces the module. Reason: a test or a caller that edits the file gets the new code.
- **Check the function at load.** `getattr(module, function)` must exist and be callable, and `inspect.signature(fn).bind(None)` must succeed when Python can read a signature. Reason: a function that does not take one argument fails at load with exit code `2`, not as an error in every row.
- A file next to `experiment.toml` cannot import its sibling files, because `sys.path` does not change (approved design, "Python evaluator boundary"). The README says so.

**Call.** The function gets one argument: a new `EvaluatorContext` with `copy.deepcopy` of `input_data`, `output_data`, `expected_output` and `metadata`, and the same `span_id` and `trace_id`. Reason: `ddtrace` gives the same `output_data` object to all evaluators of a row (`_experiment.py:2907`, `:2926-2970`), and runs them at the same time (`_experiment.py:3019`). A function that changes the object would change what the other evaluators and the summary rows see. A coroutine function (`inspect.iscoroutinefunction`, read at load) is awaited on the event loop. Another callable runs in `asyncio.to_thread`. When a callable that is not a coroutine function returns an awaitable, the wrapper closes it (when it is a coroutine) and raises `python evaluator returned an unsupported value (value)`. Reason: one clear rule; `async def` is the documented form.

**Return value.** The rules of the approved design, plus checks of the other fields. The approved design keeps `reasoning`, `metadata` and `tags`. This design also checks them. Reason: `ddtrace` posts the metrics of a row in one request (`_experiment.py:3096-3108`, `jobs=1` at `src/airedale/experiment.py:637`); `json.dumps` of the body (`ddtrace/llmobs/_writer.py:478`) or a refused request (`ddtrace/llmobs/_writer.py:1055-1058`) raises, the error is logged at debug level only, and the batch is kept and sent again with the next rows (`_experiment.py:3105-3108`, `:3132-3142`). So one value that is not JSON would lose the metrics of all later rows of the cell, the judge included, without a visible error.

- A Boolean gives `1.0` or `0.0`. A finite `int` or `float` in `[0, 1]` (not a Boolean) gives `float(value)`. An `EvaluatorResult` gets the same rule for its `value`.
- `assessment` `pass` or `fail` is kept. `None` (and a bare value) gets `pass` when the value is at or above `pass_threshold`, else `fail`.
- `reasoning` must be a `str` or `None`. `metadata` must be a `dict` or `None` whose `json.dumps(..., allow_nan=False)` succeeds. `tags` must be a `dict` of `str` to `str` or `None` (`ddtrace` types them as `dict[str, str]`, `_experiment.py:2363`). Each of `reasoning`, the JSON text of `metadata` and the JSON text of `tags` has at most 65,536 characters. Reason for the limit: a too-large request fails in the same silent way; 64 KiB is far above what the built-in evaluators send and far below the 5 MB batches of `ddtrace` (`_experiment.py:1678`), and a larger value fails visibly on its own label.
- The wrapper sets the tag `evaluator_type = "python"`.
- Any other value raises `PythonEvaluatorError("python evaluator returned an unsupported value (<part>)")`, where `<part>` is `value`, `assessment`, `reasoning`, `metadata` or `tags`. This includes a number out of range or not finite, a string, `None`, and a `MultiEvaluatorResult`. Reason for `<part>`: the user knows what to fix, with no raw value in the text.

**Errors.** An `Exception` of the function becomes `PythonEvaluatorError(exception_summary(error))`, for example `ValueError at count.py:12`, through `safe_error` (`src/airedale/safe_log.py:94`), raised outside the `except` block, as `RubricEvaluator` does (`src/airedale/scoring/rubric.py:130-145`). So it has no `__cause__` and no `__context__`, and keeps the frames for `error.stack` (`_experiment.py:2434-2444`). A `CancelledError`, `KeyboardInterrupt` or `SystemExit` stays the same object (`safe_error` rules).

**Contract of `load_python_functions`** (add, `src/airedale/scoring/deterministic.py`):

1. Signature: `def load_python_functions(tasks: Sequence[TaskConfig]) -> dict[tuple[Path, str], PythonFunction]` (`PythonFunction`: contract below). The key is `(config.path, config.function)`.
2. Limits: tasks without `python` entries give `{}` and import nothing. Each resolved path is imported once for each call, whatever the number of entries.
3. Errors: `ConfigError` (CLI exit code `2`, `src/airedale/cli.py:192-194`) with these fixed texts and the existing prefix: `cannot load '<file as written>' (<exception_summary>)`, plus `, line <n>` from `SyntaxError.lineno` for a `SyntaxError`; `'<file>' has no callable '<function>'`; `'<function>' must take one argument (the evaluator context)`. The exception message never goes into the text. Reason: the CLI prints the text, and logs go to terminals and CI (`src/airedale/safe_log.py:1-11`). Modules that loaded before the failure stay in `sys.modules`; the failed one is removed.
4. Memory and size: the imported modules stay in `sys.modules` for the life of the process, as any import. A later call replaces them.
5. Concurrency: called once, on the event-loop thread, before any cell starts. Not safe to call from two threads at the same time.

**Contract of `PythonEvaluator` and `PythonEvaluatorError`** (add, `src/airedale/scoring/deterministic.py`):

1. Signature: `class PythonEvaluatorError(RuntimeError)`. `class PythonEvaluator(BaseAsyncEvaluator)` (`_experiment.py:602`), `PythonEvaluator(config: PythonEvaluatorConfig, function: PythonFunction)`, `async def evaluate(context: EvaluatorContext) -> EvaluatorResult`, which `ddtrace` awaits directly (`_experiment.py:2924-2938`).
2. Limits: `context.output_data is None` returns `0.0`, `fail` and the reasoning `The run failed: there is no output to check.` without a call. Return rules and size limits above.
3. Errors: `PythonEvaluatorError` with a fixed text, as above. The evaluator keeps no state, so the next row is not affected.
4. Memory and size: one deep copy of the context for each call, released after the call. A sync function holds one thread of the default executor while it runs.
5. Concurrency: the same function can run at the same time in several cells (`--jobs`): a sync function in several threads, an async one in several tasks. The README says that the function must allow this.

**Contract of `PythonFunction`** (add, `src/airedale/scoring/deterministic.py`):

1. Shape: `@dataclass(frozen=True) class PythonFunction` with `call: Callable[[EvaluatorContext], Any]` and `is_async: bool` (the result of `inspect.iscoroutinefunction(call)` at load).
2. Limits: made only by `load_python_functions`, after the checks of the function.
3. Errors: none.
4. Memory and size: a reference to the function; its module stays in `sys.modules`.
5. Concurrency: immutable; many cells use it at the same time.

**Contract of `build_evaluator`** (change, `src/airedale/scoring/deterministic.py:204`):

1. Signature: `def build_evaluator(config: EvaluatorConfig, *, functions: Mapping[tuple[Path, str], PythonFunction] | None = None) -> BaseEvaluator | BaseAsyncEvaluator`. A `CommandEvaluatorConfig` gives a `CommandEvaluator`. A `PythonEvaluatorConfig` gives a `PythonEvaluator` with `functions[(config.path, config.function)]`. Other types do not change.
2. Limits: `functions` is `None` or a mapping from `load_python_functions`. It is not read for the other types.
3. Errors: a missing key raises `ValueError("python evaluator function was not loaded")`, a defect of Airedale. An unknown configuration type raises `ValueError` as today.
4. Memory and size: one evaluator object for each entry and each cell, as today.
5. Concurrency: no state; safe from any task.

**Contract of `_run_cell`** (change, `src/airedale/experiment.py:389`):

1. Signature: one new keyword `python_functions: Mapping[tuple[Path, str], PythonFunction] | None = None`, which `run_experiments` passes and which goes to `build_evaluator`. No other change of signature.
2. Limits: `None` is valid for a task without `python` entries. The `run_cell` test fixture (`tests/conftest.py:425-465`) passes it when a test needs it.
3. Errors: the `ValueError` of `build_evaluator` for a function that was not loaded, before the experiment starts.
4. Memory and size: the mapping is shared, not copied.
5. Concurrency: read-only, shared by all cells.

### Experiment record, dry run, summary and gate

- `config["evaluators"]` gets `to_safe_dict()` of each entry (`src/airedale/experiment.py:625`): `run` as written, like the command of a scenario MCP server, and `file` as written.
- `--dry-run` lists the labels (`src/airedale/experiment.py:761-762`) and imports no file.
- The summary, the gate and the dataset do not change. Both new evaluators return a `float` in `[0, 1]` with `pass` or `fail`, which the current row rules read (`src/airedale/summary.py`, `src/airedale/score_gate.py`).

### Documentation and the security text

The README text about these points needs Romain's approval before the merge (see "Review requirements"):

1. `command` runs `run` as the same OS user, without a sandbox, in the workspace that the agent changed. Files that the agent wrote (a test file, `conftest.py`, a build script) can run as part of the command. This is the trust level of the agent's own commands.
2. The command environment: the scenario `env` rules, then every provider credential, every gateway `api_key_env` name and the pi session names are removed; Datadog names pass only by an exact `allow` entry; on Windows the five system names pass; Airedale adds no value (no gateway token, no `CODEX_HOME`). Other secrets of the parent environment still pass under `allow = ["*"]`. A new row in the "Agent environment" boundary table (`README.md:340-351`) says this.
3. The command can read every file that the user can read, for example `~/.codex/auth.json`, the pi `auth.json`, and the copy of the Codex `auth.json` in the workspace.
4. By default only the exit code, `timed_out`, the duration, the byte counts and the report status leave the machine. `output_tail_bytes` sends the last N bytes of stdout and stderr to LLM Observability, with no change and no redaction.
5. A failed or timed-out command with output writes `command-check-<time>-<id>.log` (mode 0600) on POSIX. Windows writes no file, and the record says `not_written`.
6. The time limit, the stop of the whole tree, and its limits: a POSIX child that leaves the group (`setsid`), a Windows child started before the job assignment, and the `taskkill` fallback that cannot find the children of a command that already exited.
7. `python` runs in the Airedale process with its full environment (Datadog and provider keys) and can read and change everything that Airedale can. It is imported once before LLM Observability starts, never on `--dry-run`. It cannot import its sibling files. A sync function that hangs keeps a thread: Ctrl+C cancels the cell, but at exit `asyncio.run` waits for the thread (with no limit on Python 3.11, up to 300 seconds on 3.12 and later; probe on 2026-12-21 of `asyncio.runners.Runner.close`); a second Ctrl+C force-quits.

Other documentation: the "Deterministic evaluators" section and its table (`README.md:472-525`), the private report section (`README.md:67-113`), the Windows section (`README.md:114-129`), `AGENTS.md` sections 2.1, 3, 5 and 7, and `examples/experiment.toml`.

### Components

- **Add** `src/airedale/workspace_checks.py`: `run_command_checks`, `command_environment`, `_CountingTail`, the report writer, `COMMAND_JOB_ROLE = "command check process"`, `COMMAND_PIPE_GRACE_SECONDS = 5.0`, `COMMAND_DRAIN_SECONDS = 2.0`.
- **Change** `src/airedale/config/experiment.py`: the two configuration types, their checks, `config_dir` for the evaluator parser.
- **Change** `src/airedale/scoring/deterministic.py`: `CommandEvaluator`, `PythonEvaluator`, `PythonEvaluatorError`, `PythonFunction`, `load_python_functions`, `build_evaluator`.
- **Change** `src/airedale/experiment.py`: the import call in `run_experiments`, `python_functions` for `_run_cell`, the commands in `_task_body`.
- **Reuse** `agent_env.resolve`, `WindowsJob.attach` (with `role`), `_wait_for_exit`, `_finish_cleanup`, `_stop_process_group`, `_resolve_windows_program`, `open_private_report`, `safe_error`, `exception_summary`, `tests/support/processes.py:14` `assert_reaped`.
- **Add** `assert_gone` to `tests/support/processes.py`. Reason: `assert_reaped` on POSIX only calls `os.waitpid(pid, WNOHANG)` and expects `ChildProcessError` (`tests/support/processes.py:15-18`). A probe on 2026-12-21 (macOS) showed that this error also comes for a live grandchild, because it is not a child of the test process. So `assert_reaped` proves the reap of the command, not the stop of its children. `os.kill(pid, 0)` showed the grandchild alive, and `ProcessLookupError` after the group stop.
- **Change** `README.md`, `AGENTS.md`, `examples/experiment.toml`, and the tests that expect `command` and `python` to be unknown types (`tests/test_config_experiment.py:1364-1365`).

**Contract of `assert_gone`** (add, test support):

1. Signature: `def assert_gone(pid: int, *, within: float = 5.0) -> None`.
2. Limits: POSIX: polls `os.kill(pid, 0)` every 0.05 seconds until `ProcessLookupError` (or `PermissionError`: the PID now belongs to another user), and fails the test after `within` seconds. Windows: calls `assert_reaped(pid)`, which opens the process and waits for its exit (`tests/support/processes.py:20-40`).
3. Errors: `pytest.fail` with the PID when the process still runs.
4. Memory and size: none; on Windows one handle, closed by `assert_reaped`.
5. Concurrency: read-only; safe in parallel tests.

## 3. Edge cases and invariants

### Invariants

- A configuration without `command` or `python` entries gives the same output keys, experiment `config`, dry-run text, summary and gate as `main`.
- A command runs only after a successful agent run, while the workspace exists, after the capture and the capture cleanup.
- Before `run_command_checks` returns or raises, each command process is reaped, its group (POSIX) or job (Windows) is stopped, and its pipes, tasks and job handle are released.
- The command environment never has a provider credential, a gateway key name, a gateway token, a pi session name, or a Datadog name that an exact `allow` entry does not name. It is never larger than the agent CLI environment of the same scenario.
- Without `output_tail_bytes`, no raw command output goes into the task output, an evaluator result, an error, a log line or a progress line.
- `timed_out = true` always gives `0.0`.
- No user Python code runs on `--dry-run`, or before the configuration load is complete. `sys.path` never changes.
- The `PythonEvaluator` returns a `float` in `[0, 1]` with `pass` or `fail` and JSON values within the size limits, or raises `PythonEvaluatorError` with a fixed text.

### Edge cases

- **A command that prints gigabytes:** read to the end; at most 64 KiB of each stream stay in memory; the counts are exact.
- **A background child that keeps a pipe open after the command exits:** the readers wait at most 5 seconds, then the group is stopped, then at most 2 more seconds. If a child escaped the group and still holds the pipe, the readers are cancelled and the counts hold the bytes read until then. The pi runner has the same limit.
- **A child that calls `setsid` (POSIX):** not stopped. Same limit as pi.
- **Windows:** the job stops the tree, also after the command exits. A child started between the spawn and `AssignProcessToJobObject` is not in the job (`src/airedale/windows_job.py:9-15`); a command needs milliseconds to start a child, so this window is small (inferred). When `attach` fails, `taskkill /T` finds only the children of a command that still runs.
- **A `.cmd` or `.bat` program on Windows:** Windows runs it through `cmd.exe`, which reads `&`, `|` and `%` in the arguments. The configuration is trusted, so the README states this limit.
- **A command that ignores SIGTERM:** SIGKILL after 5 seconds.
- **A command that catches SIGTERM and exits `0` after its timeout:** `timed_out = true`, score `0.0`.
- **A command that edits the workspace:** later commands see the edit. The capture does not, because it ran before.
- **`deny = ["PATH"]` on POSIX:** Python uses `os.defpath` for the lookup (`os.get_exec_path`).
- **A relative program with a separator (`./check.sh`):** resolved against the workspace on both platforms.
- **A cancellation (Ctrl+C) during a command:** the tree is stopped and reaped, then the cancellation continues and the workspace is removed. A second cancellation during the stop is raised after the stop (`_finish_cleanup`).
- **`--fail-fast`:** a failed command (`0.0`) is not an error. A start failure or a `python` error is an evaluator error and stops the matrix, also for a `report_only` entry (approved design).
- **The same Python file in two entries or two tasks:** imported once. A `report_only` `python` entry is imported too.
- **A Python file changed between the load and the import:** the import result is used; a failure is a `ConfigError`.
- **A function that calls `sys.exit()`:** `SystemExit` is not wrapped and stops Airedale, as any trusted code can.
- **A function error stack:** `error.stack` holds the frames of the user file, with its absolute path. The stacks of other Airedale errors already hold absolute paths of the installed package.
- **Bytecode:** the import can write `__pycache__` next to the user file, as any Python import does.

## 4. Alternatives considered

- **`WindowsJob.attach(process.pid)` with the default role.** Rejected: the warning would say "agent process" for a command check.
- **A role with the label (`command check '<label>'`).** Rejected: the two existing roles are fixed texts, and the progress line already names the label.
- **`patch_worker_environment` for commands.** Rejected: it keeps only five Windows names, and most commands need `PATH`, `HOME` and `TEMP`.
- **The resolved environment of the agent runner for commands.** Rejected: it holds runner values (a gateway token, `CODEX_HOME`, `PI_CODING_AGENT_DIR`) and, without a gateway credential, the credential of the evaluated provider.
- **The agent environment launcher for commands.** Rejected: it exists for variables that the SDKs add; Airedale starts the command itself.
- **Commands before `recorder.close()`.** Rejected: the private Git directory would live longer, and on Windows the open reader handles could block a command.
- **`exit_code = null` on a timeout.** Rejected: the real code after the stop is more information, and `timed_out` decides the score.
- **A report on a cancellation.** Rejected: a cancellation writes no report today, and it would add time to the stop.
- **Decoded text in the private report.** Rejected: raw bytes are exact, and the file is private.
- **No `sys.modules` registration.** Rejected: modules with dataclasses and postponed annotations fail (probe above).
- **A module name from the file stem.** Rejected: it can replace a real module.
- **Keep `metadata`, `tags` and `reasoning` without checks.** Rejected: one value that is not JSON loses the metrics of the later rows without a visible error.
- **Convert a value that is not JSON with `str()`.** Rejected: it hides a defect of the user function and gives a surprising shape.
- **Await an awaitable that a sync callable returns.** Rejected: two rules for one case; `async def` is clear.
- **`assert_reaped` alone for the children of a command.** Rejected: it passes for a live grandchild on POSIX (probe above).
- **The pi `_cleanup_process` for commands.** Rejected: it drains only stderr, and a command has two pipes to drain.
- **A `python` time limit.** Rejected: a thread cannot be stopped in Python, so a limit would only stop the wait, not the work; the approved design keeps the function trusted.

## 5. Assumptions and risks

### Assumptions

- **The `asyncio` child watcher reaps the command when it exits** on Linux, macOS and Windows, so `assert_reaped(command_pid)` passes after the runner returns (inferred from the capture tests that pass on all three CI jobs, `tests/test_workspace_capture.py:3170-3214`). Check: the timeout and cancellation tests. If false, the runner must wait on the process after the stop; the design does not change.
- **The Windows job and the `taskkill` fallback stop a command tree as they stop the capture children** (observed for capture in `tests/test_workspace_nt.py:255-330`, which passes on `test-windows (py3.13)`). Check: the Windows tests of this work, with and without a job. If false, the defect is in the shared helpers and also affects pi; it is fixed in the same pull request.
- **Users trust their `experiment.toml`, the repository and the model** (`AGENTS.md:467-485`). If a user must run untrusted repositories, `command` needs an OS sandbox ([DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41)).
- **`ddtrace` keeps the row and batch behavior of 4.17.3** (lines above). Check: the real `ddtrace` runner tests (`ddtrace_experiment`, `tests/conftest.py:378`). A later version that changes it fails these tests first.

### Risks and mitigations

- **The model changes files that the command runs (a test, `conftest.py`) and makes it print secrets into the opt-in tail.** Mitigation: the tail is off by default, the environment has no credentials, and the README says that the tail is raw. The model can already put any file that it can read into its answer, which goes to LLM Observability, so the tail adds no new path (inferred).
- **A command leaves a process that outlives the run.** Mitigation: the stop after every exit, the job on Windows, and tests with a grandchild (`assert_gone`). Limits: `setsid`, the job window, and the `taskkill` fallback.
- **A slow command makes the matrix slow.** Mitigation: `timeout_seconds` (default 300 seconds, at most one hour) and the 12-second stop bound.
- **A Python function hangs.** Mitigation: Ctrl+C cancels the cell; the README states the exit wait and the second Ctrl+C.
- **The 64 KiB limits of the Python result are too small for a user.** Mitigation: the error names the part; a later change can raise the limit when a user reports a need.

### Escalations

None. All choices are inside the authority of the project maintainers, with the approvals that "Review requirements" lists.

## 6. Success criteria

Each criterion has its check type in brackets.

### Configuration

- **[Unit test]** A valid `command` entry loads with `timeout_seconds = 300.0` and `output_tail_bytes = 0`, and `to_safe_dict()` holds `run` as written. Each of these gives a `ConfigError` that names the task, the entry and the key: `run` missing, a string, `[]`, `[""]`, an item with NUL, an item that is not a string; `timeout_seconds` `0`, `-1`, `3601`, `true`, `nan`, `"10"`; `output_tail_bytes` `-1`, `16385`, `1.5`, `true`; an unknown key.
- **[Unit test]** A `python` entry resolves a relative `file` against the configuration directory and accepts an absolute path. A missing file, a directory, a `.txt` file, an empty `file`, and `function` values `"1x"`, `"a.b"` and `"class"` give a `ConfigError`. `to_safe_dict()` holds `file` as written and no resolved path. A `[defaults]` entry is checked in the same way.
- **[Unit test]** All current tests pass without changes to their assertions, except the two cases that expected `command` and `python` to be unknown types (`tests/test_config_experiment.py:1364-1365`). These two cases now expect a key error.

### Command runner

- **[ddtrace runner test]** With the real `ddtrace` runner and capture on (files mode), a command writes a marker file: the capture does not list the marker, the row has the command label with `1.0`, the `checks.commands.<label>` record has exactly the keys of its contract, and the workspace path does not exist after the task.
- **[Unit test]** Two commands run in configuration order: the second one reads a file that the first one wrote, and a first command that exits `3` does not stop the second one. With a `latency` entry and a `command` entry, `checks` has both `run_ms` and `commands`.
- **[Unit test]** A command that starts a grandchild and sleeps, with `timeout_seconds = 0.5` and `PI_TERMINATE_GRACE_SECONDS`, `COMMAND_PIPE_GRACE_SECONDS` and `COMMAND_DRAIN_SECONDS` patched to 0.5 seconds: `timed_out = true`, `assert_reaped(command_pid)` passes, `assert_gone(grandchild_pid)` passes, and the call returns in less than 5 seconds. The test uses `sys.executable -c`, so it runs on Linux, macOS and Windows.
- **[Unit test]** With the same patched values, a command that exits `0` while a grandchild keeps stdout open returns in less than 5 seconds with `exit_code = 0`, and `assert_gone(grandchild_pid)` passes.
- **[Unit test]** A cancellation during a command raises `CancelledError`. After it, `assert_reaped(command_pid)` and `assert_gone(grandchild_pid)` pass, no report file exists, and no later command started. A second cancellation during the stop is raised after the stop.
- **[Unit test]** POSIX only: a command that ignores SIGTERM and exits `0` after its timeout gives `timed_out = true` and the score `0.0`.
- **[Unit test]** `command_environment` with `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `CODEX_API_KEY`, a gateway key name, `DD_API_KEY`, `DATADOG_HOST` and `PI_SESSION_ID` in the parent gives none of them. `allow = ["*", "DD_ENV"]` passes `DD_ENV`. `set` values are there. With `windows=True` and `deny = ["*"]`, the five Windows names pass. A real command that prints its variable names (through `output_tail_bytes`) shows none of the removed names and each `set` name.
- **[Unit test]** By default the record has no tail. With `output_tail_bytes = 8`, each tail is the last 8 bytes with leading and trailing white space kept. For 200 KiB of output the counts are exact. Bytes that are not valid `UTF-8` give replacement characters.
- **[Unit test]** POSIX: a failed command with output writes a report with mode `0600` that holds the raw tail bytes, and the record says `written`. A failed command without output and a passing command say `none`. A refused report directory gives `not_written` and the fixed warning. Windows: a failed command with output says `not_written`.
- **[Unit test]** A missing executable gives `error = "not_found"` and `exit_code = null`; POSIX: a file without the execute bit gives `permission_denied`. A reader that raises gives `internal_error`, the process is reaped, the warning has no exception message, and the next command runs.
- **[Windows CI test]** On Windows, the runner calls `WindowsJob.attach` with `role="command check process"`. With `attach` replaced by a function that returns `None`, the `taskkill` fallback stops the tree, and `assert_reaped` passes for the command and the grandchild. On POSIX, `attach` is not called.
- **[ddtrace runner test]** After a failed agent run and after a run timeout, no command runs (no marker). After a capture error, the commands still run.
- **[Unit test]** A marker string that a command prints is not in a reasoning, a metadata value, an evaluator error, a log record or a progress line. It is in the task output only with `output_tail_bytes`.

### Command evaluator

- **[Unit test]** Exit `0` gives `1.0` and `pass`; exit `1` gives `0.0` and `fail`; `timed_out = true` with exit `0` gives `0.0`; each `error` value gives its fixed text; a missing or wrong record gives `checks.commands entry is missing or invalid`; `output_data = None` gives `0.0` and `fail`.

### Python evaluator

- **[Unit test]** `True`, `0.9`, `EvaluatorResult(value=True)` and `EvaluatorResult(value=0.9)` without an assessment each give a `float` and an assessment from `pass_threshold`. An out-of-range value, `nan`, a string, `None`, an unknown assessment, a `MultiEvaluatorResult`, `metadata` with a `set`, `metadata` over 65,536 characters of JSON, `tags` with a number value, and a `reasoning` that is not a string each give `unsupported value (<part>)` with the right part.
- **[Unit test]** An async function runs on the event-loop thread, and a sync function runs in another thread. A function that changes `context.output_data` does not change the output that another evaluator of the same row and the summary row see. With `output_data = None` the function is not called.
- **[Unit test]** An exception gives `PythonEvaluatorError` with only the type and the place, no `__cause__` and no `__context__`. A `CancelledError` is the same object.
- **[Unit test]** `load_python_functions`: a module that raises, a `SyntaxError` (the text has `line <n>`), a missing attribute, an attribute that cannot be called and a function with two required parameters each give a `ConfigError` without the exception message. `sys.path` does not change. Two entries for one file import it once. A module with a dataclass, a `ClassVar` field and `from __future__ import annotations` loads.
- **[CLI test]** An import failure exits with code `2`, and `enable_llmobs` is not called. `--dry-run` does not import the file (a marker that the module writes at import does not exist).
- **[ddtrace runner test]** With the real `ddtrace` runner, a `python` label has a `float` value in the row, a failed run gives `0.0` and `fail` without a call, and the experiment `config` holds `file` as written.

### All

- **[CI]** `uv run ruff check .`, `uv run pyright` and `uv run pytest` pass in every CI job: Linux (Python 3.11 to 3.14), `test-windows (py3.13)` and `test-macos (py3.13)`.
- **[Docs review]** The README states each of the seven points of "Documentation and the security text". `AGENTS.md` sections 2.1, 3, 5 and 7 and `examples/experiment.toml` match the code.

## 7. Review requirements

- **Romain approves this design** before the plan, because it adds process execution in the workspace and user code loading into the Airedale process.
- **The Adversarial Reviewer challenges** the command environment and the output boundary, the stop and reap on a timeout and a cancellation (also on Windows), the Python import boundary, and the return checks of the Python wrapper.
- **The pull request** gets the standard review and, because the issue is classified as risky, the adversarial review.
- **Romain approves the security behavior in the README** (the seven points above, as written in the pull request) before the merge.
