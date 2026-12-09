# Design: private failed-run reports for Codex runs

Size: Medium. Base: `DataDog/airedale` `main` at `513c687`. Pinned versions: `openai-codex` 0.172.0 and `ddtrace` 4.17.2 (`pyproject.toml:22`, `pyproject.toml:26`).

## Problem statement

### Current behavior

A failed Codex run writes no private report. `src/airedale/harness/codex.py` has no call to `open_private_report` (observed, code read). Pi and Claude write one (`src/airedale/harness/pi.py:373-386`, `src/airedale/harness/claude.py:437-478`).

Raw text of Codex, of the provider or of a gateway goes to three outputs today:

- **The raised error.** Nothing in the Codex block of `CodexRunner._run_agent` (`codex.py:396-418`) catches an exception. The SDK errors of the client start, of `thread_start` (a required MCP server that does not start fails here, [DataDog/airedale#90](https://github.com/DataDog/airedale/pull/90)), of `thread.turn` and of the turn stream (`codex.py:257-259`) leave the runner with their raw message. A `failed` turn raises `RuntimeError(result.error_message)`, the provider text (`codex.py:421-422`). A `TransportClosedError` has up to 2,000 characters of Codex stderr in its message (`openai_codex/client.py:908-911` in the installed 0.172.0 package). Observed, code read.
- **The `llm` and `agent` spans.** The LLM Obs decorators run the function in `with traced_operation(...) as span` (`ddtrace/llmobs/decorators.py:97-112`). When an exception leaves the span, `Span.__exit__` calls `set_exc_info`, which writes `error.message = str(exc)` and `error.stack` from `traceback.print_exception` (`ddtrace/_trace/span.py:293-369`, `:518-527`). LLM Obs sends both tags (`ddtrace/llmobs/_llmobs.py:563-564`). The Codex spans are the decorator spans of `DecoratorSpanAgentRunner` (`src/airedale/harness/base.py:613-828`). Observed by a code read; not run.
- **One log line.** A failed interrupt after the turn cap logs `Codex interrupt failed: %s` with the raw error (`codex.py:281-283`). Observed, code read.

The experiment outputs are already safe. `experiment_task` replaces an ordinary error with `<Type> at <file>:<line>` before ddtrace gets it (`src/airedale/experiment.py:545-556`, `src/airedale/safe_log.py:94-120`). So, for a required MCP server that does not start, the row and the `--fail-fast` error show only `InternalRpcError at client.py:<line>` (`README.md:438-443`). Nothing on the terminal gives the operator the cause.

A failed turn and a stream error also drop the partial transcript. They raise before `_run_agent` returns, so the spans get no items, no answer and no usage. The base contract says the opposite: "Put a run failure that occurs after some output is available in `AgentRunResult.error`, so that the spans still show the partial transcript" (`base.py:641-645`). The cap and the interrupt paths follow it (`codex.py:419-428`, test `test_cap_keeps_partial_transcript` at `tests/test_harness_span_shape.py:400-447`).

The documents say the same as the code:

- `README.md:67-100` describes the private report for pi and Claude only.
- `README.md:434-444` says that the error that the Codex runner raises, and the `agent` span, keep the Codex message with the server name.
- `AGENTS.md:838` lists the `@agent` span of `DecoratorSpanAgentRunner` under "Not covered".

### Impact

- **Credentials can leave the machine.** Provider messages, gateway messages and Codex stderr can hold credentials (`README.md:69-72`). Today this text goes to LLM Obs in the span tags, and to the terminal and CI logs in the interrupt warning.
- **The operator cannot find the cause.** In an experiment, the row and `--fail-fast` show only the type and the place. A failed Codex run leaves no file and no log line that the operator can open.
- **Debugging is harder.** A failed turn shows no partial transcript, so the operator cannot see what the agent did before the failure.

### Goals

- Each failed Codex run with raw diagnostic text writes one private report through `open_private_report`, and one log line gives the path of the file.
- No raw text of Codex, of the provider or of a gateway goes to a raised error, a log line, or a tag of the `llm` or `agent` span. This includes the stderr tail of `TransportClosedError`.
- These behaviors do not change: a required MCP server that does not start still fails the run before the first model request; a run deadline still gives the normal `RunTimeoutError`; experiment rows and `--fail-fast` stay safe; the opt-in workspace report stays a separate file.
- On Windows, where `open_private_report` writes no file, the run still fails with a fixed text, and no raw text leaks.

### Exclusions

- Windows support for writing private reports. That is separate work. This design must not wait for it.
- The behavior of the pi and Claude reports, and of the opt-in workspace capture report.
- The raw text of a failed MCP tool call in a tool span (see the decision about tool errors below).
- The missing-usage error of `base.py:166-170`: it has a fixed text and comes after `_run_agent`.

## Proposed solution

### Flow of a failed Codex run after the change

```mermaid
flowchart TD
    A["_run_agent: local setup (skills, plans, env, launcher)"] -->|"setup error: Airedale text"| A1["raised as today, no report"]
    A --> B["Codex block: start, thread_start, thread.turn, read_codex_turn, stop"]
    B -->|"CancelledError: deadline or external cancel"| C1["passes unchanged: no report, no log line"]
    C1 --> C2["experiment: RunTimeoutError, or the same cancellation"]
    B -->|"ordinary exception"| D["raw values: the exception, MCP probe notes"]
    B -->|"turn outcome"| E{"outcome"}
    E -->|"completed, under the cap"| S["success: no change"]
    E -->|"stream error, failed, no completion, cap, interrupted"| F["raw values: stream error, provider message, errors kept after the cap, MCP probe notes"]
    D --> G{"at least one raw value?"}
    F --> G
    G -->|"no"| H["fixed error text, no file clause"]
    G -->|"yes"| I["open_private_report: codex-run-time-id.log, mode 0600"]
    I -->|"written"| J["file clause: raw diagnostics in the private file path"]
    I -->|"any Exception, also Windows"| K["fixed warning; file clause: no private file was written"]
    J --> L["one ERROR log line with the fixed error text"]
    K --> L
    L --> M{"failure kind"}
    H --> M
    M -->|"exception in the Codex block"| N["raise the fixed RuntimeError outside the except block"]
    M -->|"turn outcome"| O["AgentRunResult.error: the spans get the partial transcript, then base raises it"]
    N --> P["llm and agent spans: error.message and error.stack have only fixed text"]
    O --> P
    P --> Q["experiment_task: row and --fail-fast show only type and place"]
```

### Decision: Codex follows the pi rule for raw text

No raw text of Codex, of a provider or of a gateway goes to the raised error, to a log line, or to the tags of the `llm` and `agent` spans. The raw text goes only to the private report. This is the pi rule (`README.md:74`, `AGENTS.md:836`, [DataDog/airedale#51](https://github.com/DataDog/airedale/pull/51)).

Reasons:

- The only way to keep the text out of the span tags is to raise a fixed error. ddtrace writes `str(exc)` and the full traceback of the exception that leaves the span (`ddtrace/_trace/span.py:337-369`), and Airedale cannot change that code.
- Airedale makes the Codex spans itself (`base.py:613-828`), so it controls which exception leaves them. For Claude, the child spans come from the native ddtrace Claude integration (`README.md:93-96`), and Romain accepted the raw text for Claude only. That reason does not apply to Codex.
- The operator loses no information: the report has the full message, the traceback and the cause chain.
- The repository does not redact patterns any more. A new error text must not copy a raw value (`AGENTS.md:836`).

How the runner does it (**change**, `CodexRunner._run_agent`, `codex.py:371-428`):

- One `try` covers the Codex block, from the `AsyncCodex` entry to its exit, including `read_codex_turn`. It catches `Exception` only. A `CancelledError`, a `KeyboardInterrupt` and a `SystemExit` pass unchanged.
- Before each call, the runner records the step: start, thread, turn, stream, stop. The fixed error text names the step (table below).
- The runner writes the report, then raises a new `RuntimeError` **outside** the `except` block. The new error has no `__cause__`, no `__context__` and no `__notes__`, so `traceback.print_exception` prints only the fixed text and the frames. This is the same pattern as `experiment_task` (`experiment.py:550-556`, `AGENTS.md:838`).
- The report write and the log line have no `await`, so a cancellation cannot stop them halfway.
- Local setup before the Codex block is not in the `try`: skill staging, tool plan, sandbox plan, environment and launcher lookup (`codex.py:380-395`). Its errors are Airedale text built from the scenario configuration, and Codex has not started yet, so they stay as they are.

The type of the raised error is `RuntimeError`. Reason: the existing fixed Codex errors (`codex exceeded max_turns`, `codex turn interrupted`) and the pi errors use it, and `AgentRunResult.error` has the type `RuntimeError` (`base.py:149`).

### Decision: error texts, log lines and file clause

The run error text has three parts: the step text, the summary in parentheses, and a file clause. The summary is `exception_summary(error)` (`safe_log.py:33-37`, **reuse**): only the type names and the place, for example `InternalRpcError at client.py:384`. This is the same text that the experiment row shows today, so it is known to be safe.

| Where the run fails | Run error text, before the file clause | How the error leaves `_run_agent` |
|---|---|---|
| Client start: `AsyncCodex` entry, process start, `initialize` | `codex could not start (<summary>)` | raised at once |
| `thread_start` (Codex starts the required MCP servers here) | `codex could not create the thread (<summary>)` | raised at once |
| `thread.turn` | `codex could not start the turn (<summary>)` | raised at once |
| Turn stream: a `CodexError` before the cap | `codex turn stream failed (<summary>)` | `AgentRunResult.error` |
| Turn stream: another exception (a defect) | `codex turn stream failed (<summary>)` | raised at once |
| Turn status `failed` | `codex turn failed with status failed` | `AgentRunResult.error` |
| Stream ends with no completion event | `turn completed event not received` (text unchanged) | `AgentRunResult.error` (raised before) |
| Cap exceeded | `codex exceeded max_turns=<n>` (text unchanged) | `AgentRunResult.error` (unchanged) |
| Turn status `interrupted`, no cap | `codex turn interrupted` (text unchanged) | `AgentRunResult.error` (unchanged) |
| Client stop: `AsyncCodex` exit | `codex could not stop (<summary>)` | raised at once |

When the cap is exceeded, the cap text wins over the other outcomes, as today (`codex.py:419`). After it, the order is: stream error, no completion event, status `failed`, status `interrupted`.

File clause:

- The report was written: `; raw diagnostics in the private file <path>`.
- The run has a raw value, but the report could not be written: `; no private file was written`.
- The run has no raw value: no clause, and no report.

Example: `codex could not create the thread (InternalRpcError at client.py:384); raw diagnostics in the private file /tmp/airedale-501/codex-run-20261209T170102-1a2b3c4d.log`.

Log lines:

- When the run has a raw value, the runner logs one line at `ERROR`: `Codex eval run failed: <run error text>`. Reason: in an experiment, `experiment_task` removes the message from the row and from `--fail-fast` (`experiment.py:550-556`). This log line is the only output on the terminal that gives the report path. Claude does the same (`claude.py:437-447`).
- When the report cannot be written, the runner logs `Unable to write the private report of the failed Codex run` at `WARNING`, with `exc_info=False`. Reason: it is the same text as pi and Claude, with the engine name (`pi.py:441`, `claude.py:477`), so one search finds the three engines. The `OSError` text is not logged, because it can hold a local path and the operator does not need it.
- A failed interrupt after the cap logs `Codex interrupt failed (<summary>)` at `WARNING`. The raw error goes to the report. Reason: the operator still sees that the interrupt failed, but not the provider text.
- No log call in `codex.py` gets `str(error)`, `exc_info` or a raw value as an argument.

### Decision: which failed runs write a report

A failed Codex run writes a report when it has **at least one raw value**. This is the rule that the README already gives for all reports: "only for a failed run with raw text" (`README.md:88`). The raw values are:

1. The exception that ended the Codex block, or the `CodexError` that stopped the turn stream before the cap. The runner treats each exception message from the Codex block as raw, because it cannot know which SDK messages hold server text. For example, `CodexError(f"Invalid JSON-RPC line: {line!r}")` holds a raw stdout line (`openai_codex/client.py:916`).
2. The provider message of a `failed` turn (`turn.error.message`, `codex.py:284-287`).
3. The errors that the reader keeps after the cap: an interrupt error that is not `InvalidRequestError`, and a stream error. Today the reader logs the first and drops the second (`codex.py:257-260`, `:281-283`).
4. The stderr tails of the MCP metadata probe (`AgentRunner._mcp_probe_notes`, `base.py:596-597`, `:773-775`, **reuse**). Pi already puts them in its report (`pi.py:376-381`). With them, the report of a required MCP server that does not start can also have the stderr of that server.

Deadline timeout and external cancellation do **not** write a report:

- **Deadline timeout.** `asyncio.timeout` in `experiment.py:458-471` cancels the task. The `CancelledError` goes through `_run_agent` unchanged, because the `try` catches `Exception` only. `asyncio.timeout` changes it to `TimeoutError`, and the experiment records `RunTimeoutError`, a fixed numeric text (`experiment.py:493-501`). Reason for no report: Airedale has no raw text at that point. The SDK keeps Codex stderr only in a private queue (`openai_codex/client.py:229`) and in the message of `TransportClosedError`. The run error is already a fixed text. Pi and Claude write no report on a cancellation either (`claude.py:265` catches `Exception`; `pi.py:373` runs only after the process result).
- **An SDK error during the cancellation.** If the SDK raises an ordinary exception while the stream or the client closes during the cancellation, that exception replaces the `CancelledError`. The `try` catches it, writes a report and raises the fixed error. The experiment still records `RunTimeoutError`, because it checks `deadline.expired()` before it uses the run error (`experiment.py:469-471`). The existing test `test_cleanup_error_text_does_not_reach_ddtrace` (`tests/test_experiment_errors.py:94-108`) proves this rule for a generic runner.
- **External cancellation** (Ctrl+C, or a cancelled experiment task). The `CancelledError` or `KeyboardInterrupt` passes unchanged. Reason: a cancellation must stay the same object, because asyncio and anyio read it (`safe_log.py:105-109`). There is no raw text to save.

### Decision: report file and contents

- **Writer (add):** a Codex report writer in `codex.py`, with the same shape as the pi and Claude writers. It calls `open_private_report` (`src/airedale/private_report.py:31-64`, **reuse**, no code change). It writes with `encoding="utf-8", errors="backslashreplace"`. Any `Exception` while it builds or writes the file gives the fixed warning, and the writer returns no path. The report never hides the run error.
- **File name:** `codex-run-<UTC time>-<8 hex>.log`, with the time format of the other reports (`%Y%m%dT%H%M%S`, `pi.py:423`, `claude.py:462`).
- **Contents, in this order:**
  1. The header line: `Raw diagnostics of a failed Codex run. They can hold credentials: keep this file private.`
  2. `model:`, `failed step:` (the step text), `thread:` and `turn:` (the ids, or `none`), `turn status:` (or `none`), `model requests:`.
  3. `== error (type, message, traceback and cause chain) ==`, from `traceback.format_exception`, when an exception failed the run.
  4. `== provider message of the failed turn ==`, when the turn status is `failed` and it has a message.
  5. `== other values kept out of the error, the logs and the spans ==`: each error kept after the cap (with its traceback), and each MCP probe note.
- **Limit:** each raw value is cut at 20,000 characters. Reason: pi uses the same limit for its raw values (`_MAX_RAW_VALUE`, `pi.py:995`), and a report is for a person to read.
- **`TransportClosedError`:** its stderr tail is in the exception message, so it goes to section 3 and nowhere else. The runner does not read the private SDK queue `_stderr_lines` (see Alternatives).

The thread id is already in the progress text (`codex.py:406`), so it is not a raw value.

### Decision: Windows and a report that cannot be written

On Windows, `open_private_report` raises `OSError` and writes no file (`private_report.py:46-48`). The Codex writer catches it like any other write failure:

- the run fails with the same fixed text and the clause `; no private file was written`;
- the runner logs the fixed warning and the `ERROR` line;
- the raw values are dropped. They do not go to a log line or a span.

A refused directory (not owned by the user, or not mode `0700`) and an unknown `~user` in `$AIREDALE_OUTPUT_DIR` give the same result on every system. Reason: this is the rule of pi and Claude (`AGENTS.md:836-837`, `README.md:84-91`). Codex calls the same helper, so the separate Windows work will give Codex reports on Windows with no Codex change.

### Decision: keep the partial transcript after the turn stream starts

A failure that comes after the turn stream starts keeps the items, the answer and the usage on the spans. These failures are a stream `CodexError` before the cap, a stream that ends with no completion event, and a turn with the status `failed`. `_run_agent` returns them in `AgentRunResult.error`. The base runner then annotates the `llm` and `agent` spans, emits the tool spans, and raises the error (`base.py:676-713`, **reuse**, no change).

Reasons:

- It is the base contract (`base.py:641-645`), and the cap and interrupt paths already do it.
- The operator can see what the agent did before the failure.
- The usage on the span then counts the tokens that the failed run used.
- The transcript is the same kind of data that a successful run sends. The failure text is not in it: the provider message is a separate field of the turn, and unknown item types are skipped (`codex.py:552-562`).

The failures before the stream (start, thread, turn) have no items, so they raise at once. An exception from the stream that is not a `CodexError` is a defect: it also raises at once, with no transcript.

`read_codex_turn` (**change**, `codex.py:242-292`) returns the outcome in these cases and does not raise:

- before the cap, a `CodexError` stops the reading and is kept in the outcome;
- the end of the stream with no completion event gives the status `None`;
- after the cap, the interrupt error and a stream error are kept in the outcome. They are not logged with their text.

`CodexTurnOutcome` (**change**, `codex.py:232-239`) gets two fields:

```python
stream_error: CodexError | None = None  # stopped the reading before the cap
kept_errors: list[CodexError] = field(default_factory=list)  # after the cap: interrupt, stream
```

Other exceptions and cancellations still leave `read_codex_turn` as before.

### Decision: MCP tool error text stays out of scope

`_codex_mcp_tool_call` (`codex.py:665-683`, no change) keeps `str(error.message)` of a failed MCP tool call in `AgentToolCall.error` (`codex.py:673`).

Reasons:

- A failed tool call does not fail the run. Reports exist only for failed runs (`README.md:88`). If the text were removed with no report, it would be lost, also for successful runs.
- It is tool output that the model saw. The same tool span already has the raw arguments and the raw result as its input and output (`_emit_tool_span`, `base.py:548-562`). The `tool_calls` of the row also have them for the judge. A fixed text in one field would not change what the span shows.
- Pi has the same split. Pi gives a fixed text to the error tag of a failed tool span, but keeps the raw tool output as the span output (`pi_spans.py:765`, `:784-787`). A Codex tool span has no ddtrace error tag: `_emit_tool_span` opens `LLMObs.tool` without an exception and writes the text as metadata.

A rule for raw tool output across the engines is a separate change (see the Follow-up in the hand-off comment).

### Decision: change the "do not wrap" rule of the MCP startup design

The approved MCP startup design (merged in [DataDog/airedale#90](https://github.com/DataDog/airedale/pull/90)) decided: "Airedale does not wrap this error". Its reason was that the Codex message names the server and that a wrapper adds no information. In the review of that PR, Romain wrote that a separate change can add private Codex failure reports ([review reply](https://github.com/DataDog/airedale/pull/90#discussion_r4859638895)).

This design changes that rule. A failed `thread_start` now raises `codex could not create the thread (<summary>)` with the file clause, and the Codex message with the server name goes to the report. Reason: the raw message goes to the `llm` and `agent` span tags, which is what this design removes. The control flow does not change: `thread_start` fails, `thread.turn` is not called, and Codex sends no model request.

### Decision: documentation

- `README.md:67-100`, "Private report of a failed run" (**change**): add a **Codex** item ("the raw text never goes to an error message, a log line or a span, as for pi; one log line gives the file name"), add `codex-run-<time>-<id>.log` to **File name**, and say that a deadline or a cancellation writes no report.
- `README.md:434-444`, "MCP server startup" (**change**): the raised error and the `agent` span have the fixed text `codex could not create the thread (...)` with the file name. The Codex message with the server name is in the private report. The row example changes to `RuntimeError at codex.py:<line>`.
- `AGENTS.md:836-838` (**change**): add a "Codex failed runs" item with the texts of this design; add `codex-run-*.log` to the list of reports; remove the Codex `@agent` span from "Not covered".
- `src/airedale/private_report.py:5-14`, module docstring (**change**): "Pi, Claude and Codex runs use it", and a Codex item. Also correct the Claude item: since [DataDog/airedale#71](https://github.com/DataDog/airedale/pull/71) and [DataDog/airedale#72](https://github.com/DataDog/airedale/pull/72), the progress text of an error result and the retry summary have no raw text. Reason: the docstring lists the rule of each engine, and one wrong line next to a new correct one misleads the reader.
- `src/airedale/harness/codex.py` module docstring (**change**): a short "Failed runs" paragraph.

### Decision: test files

- `tests/conftest.py`, fixture `fake_codex` (**change**): optional errors for the start, `thread_start`, `thread.turn` and the stop. Reason: the four paths that raise at once need a fake that fails at each step, and one fixture keeps the tests short.
- `tests/test_harness_codex.py` (**change**): one test for each row of the error table, the report contents, the log lines, the write failure and the cancellation. These tests change because they test the old behavior: `test_failed_turn_raises_its_message` (`:195`), `test_missing_completion_fails` (`:205`), `test_other_interrupt_error_stops_at_once` (`:235`) and `test_stream_error_before_cap_propagates` (`:305`).
- `tests/test_harness_span_shape.py`, `TestCodexRunSpans` (**change**): span tests with real `ddtrace.trace.Span` objects. Reason: its `span_tree` fixture already replaces the decorators (`:313-348`).
- `tests/test_experiment_errors.py` (**change**): experiment tests with a Codex runner, through the fixtures `ddtrace_experiment` and `run_cell` (`tests/conftest.py:378-418`). Reason: they run the real ddtrace `Experiment.run`.
- `tests/test_codex_binary.py`, `test_broken_mcp_server_fails_before_model_request` (`:249`, **change**): it expects `CodexError` with the Codex message today, so it must expect the fixed error and read the message from the report.

## Edge cases and invariants

- **Cap exceeded with no raw value:** the error text is exactly `codex exceeded max_turns=<n>`, and no report is written, as today.
- **Cap exceeded after a stream error:** today the error is dropped (`test_cap_keeps_partial_transcript` with `stream_error=True`). Now it goes to the report, and the error text gets the file clause. The existing `pytest.raises(..., match=...)` checks still pass, because `match` searches the text.
- **Turn status `failed` with no message and no other raw value:** the text is `codex turn failed with status failed`, with no report and no `ERROR` line.
- **The stop fails after another failure:** the stop error replaces the first error in Python. The step text is the step that started last. The report traceback has both errors, because `traceback.format_exception` prints the context chain. When the turn was read before the stop failed, the report also has its stream error, provider message and kept errors.
- **A `BaseExceptionGroup` that is not an `Exception`:** it passes unchanged. Observed: the pinned SDK makes no groups (no `TaskGroup`, `gather` or `anyio` in `openai_codex/*.py`, grep). If a later SDK makes such a group with a raw leaf, its text would reach the spans (see Assumptions).
- **Progress callback error:** it is an ordinary exception in the Codex block, so it gets the text of the current step, and the summary names its type and place.
- **Workspace capture:** a failed run with captured entries also writes `workspace-run-<time>-<id>.json` (`experiment.py:512-518`). The two files stay separate.
- **Report path in the span:** the path goes to the `error.message` of the `agent` span (and of the `llm` span for a failure that is raised at once), as for pi (`pi.py:383-386`).
- **Invariant:** no raw value of Codex, a provider or a gateway is in the raised error (`str`, `repr`, `__cause__`, `__context__`, `__notes__`, traceback text), in a log record, or in a tag of the `llm` or `agent` span.
- **Invariant:** each failed run with a raw value writes exactly one report, or logs the fixed write warning.
- **Invariant:** a required MCP server that does not start fails the run in `thread_start`, before the first model request.
- **Invariant:** a run deadline gives `RunTimeoutError` in the experiment. A cancellation stays the same object.
- **Invariant:** experiment rows, experiment spans and `--fail-fast` show only `<Type> at <file>:<line>`. A failure that is raised at once shows `RuntimeError at codex.py:<line>`. A failure in `AgentRunResult.error` shows `RuntimeError at base.py:<line>` (the base raise, `base.py:711-712`).
- **Invariant:** a successful Codex run behaves as before: no report, no new log line, same spans.

## Alternatives considered

- **Keep the Claude rule (raw text in the raised error and in the child spans).** Rejected. The raw text, including up to 2,000 characters of Codex stderr, would stay in the `error.message` and `error.stack` tags that LLM Obs gets. Romain accepted it for Claude, where the native integration makes the spans. Airedale makes the Codex spans, so it can avoid it.
- **Keep the raw error in the process, but give the spans a fixed one.** Rejected. Inside the spans, the runner would raise a fixed error, and outside it would raise the raw error again. That needs two errors for one failure and a change to `base.py`. Pi already sets the rule that the error in the process is fixed.
- **Redact known secret patterns and keep the text.** Rejected. The repository removed its redaction code: a new error text must not copy a raw value (`AGENTS.md:836`). A pattern list cannot know every credential format.
- **Write a report for every failed run, also with no raw value and on a cancellation.** Rejected. The README rule is "only for a failed run with raw text" (`README.md:88`). A report with no raw value adds a file with no information. On a cancellation, Airedale has no raw text.
- **Write a report only when an exception is raised.** Rejected. A `failed` turn has no exception, but its provider message is the most useful raw value. Errors after the cap and MCP probe notes would also be lost.
- **Read the private SDK queue `_stderr_lines` (400 lines) for a longer stderr.** Rejected. It is a private attribute of `openai_codex.client` (`client.py:229`), two private levels below `AsyncCodex`. An SDK upgrade can remove it with no notice. The 2,000-character tail in the message is what the SDK gives.
- **Drop the partial transcript on failure (as today for `failed` and stream errors).** Rejected. It breaks the base contract (`base.py:641-645`), it is not the same as the cap path, and it hides what the agent did.
- **Give no log line, only the path in the error (as pi does).** Rejected. In an experiment, the row and `--fail-fast` remove the message, so the operator would not see the path on the terminal. This is the problem of this issue.
- **Add a new exception class, for example `CodexRunError`.** Rejected. The row would show its name, but the row cannot have the path. The log line already names the step and the SDK type. A new class is a new name for callers and tests to learn.
- **Name the configured MCP servers in the `thread_start` error.** Rejected. The runner cannot know which server failed without reading the raw message. A list of all servers could name the wrong one.
- **Give MCP tool errors a fixed text now.** Rejected for this change: see the decision about tool errors. The text would be lost for successful runs, and the tool output stays in the span anyway.
- **Wait for Windows report support.** Rejected. The write-failure path already gives a safe result on Windows, and that work needs no Codex change.

## Assumptions and risks

- **Assumption: the pinned Codex SDK logs nothing.** Observed: no `logging` import and no `logger.` call in `openai_codex/*.py` 0.172.0 (grep). Check on each SDK upgrade with the same grep. If it is false, raw text can reach the logs. The fix is a log guard like the one for `claude_agent_sdk` (`safe_log.py`, `AGENTS.md:837`).
- **Assumption: no ddtrace integration makes a span around Codex SDK calls.** Observed: `ddtrace/contrib/internal` in 4.17.2 has no `openai_codex` integration. Airedale calls `LLMObs.enable(integrations_enabled=True)` (`src/airedale/observability.py:33-39`). If it is false, that span would record the raw error before the runner catches it. Check on each ddtrace upgrade.
- **Assumption: the SDK makes no `BaseExceptionGroup`.** Observed by grep (see Edge cases). If it is false, the group passes unchanged. Check on each SDK upgrade.
- **Risk: less text in the process and in the `agent` span.** Code or people that read the Codex message there (for example the server name of a failed MCP startup) must now open the report. Mitigation: the `ERROR` line and the error give the path, and the README section explains it. Inferred: no code in the repository reads that message. A grep for `InternalRpcError` finds only `README.md:441`.
- **Risk: the row type changes.** The row shows `RuntimeError at codex.py:<line>` in place of `InternalRpcError at client.py:<line>`. A script that matches the old text breaks. Mitigation: the step text and the SDK type are in the `ERROR` line, and the README example changes.
- **Risk: a report on a CI runner can be lost when the job ends.** Mitigation: `$AIREDALE_OUTPUT_DIR` selects the directory. This risk is not new: pi and Claude reports have it too.
- **Risk: the report holds credentials.** Mitigation: `open_private_report` gives mode `0600` in a user-owned `0700` directory and refuses links and existing files (`private_report.py:31-64`). The header line says it.
- **Risk: a future Codex change raises raw text outside the `try`.** For example, new code before the Codex block that calls the SDK. Mitigation: the review requirement below, and the `[span]` and `[experiment]` tests, which fail if a marker reaches a span or a row.
- **Escalation:** none. The change stays inside the Codex runner, its tests and its documents. It adds no dependency and no public API. Romain's approval of this design also covers the change of the "do not wrap" rule above.

## Success criteria

Check types:

- `[unit]`: offline tests with the `fake_codex` fixture and no binary.
- `[span]`: a real `ddtrace.trace.Span` replaces each decorator span (`agent`, `llm`) and records the exception with the ddtrace `set_exc_info`.
- `[experiment]`: the real ddtrace `Experiment.run` on the `ddtrace_experiment` and `run_cell` fixtures.
- `[real-binary]`: the pinned Codex binary, offline (`tests/test_codex_binary.py`).
- `[suite]`: the CI commands.
- `[docs]`: a read of the changed text.

Each raw marker (for example `sk-CODEX-MARKER`) comes from a variable, not from a literal in the `raise` line, because `error.stack` has source lines (`tests/test_experiment_errors.py:7-9`). "Has no marker" means that the marker is not in `str(error)`, `repr(error)`, `__cause__`, `__context__`, `__notes__` and `traceback.format_exception(error)` of the raised error, nor in any log record text or `exc_text`.

### Each failure path

- `[unit]` The client start fails with `TransportClosedError(f"Codex process closed stdout. stderr_tail={marker}")`. Expect a `RuntimeError` whose text starts with `codex could not start (TransportClosedError at ` and ends with `; raw diagnostics in the private file <path>`. Expect the error to have no marker, one `codex-run-*.log` file with mode `0600` that has the marker, one `ERROR` record equal to `Codex eval run failed: <error text>`, and no record with `exc_info`. Proves: the stderr tail goes only to the report.
- `[unit]` `thread_start` fails with `InternalRpcError(-32603, marker)`. Expect the text `codex could not create the thread (InternalRpcError at ...)` with the file clause, no call to `thread.turn`, and the marker in the report. Proves: the MCP startup path keeps its control flow and loses its raw text.
- `[unit]` `thread.turn` fails with a `CodexError` that has a marker. Expect `codex could not start the turn (...)` with the file clause, and the marker in the report.
- `[unit]` The stream yields one `commandExecution` item, then raises `TransportClosedError` with a marker. Expect `_run_agent` to return an `AgentRunResult` whose `error` is `codex turn stream failed (TransportClosedError at ...)` with the file clause, whose `segments` have the item, and the marker in the report. Proves: the partial transcript stays and the stream error is not raised.
- `[unit]` The turn completes with status `failed` and a provider message marker. Expect `error` equal to `codex turn failed with status failed; raw diagnostics in the private file <path>`, the items and the usage in the result, and the marker in the section `provider message of the failed turn`.
- `[unit]` Status `failed` with no message, and no other raw value. Expect `error` equal to `codex turn failed with status failed`, no report and no `ERROR` record.
- `[unit]` The stream ends with no completion event after one item. Expect `error` equal to `turn completed event not received`, the item in `segments`, and no report.
- `[unit]` The client stop fails with a marker after a completed turn. Expect `codex could not stop (...)` with the file clause.
- `[unit]` Cap exceeded, and the interrupt fails with `CodexError(marker)`. Expect a `WARNING` record `Codex interrupt failed (CodexError at ...)` with no marker, the error `codex exceeded max_turns=2; raw diagnostics in the private file <path>`, and the marker in the section of other values.
- `[unit]` Cap exceeded with no raw value. Expect the error to be exactly `codex exceeded max_turns=2`, and no report. Proves: the existing cap text does not change.
- `[unit]` Status `interrupted` (no cap), and `runner._mcp_probe_notes` has a marker note. Expect `codex turn interrupted; raw diagnostics in the private file <path>`, and the note in the report.
- `[unit]` The report has the header line, `model:`, `failed step:`, `thread:`, `turn:`, `turn status:` and `model requests:`, and a raw value of 30,000 characters is cut to 20,000.

### Write failure, Windows and cancellation

- `[unit]` `open_private_report`, as imported in `codex.py`, raises `OSError(marker)`. Expect one `WARNING` record `Unable to write the private report of the failed Codex run` with no `exc_info`, an error that ends with `; no private file was written`, the same text in the `ERROR` record, no marker anywhere, and no file. Proves: a write failure never hides the run error or leaks text.
- `[unit]` POSIX only: `$AIREDALE_OUTPUT_DIR` is a directory with mode `0755`. Expect the same result as the previous check, with the real helper.
- `[unit]` On Windows (the non-blocking `test-windows` job), the tests of this section expect no file and the clause `; no private file was written`, as `tests/test_harness_claude.py:403-408` does. Proves: the Windows path is safe without the separate Windows work.
- `[unit]` The task is cancelled while the stream waits. Expect the same `CancelledError` type to leave `run`, no `codex-run-*.log` file, and no `ERROR` record. `test_deadline_exits_codex_context` (`tests/test_harness_codex.py:89`) still passes, and no report file exists after it.

### Spans and experiment outputs

- `[span]` `thread_start` fails with a marker. Expect the `llm` and `agent` spans to have `error.message` equal to the run error text, and no marker in `error.message` or `error.stack`.
- `[span]` Status `failed` with a marker. Expect the `agent` span to have the fixed `error.message` and no marker in its tags. Expect the `llm` span to have no error, the agent annotations to have the partial transcript, and one tool span for the item.
- `[experiment]` `run_cell` with a Codex runner whose `thread_start` fails with a marker, once with `fail_fast=False` and once with `fail_fast=True`. Expect no marker in `everything_that_ddtrace_has` (`tests/test_experiment_errors.py:77-91`), nor in the error that `run_cell` raises with `fail_fast=True`. Expect the row error message to match `^RuntimeError at codex\.py:\d+$`, the `ERROR` record to have the report path, and the report to have the marker. Proves: the operator gets the path on the terminal, and ddtrace gets no raw text.
- `[experiment]` `run_cell` with `timeout_seconds=0.2` and a stream that never ends. Expect the row error type `airedale.experiment.RunTimeoutError`, no `codex-run-*.log` file, and no `ERROR` record. Proves: the deadline invariant.

### Real binary, suite and documents

- `[real-binary]` `test_broken_mcp_server_fails_before_model_request` expects a `RuntimeError` whose text starts with `codex could not create the thread (`, 0 requests to the fake model API, and a report that has `required MCP servers failed to initialize` and `echo`. Proves: a required MCP server that does not start still fails before the first model request.
- `[real-binary]` The other tests of `tests/test_codex_binary.py` pass with no change to their assertions.
- `[suite]` `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest -rs` show no new failure compared with `main` in the same environment.
- `[docs]` `README.md` (private report section and MCP server startup), `AGENTS.md:836-838`, the `private_report.py` docstring and the `codex.py` docstring give the texts, the file name, the no-report rule for deadlines and cancellations, and the Windows behavior of this design. The README no longer says that the Codex error or the `agent` span keeps the Codex message.

### Review requirements

- **Reviewer:** check each output of the invariants against the tests above. Check that the fixed error is raised outside the `except` block, that the `try` catches `Exception` and not `BaseException`, that no log call in `codex.py` gets an SDK error, its text or `exc_info`, and that no new code reads a private SDK attribute.
- **Adversarial review:** recommended, because the change is on a credential boundary. The attack should look for raw text that goes around the `try`: errors in `AsyncCodex` exit, SDK errors during a cancellation, a group exception, and the write-failure path.
- **Romain:** approves this design before the plan, including the change of the "do not wrap" rule for the MCP startup error.
