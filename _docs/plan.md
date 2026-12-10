# Plan: private failed-run reports for Codex runs

## Execution brief

- **Goal.** Implement the approved design (`_docs/design.md`, `SHA-256` `678babbeb32d6e5e062b2e961a3424ad0ded0e1a279488899906fe29ea965e1d`) on the draft PR [DataDog/airedale#93](https://github.com/DataDog/airedale/pull/93), branch `romain.marcadier/codex-private-failure-reports`. A failed Codex run writes `codex-run-<time>-<id>.log` through `open_private_report`. The raised error, the log lines and the `llm` and `agent` span tags get only fixed text.
- **First action.** Step 1: record the baseline of the full suite on the unchanged branch (about 5 minutes with `uv sync`).
- **Riskiest step.** Step 5, the new `try` in `CodexRunner._run_agent`. A mistake there can turn a cancellation into an ordinary error, or let raw text reach a span. The cancellation tests of step 3 and `test_deadline_exits_codex_context` must all pass after step 5.
- **Shape of the work.** Four `jj` commits: the fake client hooks, the change with its tests, the documents, and the removal of the planning documents. Each commit passes its own tests. There is no new source file, no dependency change and no public API change.
- **Additions to the design.** Each one stays inside a design rule:
  - The report writes every field of the turn error (`message`, `additional_details`, `codex_error_info`, `misalignment`), also for an `interrupted` turn. Source: the Adversarial Reviewer note on the design. Reason: the design writes a report for each failed run with at least one raw value.
  - `read_codex_turn` fills an outcome that the runner gives it. So the report keeps the stream error when `stream.aclose()` fails. Source: the second Adversarial Reviewer note. Reason: this is the design edge case "the report also has its stream error".
- **Correction for Romain to confirm with the plan approval.** Two Copilot review threads on the design ([discussion_r4860801800](https://github.com/DataDog/airedale/pull/93#discussion_r4860801800), [discussion_r4860801862](https://github.com/DataDog/airedale/pull/93#discussion_r4860801862)) are correct (probes in Starting conditions). Step 5 keeps the design invariants "no raw value in a span tag" and "a cancellation stays the same object":
  - the `try` catches `BaseException`, and a cancellation leaves through `safe_error` (the same object, with its raw chain cut);
  - when an SDK error and a cancellation meet, the runner writes the report, and the cancellation wins if the task is being cancelled (`asyncio.current_task().cancelling() > 0`).

  If Romain does not confirm, see Safe stop and recovery.
- **CI.** The Implementer does not wait for CI. Step 11 pushes and reports the head and the current check state. The Reviewer checks the Linux and Windows CI results for that head in the PR readiness audit, because `devflow/mergegate` waits for a human.
- **Where each design success criterion is proved.** The design check types are: `[unit]` (offline, with the `fake_codex` fixture), `[span]` (a real `ddtrace.trace.Span` for each decorator span), `[experiment]` (the real ddtrace `Experiment.run` on the `ddtrace_experiment` and `run_cell` fixtures), `[real-binary]` (the pinned Codex binary, offline), `[suite]` (the CI commands) and `[docs]` (a read of the changed text).

| Design success criterion | Test or check | Step |
|---|---|---|
| `[unit]` client start fails with `TransportClosedError` | `test_client_start_error_goes_only_to_the_report` | 3, 5 |
| `[unit]` `thread_start` fails, `thread.turn` is not called | `test_thread_start_error_goes_only_to_the_report` | 3, 5 |
| `[unit]` `thread.turn` fails | `test_turn_start_error_goes_only_to_the_report` | 3, 5 |
| `[unit]` stream item, then `TransportClosedError` | `test_stream_error_keeps_the_partial_transcript`, `test_stream_error_before_cap_is_kept` | 3, 4, 5 |
| `[unit]` status `failed` with a provider message | `test_failed_turn_keeps_the_partial_transcript` | 3, 5 |
| `[unit]` status `failed`, no raw value | `test_failed_turn_without_raw_value_writes_no_report` | 3, 5 |
| `[unit]` no completion event | `test_missing_completion_keeps_the_partial_transcript`, `test_missing_completion_gives_no_status` | 3, 4, 5 |
| `[unit]` the client stop fails | `test_stop_error_goes_only_to_the_report` | 3, 5 |
| `[unit]` cap, and the interrupt fails | `test_interrupt_error_after_the_cap_goes_only_to_the_report`, `test_other_interrupt_error_stops_at_once` | 3, 4, 5 |
| `[unit]` cap, no raw value | `test_cap_without_raw_value_keeps_its_text`, `test_cap_interrupts_and_fails` (no change) | 3, 5 |
| `[unit]` `interrupted` with an MCP probe note | `test_interrupted_turn_with_probe_note_writes_a_report` | 3, 5 |
| `[unit]` report header, fields and 20,000-character limit | `test_report_contents_and_limit` | 3, 5 |
| `[unit]` the write fails with `OSError` | `test_report_write_failure_keeps_the_run_error` | 3, 5 |
| `[unit]` POSIX: output directory with mode `0755` | `test_unsafe_output_directory_writes_no_report` | 3, 5 |
| `[unit]` Windows: no file, `; no private file was written` | the Windows branch of `_report_text` in each report test, in the `test-windows (py3.13)` job | 3, 11 |
| `[unit]` cancellation while the stream waits; the deadline test | `test_cancellation_writes_no_report`, `test_deadline_exits_codex_context` | 3, 5 |
| `[span]` `thread_start` fails | `test_thread_start_error_leaves_fixed_text_on_the_spans` | 3, 5 |
| `[span]` status `failed` | `test_failed_turn_leaves_fixed_text_and_the_transcript_on_the_spans` | 3, 5 |
| `[experiment]` keep going and fail fast | `test_a_codex_failure_reaches_ddtrace_as_safe_text` | 3, 5 |
| `[experiment]` deadline | `test_a_codex_deadline_writes_no_report` | 3, 5 |
| `[real-binary]` broken MCP server | `test_broken_mcp_server_fails_before_model_request` | 6 |
| `[real-binary]` other binary tests, assertions unchanged | `jj diff` check | 6 |
| `[suite]` no new failure compared with `main` | baseline and local run; Linux and Windows CI in the readiness audit | 1, 9, 11 |
| `[docs]` README, `AGENTS.md`, docstrings | `grep` checks and a read | 5, 8 |
| Review requirements for the Reviewer | self-check `rg` commands | 7 |
| Turn error fields, also for `interrupted` (addition) | `test_failed_turn_keeps_the_partial_transcript`, `test_interrupted_turn_error_goes_to_the_report` | 3, 5 |
| Stream error kept when `aclose()` fails (addition) | `test_report_keeps_the_stream_error_when_the_stream_close_fails` | 3, 4, 5 |
| Cancellation correction | `test_sdk_error_during_cancellation_keeps_the_cancellation`, `test_sdk_error_after_an_inner_timeout_is_not_a_cancellation`, `test_cancellation_during_cleanup_of_an_sdk_error`, `test_cancellation_during_cleanup_leaves_no_raw_text_on_the_spans` | 3, 5 |

## Starting conditions

- Verified: `main` is at `513c687` (`git log -1 origin/main`, 2026-12-10).
- Verified: [DataDog/airedale#93](https://github.com/DataDog/airedale/pull/93) is a draft against `main`, head `c72c14d`, and holds only `_docs/design.md` with the `SHA-256` above. Its checks are green, except `devflow/mergegate`, which is `IN_PROGRESS` (`gh pr view 93 --json isDraft,headRefOid,files,statusCheckRollup`, 2026-12-10). The Delivery Lead has `_docs/plan.md` added before step 1, so before step 2 the branch adds only the two `_docs/` files to `main`.
- Verified: the pins are `openai-codex==0.172.0` and `ddtrace==4.17.2` (`pyproject.toml:22`, `pyproject.toml:26`). `requires-python` is `>=3.11,<3.15` (`pyproject.toml:6`), so `asyncio.Task.cancelling()` and `asyncio.timeout` exist. The ruff rules are `E, W, F, I, N, UP, B, C4, SIM, TCH`, and pyright checks `src` and `tests` for Python 3.11 (`pyproject.toml`).
- Verified: code to change. `CodexTurnOutcome` is at `src/airedale/harness/codex.py:232-239`. `read_codex_turn` is at `codex.py:242-292`: the stream `except CodexError` is at `:257-260`, the interrupt log at `:281-283`, the turn error read at `:284-287`, and the `turn completed event not received` raise at `:290-291`. `CodexRunner._run_agent` is at `codex.py:371-428`: local setup at `:380-395`, the Codex block at `:396-418`, the outcome checks at `:419-428`. The module docstring has the MCP paragraph at `codex.py:32-38`.
- Verified: shared helpers. `exception_summary` is at `src/airedale/safe_log.py:33` and `safe_error` at `safe_log.py:94`. `json_safe` is at `src/airedale/harness/base.py:62` and `json_dumps_compact` at `base.py:84`. `open_private_report` is at `src/airedale/private_report.py:31`. `AgentRunner._mcp_probe_notes` is set at `base.py:597`.
- Verified: tests that test the old behavior. In `tests/test_harness_codex.py`: `test_failed_turn_raises_its_message` (`:195`), `test_missing_completion_fails` (`:205`), `test_other_interrupt_error_stops_at_once` (`:235`) and `test_stream_error_before_cap_propagates` (`:305`). In `tests/test_codex_binary.py`: `test_broken_mcp_server_fails_before_model_request` (`:249`), which expects `CodexError` with the Codex message.
- Verified: fixtures. `fake_codex` is at `tests/conftest.py:42-103` (thread id `thread-1`, turn id `turn-1`, `FakeThread.turn_kwargs` stays `None` when `turn` is not called). `private_report_dir` is autouse and sets `AIREDALE_OUTPUT_DIR` (`conftest.py:33-38`). `run_cell` is at `conftest.py:378-418`. `span_tree` is at `tests/test_harness_span_shape.py:314`. `_text` is at `tests/test_experiment_errors.py:50`, and `everything_that_ddtrace_has` at `:79`. `_run_fake` calls `_run_agent` directly (`tests/test_harness_codex.py:145-154`). The Windows pattern for a report test is at `tests/test_harness_claude.py:403-408`. The binary tests are skipped on Windows (`tests/test_codex_binary.py:26`).
- Verified: `TurnError` has `message` (a string), `additional_details`, `codex_error_info` and `misalignment` (`openai_codex/generated/v2_all.py:11712-11724`), and tests can import it as `openai_codex.types.TurnError`. `json_dumps_compact(json_safe(...))` of the `codex_error_info` of `TurnError.model_validate({"message": "m", "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 502}}})` gives `{"httpConnectionFailed":{"httpStatusCode":502}}` (probe, 2026-12-10).
- Verified: the first Copilot thread is correct. Probe on 2026-12-10 (Python 3.12.15): a real `ddtrace.trace.Span` that a `CancelledError` leaves has the marker of its `__context__` in `error.stack`. After `safe_error(error, RuntimeError)`, the error is the same object with no `__context__`, the tag has no marker, and `asyncio.timeout` still gives `TimeoutError`.
- Verified: the second Copilot thread is correct. Probe on 2026-12-10: an error raised in cleanup after a cancellation has `asyncio.current_task().cancelling() == 1` and a `CancelledError` in its `__context__` chain, for `asyncio.timeout` and for `task.cancel()`. When the code raises that `CancelledError` again, the deadline gives `TimeoutError`, and the external cancel gives `task.cancelled() is True`. An error raised after an inner `asyncio.wait_for` timeout also has a `CancelledError` in its chain, but `cancelling() == 0`. So step 5 tests `cancelling()`, not only the chain.
- Verified: baseline in the Planner checkout (macOS, Python 3.12.15, 2026-12-10). `tests/test_harness_codex.py`, `tests/test_harness_span_shape.py` and `tests/test_experiment_errors.py` give `104 passed` (63, 21 and 20 tests). `tests/test_codex_binary.py` gives `1 failed, 19 passed`: the failure is `test_agent_turn_network_access[True]`. The full suite gives `6 failed, 2538 passed, 9 skipped, 87 errors` in about 4.5 minutes. The errors and 5 of the failures are workspace-capture tests whose `real_git` fixture refuses the git of that sandbox. The results depend on the environment, so step 1 records the Implementer baseline.
- Assumed: Romain confirms the cancellation correction with the plan approval. If false, see Safe stop and recovery before step 3.
- Unknown: whether `main` moved after `513c687`. Read-only check: `git log -1 origin/main`. If it moved, merge `main` into the branch before step 1 (`jj-pr-update` skill). The line numbers above can then move; the steps also name each function and test.
- Unknown: whether the Implementer checkout is a `jj` repository. Read-only check: `jj workspace root`. If it fails, run `jj git init --colocate` before the first commit.

## Steps

### Prepare

1. **Record the baseline on the unchanged branch.** In the checkout of `romain.marcadier/codex-private-failure-reports`, before any code change, run `jj new -m "wip: write private reports for failed Codex runs"`, `uv sync --locked --prerelease=allow`, then `uv run pytest -rfE -p no:cacheprovider > ../baseline-suite.txt 2>&1; tail -40 ../baseline-suite.txt` (about 5 minutes) → expect a summary line with the counts, and `FAILED` and `ERROR` lines that name only tests of this environment (for example `test_agent_turn_network_access[True]` and workspace-capture tests that need a real git). Keep `../baseline-suite.txt` outside the repository for step 9.
   Proves: step 9 has a baseline for the design `[suite]` criterion.
2. **Let the fake Codex client fail at each step.** In `tests/conftest.py`, fixture `fake_codex`, add these attributes, each `None` by default:
   - `FakeCodex.start_error`: `__aenter__` raises it.
   - `FakeCodex.thread_error`: `thread_start` raises it.
   - `FakeThread.turn_start_error`: `turn` raises it, before it sets `turn_kwargs`.
   - `FakeCodex.stop_wait`, an `asyncio.Event`: when it is set, `__aexit__` waits for it.
   - `FakeCodex.stop_error`: `__aexit__` raises it after the wait.

   Also add `FakeCodex.stopping`, an `asyncio.Event` (not `None`) that `__aexit__` always sets first, so a test knows when the stop starts.

   Each `raise` line raises the attribute, not a literal. Run `uv run pytest tests/test_harness_codex.py tests/test_harness_span_shape.py tests/test_experiment_errors.py -q -p no:cacheprovider` → expect the same result as before, for example `104 passed`. Commit `test(codex): let the fake Codex client fail at each step`.
   Proves: the fixture change alone does not change the behavior of the existing tests.

### Write the tests first

3. **Add and change the tests, with `src/` unchanged.** Use `MARKER = "sk-CODEX-MARKER"`, and `SECOND_MARKER = "sk-CODEX-SECOND"` where a test needs two markers (`marker2` below). Neither marker contains the other. Read each marker into a variable before it goes into an error, because `error.stack` has source lines. In each test that checks a marker, put the "no marker" asserts first, so that on the unchanged code the test fails there. Add these helpers to `tests/test_harness_codex.py`:
   - `_text(error)`: the same as `tests/test_experiment_errors.py:50` (`str`, `repr`, `__notes__` and `traceback.format_exception`).
   - `_assert_no_marker(marker, error, caplog)`: the marker is not in `_text(error)`, in any `record.getMessage()` or in any `record.exc_text`. No record of an `airedale` logger has `exc_info`.
   - `_report_text(private_report_dir, error_text)`: on POSIX, assert exactly one `codex-run-*.log` file with mode `0600` whose path is in `error_text` after `raw diagnostics in the private file `, and return its text. On Windows (`os.name == "nt"`), assert no file and that `error_text` ends with `; no private file was written`, and return `None`. A test checks the report text only when it is not `None`.
   - `_error_record(caplog)`: the one `ERROR` record of `airedale.harness.codex`, which must start with `Codex eval run failed: `.

   Change these tests in `tests/test_harness_codex.py`:
   - `test_stream_error_before_cap_propagates` becomes `test_stream_error_before_cap_is_kept`. `read_codex_turn` returns the outcome, `outcome.stream_error` is the `TransportClosedError`, and the usage event before it is counted.
   - `test_missing_completion_fails` becomes `test_missing_completion_gives_no_status`. `read_codex_turn` returns an outcome with `status is None` and does not raise.
   - `test_other_interrupt_error_stops_at_once`: use `CodexError(marker)`. Also assert that `outcome.kept_errors` is that error, that one `WARNING` record starts with `Codex interrupt failed (CodexError at `, and that no record has the marker.
   - Remove `test_failed_turn_raises_its_message`. `test_failed_turn_keeps_the_partial_transcript` replaces it.
   - `test_deadline_exits_codex_context`: add the `private_report_dir` argument, and assert that there is no `codex-run-*.log` file after the timeout.

   Add the class `TestCodexFailedRunReport` to `tests/test_harness_codex.py`. Each test uses `_run_fake`, or runs `runner._run_agent(...)` in a task for the cancellation tests:
   - `test_client_start_error_goes_only_to_the_report`: `start_error = TransportClosedError(f"Codex process closed stdout. stderr_tail={marker}")`. Expect a `RuntimeError` whose text starts with `codex could not start (TransportClosedError at `, the marker in the report, and `_error_record` equal to `Codex eval run failed: ` plus the error text.
   - `test_thread_start_error_goes_only_to_the_report`: `thread_error = InternalRpcError(-32603, marker)`. Expect a text that starts with `codex could not create the thread (InternalRpcError at `, `fake_codex.thread.turn_kwargs is None`, and the marker in the report.
   - `test_turn_start_error_goes_only_to_the_report`: `turn_start_error = CodexError(marker)`. Expect a text that starts with `codex could not start the turn (CodexError at `, and the marker in the report.
   - `test_stream_error_keeps_the_partial_transcript`: the stream yields one `commandExecution` item (`_item(...)`), then raises `TransportClosedError(marker)`. Expect that `_run_agent` returns, that `result.error` starts with `codex turn stream failed (TransportClosedError at `, that `result.segments` has the `shell` call, and that the report has the marker.
   - `test_failed_turn_keeps_the_partial_transcript`: one item, one usage event, then `_completed("failed", TurnError.model_validate({"message": marker, "additionalDetails": marker2, "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 502}}}))`. Expect that `str(result.error)` starts with `codex turn failed with status failed; raw diagnostics in the private file `, that the item and the usage are in the result, and that the report has the section `== provider message of the failed turn ==` with `message: ` and the marker, `additional details: ` and the second marker, and `codex error info: {"httpConnectionFailed":{"httpStatusCode":502}}`.
   - `test_failed_turn_without_raw_value_writes_no_report`: `_completed("failed")` with no error. Expect `str(result.error) == "codex turn failed with status failed"`, no file and no `ERROR` record.
   - `test_missing_completion_keeps_the_partial_transcript`: one item and no `turn/completed` event. Expect `str(result.error) == "turn completed event not received"`, the item in `segments`, and no file.
   - `test_stop_error_goes_only_to_the_report`: `_completed()` and `stop_error = CodexError(marker)`. Expect a text that starts with `codex could not stop (CodexError at `, and the marker in the report.
   - `test_interrupt_error_after_the_cap_goes_only_to_the_report`: `max_turns=2`, three usage events, `interrupt_error = CodexError(marker)`. Expect that `str(result.error)` starts with `codex exceeded max_turns=2; raw diagnostics in the private file `, the fixed `WARNING`, and the marker in the section `== other values kept out of the error, the logs and the spans ==`.
   - `test_cap_without_raw_value_keeps_its_text`: the events of `test_cap_interrupts_and_fails`. Expect `str(result.error) == "codex exceeded max_turns=2"` and no file.
   - `test_interrupted_turn_with_probe_note_writes_a_report`: `runner._mcp_probe_notes = [f"stderr of MCP server 'echo' during the metadata probe (last bytes):\n{marker}"]` and `_completed("interrupted")`. Expect that `str(result.error)` starts with `codex turn interrupted; raw diagnostics in the private file `, and the note in the report.
   - `test_interrupted_turn_error_goes_to_the_report` (addition): `_completed("interrupted", TurnError(message=marker))`. Expect the same text as the previous test, and the marker in the provider section.
   - `test_report_contents_and_limit`: `_completed("failed", TurnError(message="x" * 30_000))` after two usage events. Expect the first line `Raw diagnostics of a failed Codex run. They can hold credentials: keep this file private.`, then the lines `model: openai/gpt-5.5`, `failed step: codex turn failed with status failed`, `thread: thread-1`, `turn: turn-1`, `turn status: failed` and `model requests: 2`. Expect also that `"x" * 20_000` is in the text and `"x" * 20_001` is not. POSIX only.
   - `test_report_keeps_the_stream_error_when_the_stream_close_fails` (addition): the stream object raises `CodexError(marker)` from `__anext__` and `CodexError(marker2)` from `aclose()`. Expect a text that starts with `codex turn stream failed (CodexError at `, and both markers in the report.
   - `test_report_write_failure_keeps_the_run_error`: `monkeypatch.setattr(codex_module, "open_private_report", <function that raises OSError(marker)>)`, with `import airedale.harness.codex as codex_module`, and `thread_error = InternalRpcError(-32603, marker)`. Expect one `WARNING` record equal to `Unable to write the private report of the failed Codex run` with no `exc_info`, an error text that ends with `; no private file was written`, the same text in `_error_record`, no marker anywhere, and no file.
   - `test_unsafe_output_directory_writes_no_report` (skipped on Windows): `private_report_dir.chmod(0o755)` and `thread_error` with a marker. Expect the same result as the previous test, with the real helper.
   - `test_cancellation_writes_no_report`: the stream sets an event, then waits forever. The test cancels the task after the event. Expect `asyncio.CancelledError` from `await task`, `task.cancelled()`, no file, and no `ERROR` record.
   - `test_sdk_error_during_cancellation_keeps_the_cancellation` (correction), with the parameters `external` and `deadline`: the same stream and `stop_error = CodexError(marker)`. With `external`, expect `asyncio.CancelledError` and `task.cancelled()`. With `deadline` (`async with asyncio.timeout(0.2)`), expect `TimeoutError`. In both cases, expect no marker in the raised error, the marker in the report, and `_error_record` that starts with `Codex eval run failed: codex turn stream failed (CodexError at `.
   - `test_sdk_error_after_an_inner_timeout_is_not_a_cancellation` (correction): replace `fake_codex.thread_start` with a function that runs `asyncio.wait_for(asyncio.Event().wait(), 0.01)` and raises `CodexError(marker)` in its `except TimeoutError`. Expect a `RuntimeError` (not a `CancelledError`) that starts with `codex could not create the thread (CodexError at `.
   - `test_cancellation_during_cleanup_of_an_sdk_error` (correction): `thread_error = InternalRpcError(-32603, marker)` and `stop_wait = asyncio.Event()`. The test cancels the task after `stopping` is set. Expect `asyncio.CancelledError`, no marker in `_text(raised)`, the marker in the report, and the `ERROR` record.

   Add to `tests/test_harness_span_shape.py`, class `TestCodexRunSpans`, a fixture `real_spans`. Like `span_tree`, it replaces `base.agent`, `base.llm` and `base._mcp_tool_metadata_catalog`, but each `agent` and `llm` decorator runs the function inside `with ddtrace.trace.Span(kind) as span` and keeps the span by kind. It does not replace `llmobs.tool`, so the `llmobs` fixture records the tool span names in `llmobs.tool_spans`. Each test runs `runner.run(...)`:
   - `test_thread_start_error_leaves_fixed_text_on_the_spans`: `thread_error` with a marker. Expect both spans to have `error.message` equal to the run error text, and no marker in `error.message` or `error.stack`.
   - `test_failed_turn_leaves_fixed_text_and_the_transcript_on_the_spans`: one `commandExecution` item, then `failed` with a `TurnError(message=marker)`. Expect that the `agent` span has the fixed `error.message` and no marker in its tags, that the `llm` span has no `error.message`, that an annotation has the `ls` command, and that `llmobs.tool_spans == ["shell"]`.
   - `test_cancellation_during_cleanup_leaves_no_raw_text_on_the_spans` (correction): the scenario of `test_cancellation_during_cleanup_of_an_sdk_error` through `runner.run`. Expect `error.type` `asyncio.exceptions.CancelledError` on both spans, and no marker in their `error.stack`.

   Add to `tests/test_experiment_errors.py`:
   - `test_a_codex_failure_reaches_ddtrace_as_safe_text`, with `fail_fast` as `keep-going` and `fail-fast`. Use `ddtrace_experiment.max_retries = 0` and `run_cell(lambda cwd: CodexRunner(cwd=cwd, codex_factory=fake_codex.factory))`, with `thread_error` with a marker. Expect no marker in `everything_that_ddtrace_has` (and in `_text` of the error that `run_cell` raises with `fail_fast=True`). With keep going, expect the row error message to match `^RuntimeError at codex\.py:\d+$`. With fail fast, expect `str(error)` to match `^Error on record 0: RuntimeError at codex\.py:\d+\n`. Expect also an `ERROR` record with the report path, and the marker in the report.
   - `test_a_codex_deadline_writes_no_report`: a stream that never ends, `run_cell(..., timeout_seconds=0.2)`. Expect the row error type `airedale.experiment.RunTimeoutError`, no `codex-run-*.log` file, and no `ERROR` record of `airedale.harness.codex`.

   Run `uv run pytest tests/test_harness_codex.py tests/test_harness_span_shape.py tests/test_experiment_errors.py -rfE -p no:cacheprovider` → expect no `ERROR` line (no setup or import error) and every new or changed test to fail with an `AssertionError` or an unexpected exception, except these four, which already pass: `test_cap_without_raw_value_keeps_its_text`, `test_cancellation_writes_no_report`, `test_a_codex_deadline_writes_no_report` and `test_deadline_exits_codex_context`. Expect `test_thread_start_error_leaves_fixed_text_on_the_spans`, `test_cancellation_during_cleanup_leaves_no_raw_text_on_the_spans` and `test_other_interrupt_error_stops_at_once` to fail at a "no marker" assert whose message shows `sk-CODEX-MARKER`. Do not commit; keep the output for the PR description.
   Proves: the tests find each defect of the design problem statement on the unchanged code: raw text in the span tags, in the interrupt log line and in a cancellation chain, no report and no partial transcript. The four passing tests guard behavior that must not change.

### Make the change

4. **Change the turn reader.** In `src/airedale/harness/codex.py`:
   - `CodexTurnOutcome` gets `stream_error: CodexError | None = None`, `kept_errors: list[CodexError] = field(default_factory=list)` and `turn_error: Any = None`.
   - `read_codex_turn` gets the keyword `outcome: CodexTurnOutcome | None = None`. It fills that outcome (or a new one) and returns it.
   - In the stream `except CodexError as exc`, before the cap, set `outcome.stream_error = exc`. After the cap, append `exc` to `outcome.kept_errors`. Then `break` in both cases.
   - In the interrupt `except CodexError as exc`, log `logger.warning("Codex interrupt failed (%s)", exception_summary(exc))`, append `exc` to `outcome.kept_errors`, then `break`.
   - On `turn/completed`, also set `outcome.turn_error = error`.
   - Remove the raise of `turn completed event not received`.

   Run `uv run pytest tests/test_harness_codex.py -rfE -p no:cacheprovider -k "TestCodexTurnReader or TestCodexTurnCap"` → expect every test of these two classes to pass, including `test_stream_error_before_cap_is_kept`, `test_missing_completion_gives_no_status` and `test_other_interrupt_error_stops_at_once`. Do not commit: the runner still has the old outcome checks.
   Proves: the reader keeps each raw error for the report and logs only fixed text (the interrupt log line of the design problem statement).
5. **Write the report and the fixed errors in the runner.** In `src/airedale/harness/codex.py`:
   - Imports: `time`, `traceback` and `uuid`; `open_private_report` from `airedale.private_report`; `exception_summary` and `safe_error` from `airedale.safe_log`; `json_dumps_compact` and `json_safe` from `airedale.harness.base`.
   - Constants: the step texts `codex could not start`, `codex could not create the thread`, `codex could not start the turn`, `codex turn stream failed` and `codex could not stop`, and `CODEX_REPORT_VALUE_MAX_CHARS = 20_000`.
   - In `_run_agent`, create `outcome = CodexTurnOutcome()` before the Codex block. Put one `try` around the whole `async with` block, with `except BaseException as error: caught = error` and nothing else in the handler. Set the step before each call: start before `async with`, thread before `thread_start`, turn before `thread.turn`, stream before `read_codex_turn(..., outcome=outcome)`, and stop after it. Keep the thread id and the turn id (`getattr(..., "id", None)`).
   - After the `try`, outside the handler, when `caught` is set:
     - The failure is `caught` if it is an `Exception`. Else it is the first `Exception` in the `__context__` chain of `caught` (a loop with a set of seen ids, no recursion). If there is a failure, write the report and the `ERROR` line for it, with the current step.
     - If `caught` is not an `Exception`, raise `safe_error(caught, RuntimeError)`.
     - If `caught` is an `Exception` and `asyncio.current_task()` is not `None` and its `cancelling()` is more than 0, raise `safe_error(c, RuntimeError)`. Here `c` is the first `CancelledError` in the `__context__` chain of `caught`, or a new `asyncio.CancelledError()` when there is none.
     - Else, raise `RuntimeError(f"{step} ({exception_summary(caught)}){clause}")`.
   - When `caught` is not set, pick the run error in the design order: `codex exceeded max_turns=<n>`, then `codex turn stream failed (<summary of outcome.stream_error>)`, then `turn completed event not received` (status `None`), then `codex turn failed with status failed`, then `codex turn interrupted`. Add the file clause when the run has a raw value, and return the error in `AgentRunResult.error`.
   - The raw values are:
     - the failure, and `outcome.stream_error`;
     - the fields `message`, `additional_details`, `codex_error_info` and `misalignment` of `outcome.turn_error`, when they are set and not empty;
     - each error in `outcome.kept_errors`;
     - each note in `self._mcp_probe_notes`.
   - The writer `_write_codex_private_report` uses the file name `codex-run-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{uuid.uuid4().hex[:8]}.log` and writes these parts in order:
     1. the header line;
     2. `model:`, `failed step:`, `thread:`, `turn:`, `turn status:` and `model requests:` (`none` when there is no value);
     3. `== error (type, message, traceback and cause chain) ==`, with `traceback.format_exception` of the failure, else of the stream error;
     4. `== provider message of the failed turn ==`, with the lines `message: `, `additional details: `, `codex error info: ` and `misalignment: `. A value that is not a string is written with `json_dumps_compact(json_safe(value))`;
     5. `== other values kept out of the error, the logs and the spans ==`, with the stream error when part 3 has another error, each kept error with its traceback, and each probe note.

     It cuts each raw value at `CODEX_REPORT_VALUE_MAX_CHARS`, and opens the file with `os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace")`. For any `Exception`, it logs `Unable to write the private report of the failed Codex run` with `exc_info=False` and returns `None`.
   - The file clause is `; raw diagnostics in the private file <path>` when the writer returns a path, and `; no private file was written` when it returns `None`.
   - Log `logger.error("Codex eval run failed: %s", text)` once for each failed run with a raw value. `text` is the fixed run error text.
   - Module docstring: add the paragraph below after the MCP paragraph.

```text
Failed runs
-----------
Raw text of Codex, of the provider or of a gateway (SDK error messages, the stderr
tail of ``TransportClosedError``, the error of a turn) never goes to the raised
error, a log line or a span. ``CodexRunner._run_agent`` writes it to one private
report (``codex-run-<time>-<id>.log``, see ``airedale.private_report``), logs one
fixed line with the file name, and raises a ``RuntimeError`` with a fixed text:
the step that failed, the type and place of the error, and the file name. A
failure after the turn stream started is returned in ``AgentRunResult.error``, so
the spans keep the partial transcript. A cancellation stays the same object; only
its raw chain is cut.
```

   Run `uv run pytest tests/test_harness_codex.py tests/test_harness_span_shape.py tests/test_experiment_errors.py tests/test_codex_env.py -rfE -p no:cacheprovider` → expect every test to pass. That includes all the tests of step 3, `test_deadline_exits_codex_context` and `test_cap_keeps_partial_transcript` with both parameters.
   Proves: the `[unit]`, `[span]` and `[experiment]` criteria of the design, the two additions, the cancellation correction, and the `codex.py` docstring part of the `[docs]` criterion.
6. **Change the broken-server binary test, then commit.** In `tests/test_codex_binary.py`, `test_broken_mcp_server_fails_before_model_request`:
   - add the `private_report_dir` argument;
   - expect `pytest.raises(RuntimeError, match=r"^codex could not create the thread \(InternalRpcError at ")`;
   - keep the assert `fake_responses[0].requests == []`;
   - expect one `codex-run-*.log` in `private_report_dir` whose text has `required MCP servers failed to initialize` and `echo`.

   Run `uv run pytest tests/test_codex_binary.py -rfE -p no:cacheprovider` (about 30 seconds) → expect every test to pass, except the tests of this file that also failed in step 1. Commit `feat(codex): write private reports for failed Codex runs`. The body says why: raw Codex, provider and stderr text reached the `llm` and `agent` span tags and one log line, and the operator had no report path. Then run `jj diff --git -r @- tests/test_codex_binary.py` → expect changed lines only inside `test_broken_mcp_server_fails_before_model_request`.
   Proves: the two design `[real-binary]` criteria. A required MCP server that does not start still fails before the first model request, and its Codex message is only in the report.
7. **Check the review requirements.** Run these three commands:
   - `rg -n 'logger\.(debug|info|warning|error|exception)\(' src/airedale/harness/codex.py`
   - `rg -n 'exc_info|_stderr_lines|from exc|from error|str\(exc|str\(error' src/airedale/harness/codex.py`
   - `rg -n 'except BaseException|except Exception' src/airedale/harness/codex.py`

   → expect the first command to show exactly four log calls: `Codex ignores built-in tool names` (configuration names), `Codex interrupt failed (%s)` with `exception_summary(exc)`, `Codex eval run failed: %s` with the fixed text, and `Unable to write the private report of the failed Codex run` with `exc_info=False`. Expect the second to show only `exc_info=False`. Expect the third to show the `except BaseException` of the Codex block and the `except Exception` of the writer. Read `_run_agent` and confirm that each `raise` of the fixed error or of `safe_error` is after the `try` statement, not inside the handler.
   Proves: the Reviewer requirements of the design (fixed errors raised outside the handler, no raw log argument, no private SDK attribute), as changed by the cancellation correction.

### Document the behavior

8. **Write the documents, then commit.** Make these changes:
   - `README.md`, section "Private report of a failed run": add `Codex` to the first sentence ("The raw text that pi, the Claude CLI, Codex, a provider or a gateway writes"). Add the **Codex** item below after the **Claude** item. Add `codex-run-<time>-<id>.log` for a Codex run to **File name**. Add "A run timeout or a cancellation alone writes no raw-text report." to **When**. Add "A Codex error then ends with `; no private file was written`." to **Windows**.
   - `README.md`, paragraph "MCP server startup": replace it with the text below.
   - `AGENTS.md`: add the **Codex failed runs** item below after the **Claude failed runs** item. In the **Errors that reach ddtrace** item, replace "The raw text is in the private reports (`pi-run-*.log`, `claude-run-*.log`) and in the error that the runner raises in the process." with "The raw text is in the private reports (`pi-run-*.log`, `claude-run-*.log`, `codex-run-*.log`) and, for Claude, in the error that the runner raises in the process.". Also replace "(the `@agent` span of `DecoratorSpanAgentRunner` and the native ddtrace Claude spans)" with "(the native ddtrace Claude spans)".
   - `src/airedale/private_report.py`, module docstring: replace the text after the first line with the text below.

   The **Codex** item of the README:

```markdown
- **Codex:** as for pi, the raw text never goes to an error message, a log line
  or a span. The error names the step that failed and the type and place of the
  Codex error, for example
  `codex could not create the thread (InternalRpcError at client.py:384)`. One
  log line, `Codex eval run failed: <error>`, gives the file name, because the
  experiment row and the `--fail-fast` error show only the type and the place of
  the error.
```

   The new "MCP server startup" paragraph of the README:

```markdown
**MCP server startup.** For Codex runs, Airedale marks each scenario MCP server
as required (`required = true`), so Codex waits for each server to start before
the first model request. The Codex default startup timeout is 30 seconds for
each startup step (start, `initialize`, `tools/list`). It is not a limit on the
total wait. If a server does not start, the run fails before the model gets the
task. The error that the runner raises, and the `agent` span of the run, have a
fixed text, `codex could not create the thread (<type> at <file>:<line>)`, and
the name of the private report (see
[Private report of a failed run](#private-report-of-a-failed-run)). The Codex
message with the server name is only in that report. The experiment row and the
`--fail-fast` error show only the type and the place of the error (for example
`RuntimeError at codex.py:<line>`). If `timeout_seconds` ends the run first, the
run fails with a run timeout, which does not name the server. Claude runs also
wait for their MCP servers (15 seconds) and fail if a server does not connect.
```

   The **Codex failed runs** item of `AGENTS.md`:

```markdown
- **Codex failed runs:** raw text of Codex, of the provider and of a gateway (SDK error messages, the stderr tail in `TransportClosedError`, the error of a turn, the errors that `read_codex_turn` keeps after the cap, the MCP probe stderr tails) never goes to a raised error, a log line or a tag of the `llm` / `agent` span. One `try` in `CodexRunner._run_agent` covers the `AsyncCodex` block. A failed run with a raw value writes `codex-run-<time>-<id>.log` through `open_private_report`, logs one line `Codex eval run failed: <error>`, and raises (after the `try`, not in the handler) a `RuntimeError` with a fixed text: the step (`codex could not start`, `codex could not create the thread`, `codex could not start the turn`, `codex turn stream failed`, `codex turn failed with status failed`, `codex could not stop`), the `exception_summary()` text, and `; raw diagnostics in the private file <path>` or `; no private file was written`. A failure after the turn stream started is returned in `AgentRunResult.error`, so the spans keep the partial transcript. A cancellation leaves as the same object through `safe_error` (its raw chain is cut); when an SDK error and a cancellation meet, the report is written and the cancellation wins if the task is being cancelled (`Task.cancelling()`). A failed interrupt logs `Codex interrupt failed (<type> at <file>:<line>)`. `tests/test_harness_codex.py`, `tests/test_harness_span_shape.py` and `tests/test_experiment_errors.py` assert each output.
```

   The new text of the `private_report.py` docstring, after its first line:

```text
Pi, Claude and Codex runs use it. A raw value of a provider, a gateway, a CLI or a model (stderr, error text) can hold
credentials, so a failed run writes it here, and the error or the log line gives the name of the file.

* **Pi and Codex:** the raw text never goes to an error message, a log line or a span.
* **Claude:** the Airedale log line, the logs of the Claude Agent SDK, the progress text of an error result and of an
  ``api_retry`` message, and the ``ddtrace`` experiment records have no raw text. The raised error and the native
  ``ddtrace`` Claude spans still have it (accepted, see ``README.md``).
```

   Commit `docs: describe the private report of failed Codex runs`. Then run `grep -n "codex-run-" README.md AGENTS.md src/airedale/private_report.py src/airedale/harness/codex.py` and `grep -n "keep the Codex message" README.md`, and `grep -n "span of .DecoratorSpanAgentRunner. and the native" AGENTS.md`, and read the changed text → expect the first command to match in each of the four files, and the other two commands to print nothing. Expect the text to give the file name, the fixed error texts, the no-report rule for a run timeout or a cancellation alone, and the Windows clause.
   Proves: the design `[docs]` criterion. The README no longer says that the Codex error or the `agent` span keeps the Codex message.
9. **Run the local checks.** Run `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest -rfE -p no:cacheprovider > ../final-suite.txt 2>&1; tail -40 ../final-suite.txt` (about 6 minutes in total) → expect the first three commands to pass. Expect the `FAILED` and `ERROR` lines to name the same tests as in `../baseline-suite.txt`, and the passed count to be higher than in step 1.
   Proves: the design `[suite]` criterion on this machine: no new failure compared with `main`.

### Remove the design and plan files

10. **Remove the planning documents.** Remove `_docs/design.md` and `_docs/plan.md` in one commit `chore: remove the planning documents` → run `jj diff --stat -r @-` → expect only the two removed files in that commit. Do not push it alone: step 11 pushes it.
    Proves: the merged PR holds only the product change, and the CI that step 11 starts runs on the final head.

### Push the final head

11. **Push the final head and report its check state.** Run `jj bookmark set romain.marcadier/codex-private-failure-reports -r @-`, then `jj git push -b romain.marcadier/codex-private-failure-reports`. Then run `jj log -r @- --no-graph -T commit_id` and `gh pr view 93 --json headRefOid,files,statusCheckRollup --jq '{head: .headRefOid, files: [.files[].path], checks: [.statusCheckRollup[] | {name: (.name // .context), state: ([.conclusion, .state, .status] | map(select(. != null and . != "")) | first)}]}'` → expect `head` to equal the local commit ID. Expect `files` to be exactly `AGENTS.md`, `README.md`, `src/airedale/harness/codex.py`, `src/airedale/private_report.py`, `tests/conftest.py`, `tests/test_codex_binary.py`, `tests/test_experiment_errors.py`, `tests/test_harness_codex.py` and `tests/test_harness_span_shape.py`, with no `_docs/` file. Expect `checks` to list the checks of that head with their current state (some can still be pending). Put the head and the `checks` list in the hand-off, without a wait (no `gh pr checks --watch`).
    Proves: the PR head is the head that steps 5 to 9 proved, with only the product files. The Reviewer checks the Linux CI result and the `test-windows (py3.13)` result (the Windows branch of the report tests) in the PR readiness audit for this head. If `checks` already shows a failed check that this PR causes, fix it in a new commit and run this step again: the reported head must be the head of the PR.
12. **Update the PR description and answer the Copilot threads.** Load the `jj-pr` and `gh` skills. Keep the title `feat(codex): write private failed-run reports for failed Codex runs`. Write why before what:
    - why: raw text in the span tags and in one log line, and no report path for the operator;
    - what: the report, the fixed texts, the partial transcript and the cancellation rule;
    - the behavior changes: the `thread_start` error text, and the row `RuntimeError at codex.py:<line>`;
    - a review guide for each commit;
    - the step 3 result: which tests failed on the unchanged code, and at which assert.

    Run `gh pr edit 93 --body-file <file>`. Reply in the two Copilot threads (`gh api repos/DataDog/airedale/pulls/93/comments/4860801800/replies -f body=...` and the same for `4860801862`) with the commit and the tests that cover each finding. Then run `gh pr view 93 --json body,headRefOid` → expect the body to have the step 3 result and the same head as step 11, no private issue key and no `Stacking` heading. Expect `gh api repos/DataDog/airedale/pulls/93/comments --jq '[.[] | select(.in_reply_to_id == 4860801800 or .in_reply_to_id == 4860801862)] | length'` to print `2`.
    Proves: the reviewer sees the behavior changes and the test evidence, both Copilot findings have an answer, and the proved head of step 11 does not change.

## Safe stop and recovery

- **Safe stop points.** Stop only between steps. Steps 1 and 3 to 5 make no commit. Each commit passes its own tests. The PR stays a draft, so a stop leaves `main` unchanged. A stop after step 10 and before step 11 leaves only unpushed commits.
- **Undo a step.** Run `jj abandon <change id>` on the commit of the step. The commits before it stay valid.
- **Signed commits.** `jj git push` signs the commits. If signing fails, do not push unsigned commits: stop and report to the Delivery Lead.
- **Romain does not confirm the cancellation correction.** The Delivery Lead tells the Implementer before step 3. Then:
  - in step 5, catch `Exception` only, let other exceptions leave unchanged, and raise the fixed error for each ordinary exception, also during a cancellation (the design text);
  - in step 3, leave out the four correction tests, and add `test_sdk_error_during_cancellation_raises_the_fixed_error`: an external cancel and `stop_error` with a marker give a `RuntimeError` that starts with `codex turn stream failed (CodexError at `, and a report;
  - in step 7, expect `except Exception` in place of `except BaseException`;
  - in step 8, leave out the cancellation sentence of the `AGENTS.md` item;
  - list the two Copilot threads under `Follow-up:` in the hand-off, and do not answer them in step 12.
- **A step 3 test passes on the unchanged code and is not one of the four that are expected to pass.** Stop and report to the Delivery Lead with the output: the test does not detect its defect, or a design premise is false.
- **Step 3 has an `ERROR` line (setup or import).** Fix the test code, not `src/`, and run step 3 again.
- **A test of step 3 still fails after step 5.** Compare the failure with the step 5 rules. If the test expects a text that the design does not give, stop and report to the Delivery Lead. Do not change an expected text of the design.
- **`test_deadline_exits_codex_context` or a cancellation test of step 3 fails after step 5.** The cancellation rule is wrong: check that the handler only keeps `caught`, and that a `CancelledError` leaves as the same object. Do not change these tests.
- **An existing test fails after a step.** Fix the code, not the assertion. The only allowed test changes are the ones in steps 2, 3 and 6.
- **A red check that this PR did not cause** (for example a test that also fails on `main`). Do not fix it here. Report it to the Delivery Lead as a follow-up, with the job link.
- **The Codex or ddtrace pin changes on `main` during the work.** Do not change pins in this PR. Merge `main` into the branch, then run steps 5, 6 and 9 again, because the error texts and the span tags depend on these packages.
