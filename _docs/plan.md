# Plan: one rule for tool output and tool error text in rows and spans

## Execution brief

- **Goal:** apply one rule to the tool calls of Claude, Codex and pi, in the experiment row `tool_calls` and in the `tool` spans that Airedale makes. The tool output (`result`) stays as it is. The tool error (`error`) is only a fixed marker. Add the offline tests, and make `README.md` and `AGENTS.md` say the same rule.
- **Pull request title:** `fix(harness): raw tool error text reaches tool spans and rows`. Reason: `CONTRIBUTING.md:137-140` asks the title of a fix to name the bug, not the fix.
- **Base:** `main` at `79fb5cd`. No dependency, configuration or CI change.
- **Branch:** `romain.marcadier/fixed-tool-error-markers` (the `$USER/` prefix of the `DataDog` organization). The run that opens the draft pull request uses this name. In the commands below, `<B>` is the head branch name and `<N>` is the number of the draft pull request; step 1 reads both from GitHub.
- **Version control:** the repository rules say `jj` only, never a `git` command that changes the repository (`AGENTS.md:876-883`). The agent checkout is a Git worktree, not a `jj` repository, so step 1 makes it a colocated `jj` repository on the pull request head. Each later step makes one `jj commit`. Step 9 moves only the bookmark `<B>` and pushes only that bookmark. Read-only `git` commands (`git worktree list`, `git ls-files`) are allowed.
- **Runs:** one Implementer run after Romain approves the plan: steps 1 to 10, in the checkout of that run. No run waits for CI. The Reviewer reads CI for the final head SHA in its readiness report.
- **Riskiest step:** step 2. The shared guard sends each value that is not in the marker list as `tool_error`. If an engine makes a fixed marker that the list does not have, its text changes and no error shows it. Steps 2 to 5 add a test for each marker that an engine makes, so a missing marker fails a test.
- **Time:** about 5 hours 15 minutes. Step 1: 15 minutes. Step 2: 1 hour. Step 3: 45 minutes. Step 4: 1 hour. Step 5: 30 minutes. Step 6: 30 minutes. Step 7: 45 minutes. Step 8: 15 minutes (the full test suite takes about 3 minutes). Steps 9 and 10: 15 minutes. One push, which needs Romain at the machine for the GPG signature.
- **Done when:** each row of "Acceptance check map" passes on macOS, `_docs/plan.md` is no longer on the branch, and the pull request head on GitHub is the signed head that step 9 pushed.

## The rule and the reason for each choice

The rule applies to each engine (Claude, Codex, pi), to the row `tool_calls`, and to the `tool` spans that Airedale makes (Codex and pi). It applies to successful runs and to failed runs.

1. `result` is the output that the agent got from the tool, for a successful call and for a failed call. Airedale sends it without change and without a size limit. `arguments` also stay as they are (the model wrote them).
2. `error` is `None` for a successful call. For a failed call, it is one fixed marker from a closed list. It never contains text that a tool, an MCP server, an SDK or a provider wrote.
3. An error message that an engine reports apart from the tool output does not go to a row or a span. Today the only such message is the Codex MCP `error.message`.
4. The metadata of a tool call keeps its current fields (ids, names, statuses from fixed enums, counts, durations). Only an `error` key in it is removed, so that the marker is the only failure text.

### Tool output: kept, also for a failed call, with no size limit

- Romain already decided that the span input and output of a failed run are experiment content, traced as for a successful run, and that only raw diagnostics go to private reports ([his reply on DataDog/airedale#51](https://github.com/DataDog/airedale/pull/51#discussion_r4523920206)). The tool output is the content that the agent got, so the same rule keeps it. Observed: the test `tests/test_harness_pi_spans.py:747-756`, from the same pull request, pins that the span output of a failed tool does not change while its error tag has a fixed text.
- The same output is already in the agent transcript (`src/airedale/harness/base.py:214-224,279`) and in the input of later pi `llm` spans (`src/airedale/harness/pi_spans.py:339-347`). If only `result` lost the text, the text would still go to LLM Observability.
- A failed output is not more sensitive than a successful one: a successful `cat` of a credential file sends more. A rule that removes only the failed output gives no protection, and it removes the most useful debug data.
- No size limit: a limit controls size, not privacy. `ddtrace` 4.17.3 already replaces the input and the output of a span event of 5 MB or more with a fixed "dropped" value, and keeps the metadata and the error (`ddtrace/llmobs/_writer.py:1204-1218,1235-1240`; default `5_000_000` in `ddtrace/internal/evp_proxy/constants.py:12`). No data shows that the size of a row or a span is a problem today, so a limit chosen now would be a guess. The private report of a failed pi run keeps its own limit of 8,192 bytes (`src/airedale/harness/pi.py:999`).

### Tool error: one closed marker list for all engines

- Claude, the Codex built-in tools and the pi spans already use fixed markers (`src/airedale/harness/claude.py:686-716`, `src/airedale/harness/codex.py:745-806,865-897`, `src/airedale/harness/pi_spans.py:783-788`). Two places copy raw text: the Codex MCP `error.message` (`codex.py:853`) and the pi row `error` (`pi.py:1951,1975`).
- **Codex MCP:** the call gets `mcp_tool_failed` when Codex reports an `error` or the status `failed`. Reason: in Codex 0.177.4, an MCP result with `isError` has the status `failed`, a result and no `error`; a call that did not complete has the status `failed`, no result, and an `error` whose message Codex wrote (`codex-rs/core/src/mcp_tool_call.rs:1267-1276` at the tag `rust-v0.177.4`). Today the first shape gets no marker, and the second shape copies the message. The message is a diagnostic in the sense of Romain's rule, so Airedale does not copy it. A result, when there is one, stays in `result`.
- **Pi rows:** the row gets `tool call failed`, the same text as the error tag of the span (`pi_spans.py:787`). Reason: the failed output is already in `result`. The copy in `error` only repeats it in a field that must be fixed, and with the change the row and the span agree.
- **Other markers:** they do not change. Reason: no code reads the text of `error` (`ToolCallsEvaluator` reads only `name`, `src/airedale/scoring/deterministic.py:172-198`; the summary counts the calls, `src/airedale/summary.py:74-76`; the judge reads only `answer`, `src/airedale/scoring/rubric.py:248-253`). So a rename gives no gain, and it changes existing rows.
- **One shared guard:** `tool_error_marker()` runs at each output: the row (`AgentToolCall.to_record()`), the base tool span (`_emit_tool_span()`) and the pi tool span (`PiSpanRecorder.close_tool()`). It sends any value that is not in the list as `tool_error`. Reason: the rule must apply before `ddtrace` gets the data. The row is the task output as Airedale returns it (`ddtrace/llmobs/_experiment.py:2186-2205`), so a span processor cannot change it, and the span error field is built from the span tags (`ddtrace/llmobs/_llmobs.py:561-566`). A guard at the output also covers a future builder that does not follow the rule.

### Transcript copies: same rule, no code change

`_tool_result_entry()` (`base.py:214-224`) and the input of the pi `llm` spans (`pi_spans.py:339-347`) copy the tool output as it is in `result`, and never copy the `error` field. So they already follow the rule. The copy is the same text as `result`, also for a failed call: when the output of a failed tool contains error text that the tool or the engine wrote, the transcript contains that text too. The rule only keeps the separate `error` field out of the transcript. Reason to keep them as they are: they are the same content as `result`. A different rule there would hide a text in one place and show it in another place. Steps 2 and 3 add tests that pin "the output: yes; the value of the `error` field: no" for the transcript.

### Python checks: no separate handling

A `python` check gets a deep copy of the task output (`src/airedale/scoring/deterministic.py:398-402`). The task output is `HarnessResult.to_output_data()` (`src/airedale/experiment.py:567`, `src/airedale/types.py:261-273`). Its `tool_calls` comes only from `AgentToolCall.to_record()` (`base.py:718`, `claude.py:197`). So a check gets the same values as the row. Observed on 2026-12-22: a check that reads `tool_calls[0].error` gets the raw text today. After the change, it gets the marker. A check cannot get the raw Codex MCP message any more. This is the intended result of the rule.

### Documentation boundary

- `README.md:74` (pi) is about the raw text about a failed run (stderr, error messages, request IDs, `README.md:69-72`), not about tool output. The bullet changes to say so, and links the new section.
- `README.md:79-80` (Codex) loses "MCP tool error text can still appear in tool spans", because step 3 removes that text.
- `README.md:104-115` (Claude) gets one sentence: the native `ddtrace` Claude spans can show raw tool output and raw tool error text. Airedale makes no tool span for Claude, and does not control those spans.
- A new README section, "Tool output and tool errors", gives the rule and the marker table. `AGENTS.md` gets the same rule as an invariant, because `AGENTS.md` is the contract that each module must follow (`AGENTS.md:3-6`).

### Not chosen

- **Remove or replace `result` for each call:** not chosen. It removes the main debug value of the tool spans, and it is in conflict with Romain's rule. The transcript and the pi `llm` inputs would still have the text unless they also lose it, and the native Claude spans keep it in all cases.
- **Remove `result` only for failed calls:** not chosen, because it gives no protection and it removes debug data (see above).
- **Cut `result` to a size limit now:** not chosen, because it is a size control, not a privacy control, and no size data exists yet.
- **Write the Codex MCP error message to a private report:** not chosen, because a successful run writes no private report today (`README.md:98-100`). A report for tool errors is a new feature, out of scope.
- **One new marker vocabulary for all engines:** not chosen, because no consumer reads the marker text, so a rename only changes existing rows.

## Starting conditions

- Verified: `main` is at `79fb5cd37dc86e0de53757768dedbfd8982c5470` and pins `ddtrace==4.17.3`, `claude-agent-sdk==0.2.193` and `openai-codex==0.177.4` (`git rev-parse origin/main`, `pyproject.toml:22,25,26`, 2026-12-22). The installed Codex binary reports `codex-cli 0.177.4`.
- Verified: on macOS at `79fb5cd`, `uv run ruff format --check .` (108 files), `uv run ruff check --no-fix .` and `uv run pyright` report no error, and `uv run pytest -q -p no:cacheprovider` gives `3014 passed, 89 skipped in 186.11s` (2026-12-22). The five harness test files alone give `965 passed`.
- Verified: no pull request is open on `DataDog/airedale` (`gh pr list --state open` gives `[]`), and the repository is public (`gh repo view --json visibility`), 2026-12-22.
- Verified: the current behavior, with temporary probe tests that were not kept (2026-12-22):
  - Codex, through `CodexRunner.run` with the `fake_codex` fixture: an MCP item with `error.message` puts that message in the row `error` and in the tool span `metadata.error`. An MCP item with the status `failed` and a result gives `error: null`. The agent transcript does not contain the message.
  - Pi, through `PiRunner.run` with the `fake_pi` and `fake_span_llmobs` fixtures: a failed `ls` call puts the raw output in the row `result` and in the row `error`, and `tool call failed` in the span error tag and in `metadata.error`. The span output is the raw output.
  - Claude, through `ClaudeRunner.run` with `_claude_runner(path=2, messages=...)` (`tests/test_harness_claude.py:287-302`): a failed `mcp__apm__search` result gives the name `mcp.apm.search`, the raw content in `result` and `tool_error`. A successful `Bash` result gives `error: null`. A failed `task_notification` gives `claude.nested_agent`, the summary in `result` and `task_failed`.
  - Python check, through the `run_cell` fixture (`tests/conftest.py:425-470`) with a `DecoratorSpanAgentRunner` subclass: the check and the row get the raw `error` text.
- Verified: only `AgentToolCall.to_record()` builds rows (`rg -n 'to_record' src/airedale` gives `base.py:108,718` and `claude.py:197`). A pi tool span gets its error only through `PiSpanRecorder.close_tool()` (`pi_spans.py:513,715,788,790-799`).
- Verified: the Codex 0.177.4 MCP shapes of "Tool error" above (`codex-rs/core/src/mcp_tool_call.rs:1267-1276` and `codex-rs/protocol/src/protocol.rs:3219-3226` at the tag `rust-v0.177.4`). The Python schema matches: `error: McpToolCallError | None` with `message: str`, `result: McpToolCallResult | None`, and `status` in `inProgress`, `completed`, `failed` (`openai_codex/generated/v2_all.py:2943-2973,5897-5950`).
- Verified: `pi_spans.py` already imports from `airedale.harness.base` (`pi_spans.py:82-90`), so an import of `tool_error_marker` there adds no import cycle.
- Verified: a scratch copy of the step 2 change (the guard in `to_record()` and `_emit_tool_span()`), applied and then removed on 2026-12-22, passes `tests/test_harness_span_shape.py`, `test_harness_codex.py`, `test_harness_pi.py`, `test_harness_pi_spans.py`, `test_harness_claude.py`, `test_experiment_evaluators.py`, `test_experiment.py` and `test_deterministic.py` (`1120 passed`). So no existing test reads a raw error text through a row or a base tool span.
- Verified: three tests pin the raw pi row error and change in step 4: `tests/test_harness_pi.py:313`, `:679` and `:1311` (`... .error == "boom"`). No test covers `exit_code=<n>`, `collab_agent_failed`, `dynamic_tool_failed` or the Codex MCP error (`rg` in `tests/`, 2026-12-22).
- Verified: the agent checkout is a Git worktree of a shared bare repository, on a dedicated `agent/...` branch at `main`, and it is not a `jj` repository: `jj workspace root` gives `There is no jj repo in "."`, and `git worktree list` lists the shared bare repository and one worktree for each agent checkout (Implementer feasibility check and Planner read, 2026-12-22).
- Verified: `jj` 0.48.0. A probe on 2026-12-22 used an isolated copy of that bare repository, with a local bare repository as `origin` and a branch `romain.marcadier/probe-pr` whose head adds `_docs/plan.md`. The shared repository did not change. In a worktree of the copy:
  - `jj git init --colocate` worked, with the warning `Initialized a new colocated jj repo inside a Git worktree`.
  - `jj git fetch --remote origin --branch <B>` and `jj bookmark track <B> --remote=origin` (message `Remote bookmark already tracked`) worked, and `jj new <B>` started a change whose parent is the pull request head.
  - `jj commit -m "<subject>" -m "<body>"` kept the body as a second paragraph.
  - After the commits, `jj bookmark move <B> --to @-` printed `No bookmarks to update`, because the user configuration advances `romain.marcadier/*` bookmarks on commit (`experimental-advance-branches.enabled-branches = ["glob:romain.marcadier/*"]`, `jj config list`). The Implementer probe used the name `draft`, and that bookmark did not advance. So step 9 always runs the explicit move.
  - `jj log -r '<B>@origin..<B>'` listed exactly the new commits, and `jj git push --remote origin --bookmark <B>` printed `bookmark: <B> [move forward from <old> to <new>]`. The remote branch then had the commit of the local bookmark.
  - `jj` also wrote `refs/heads/<B>` in the shared bare repository (the export of a colocated repository). So a Git worktree that has `<B>` checked out would see its branch move under it. Step 1 checks that no worktree has it.
- Verified: the user `jj` configuration signs commits on push (`revsets.git-sign-on-push = "~signed() & mine()"`, `signing.backend = "gpg"`, `jj config list`, 2026-12-22), so the commit IDs change when step 9 pushes. The probe push turned signing off with `--config` and did not test the signature. The plan of [DataDog/airedale#104](https://github.com/DataDog/airedale/pull/104) used the same flow (colocated `jj` in the agent worktree, bookmark move, push of one bookmark; `_docs/plan.md` at commit `a378897`, its steps 1 and 10), and the 6 commits of that pull request are `verified: true` on GitHub (`gh api repos/DataDog/airedale/pulls/104/commits`, 2026-12-22).
- Verified: `uv sync --frozen` installs the locked environment in a fresh checkout at `79fb5cd` (Planner checkout, 2026-12-22).
- Verified: the `jj`, `git` and `gh` commands of steps 1 and 9 work as written (2026-12-22):
  - In a second isolated probe, with `<B>` = `romain.marcadier/fixed-tool-error-markers` and a draft head that adds `_docs/plan.md`, each `jj` and `git` command of steps 1 and 9 ran as written. The worktree check printed `0` with exit status `1`. The union `<B> | <B>@origin` printed one commit ID. `jj status` printed `The working copy has no changes.` The range of step 9 listed only the new commits, and the push printed `move forward`. `jj new <B> main` made a merge commit with 2 parents (the Assumed condition below uses `main@origin`, a remote bookmark revision of the same kind as the `<B>@origin` of the union check). The shared repository did not change.
  - The `gh` commands of steps 1 and 9, run on [DataDog/airedale#104](https://github.com/DataDog/airedale/pull/104), print the head commit, the draft flag and the files, one `verified` value for each commit, and one `<subject><TAB>true` line for each commit. The same signature filter without the parentheses around `(.commit.message | split("\n")[0])` stops with `expected an object but got: string` (exit status `1`).
- Assumed: the draft pull request is open, its head branch is `romain.marcadier/fixed-tool-error-markers`, its commits on `main` change only `_docs/plan.md`, and `_docs/plan.md` on its head has the approved sha256. Step 1 reads the real name and number. If the name is different, use the real name as `<B>` in each command.
- Verified: an Implementer run of an earlier version of this plan made the commits of steps 2 to 7 (six local commits, not pushed) in its colocated `jj` checkout, on the draft pull request head `fc3404433f6c8b98b219f6b2b4b3643b9a8c82f0`. With them, `uv run pytest -q -p no:cacheprovider` gave `3043 passed, 89 skipped`, and ruff and both pyright runs were clean. The run stopped before step 9, because the earlier README text said that transcripts never contain tool error text (Implementer report on the issue, 2026-12-23). That version and this plan differ only in documentation text, so these commits stay valid: "Resume from the earlier local commits" in "Safe stop and recovery" keeps them.
- Verified: the resume path works with `jj` 0.48.0 (isolated probe, 2026-12-23; the shared repository did not change). After the remote branch moved forward by one commit that changes only `_docs/plan.md`, `jj git fetch --remote origin --branch <B>` made the local bookmark `<B>` conflicted, as expected. `jj rebase -s 'roots(<old head>..@)' -d '<B>@origin'` moved the local commits with no conflict, and `jj bookmark set <B> -r @-` resolved the bookmark. An edit in the working copy followed by `jj squash` changed the last commit and kept its description, when the working copy had no description. When the working copy has a `wip:` description (the rule of the user instructions before an edit), a plain `jj squash` asks for a combined description in an editor and fails with `JJ_EDITOR=false` (Implementer probe, 2026-12-23). `JJ_EDITOR=false jj squash --use-destination-message` in that state exits with status `0`: the parent keeps its subject and its body, the working copy becomes a new empty change with no description, and `jj status` prints `The working copy has no changes.` (Planner probe, `jj` 0.48.0, 2026-12-23). The other `jj` commands of this plan that can write a description also open no editor: `jj commit -m`, `jj describe -m`, `jj revert -r <change> -B @` and `jj new` with 2 parents each exit with status `0` with `JJ_EDITOR=false` (same probe). Then `jj log -r '<B>@origin..<B>'` listed only the local commits, and `jj git push --dry-run` printed `move forward`.
- Assumed: Romain approved this plan on the issue, and the issue lists it under `## Current documents` with the same sha256 as `_docs/plan.md` on the draft pull request head. Step 1 checks it.
- Assumed: Romain is at the machine when step 9 pushes (GPG signature). If the signature fails, follow "Safe stop and recovery".
- Assumed: no other pull request changes the files of this plan before the merge. If one does, run `jj git fetch --remote origin --branch main`, then merge `main` into the branch with `jj new <B> main@origin` (a merge commit with 2 parents, not a rebase), then do step 8 again.

## Contract of new code

All new code is in `src/airedale/harness/base.py`.

```python
#: Fixed failure markers that a tool call can carry in ``error`` (all engines).
TOOL_ERROR_MARKERS: frozenset[str] = frozenset(
    {
        "tool_error",  # Claude: a tool result marked as an error; also the fallback
        "task_failed",  # Claude: a nested agent that failed
        "failed",  # Codex: shell or apply_patch
        "declined",  # Codex: shell or apply_patch
        "mcp_tool_failed",  # Codex: MCP call
        "collab_agent_failed",  # Codex: collab agent call
        "dynamic_tool_failed",  # Codex: dynamic tool call
        "tool call failed",  # pi: rows and spans
        "tool did not run",  # pi: rows
        "tool did not finish",  # pi: rows and spans
        "tool started again before it ended",  # pi: spans
    }
)
#: Marker sent for a value that is not a known marker.
TOOL_ERROR_FALLBACK: str = "tool_error"
_EXIT_CODE_MARKER = re.compile(r"exit_code=-?[0-9]{1,20}", re.ASCII)


def tool_error_marker(error: object) -> str | None:
    """Return the fixed marker that rows and spans can show for ``error``."""
```

1. **Signature or shape:** as above. `TOOL_ERROR_MARKERS` has exactly these 11 strings. The Codex shell form `exit_code=<n>` (`codex.py:751-752`) is accepted when `_EXIT_CODE_MARKER.fullmatch(error)` matches: `exit_code=`, an optional `-`, then 1 to 20 ASCII digits.
2. **Limits:** `None` and the empty string `""` give `None` (no error), as `if tool_call.error:` at `base.py:554` does today for the values that the builders make (`str | None`). A value whose type is exactly `str` (`type(error) is str`) gives the same value when it is in `TOOL_ERROR_MARKERS` or matches the `exit_code` form. Each other value gives `TOOL_ERROR_FALLBACK`: other text, an `exit_code` form with more than 20 digits, a `str` subclass, and each value of another type (for example `0`, `False`, a mapping or an exception). So a builder bug shows as a failure, not as a success. The function does no truth test on a value that is not an exact `str`, and never calls `str()`, `repr()` or another method of such a value.
3. **Errors:** none. The function does not raise for any input, and it has no state.
4. **Memory and size:** no copy. The result is the input string or a module constant. A long input costs one hash and at most 31 characters of regular-expression work, because the pattern is anchored and bounded.
5. **Concurrency:** a pure function and immutable constants. It is safe from each thread and each task at the same time.

Changed behavior of existing code (the signatures do not change):

- `AgentToolCall.to_record()`: `"error"` is `tool_error_marker(self.error)`. `"metadata"` is `json_safe(self.metadata)` without an `"error"` key (the key is removed when a builder set one). `"name"`, `"arguments"` and `"result"` do not change.
- `_emit_tool_span()`: removes an `"error"` key from the copied metadata, then sets `metadata["error"] = marker` only when the marker is not `None`. `input_data` and `output_data` do not change.
- `PiSpanRecorder.close_tool(tool_id, end_ns, *, error=None)`: the first line is `error = tool_error_marker(error)`. The rest does not change.
- `_codex_mcp_tool_call()` (`codex.py:845`): `error` is `"mcp_tool_failed"` when `getattr(item, "error", None) is not None` or `_enum_value(getattr(item, "status", None)) == "failed"`, else `None`. Keep `getattr` with a default, as the rest of the function does, so that an item without these fields (for example a test `SimpleNamespace`) does not raise `AttributeError`. `result` and `metadata` do not change.
- `_PiEventCollector._nested_call()` and `_PiEventCollector._tool_call()` (`pi.py:1948,1967`): `error` is `"tool call failed"` when `execution.is_error`. The branches `tool did not run` and `tool did not finish` do not change. `result` does not change.

## Documentation text

New `README.md` section, after "Private report of a failed run" and before `### Windows support` (`README.md:116`):

```markdown
### Tool output and tool errors

Each tool call of a run is in the `tool_calls` list of the experiment row. Codex and pi runs
also get one `tool` span for each tool call. Airedale uses the same rule for Claude, Codex and
pi, for successful and for failed runs:

- **Tool output** (`result` in the row, the output of the `tool` span): the output that the
  agent got from the tool, for a successful call and for a failed call. It is experiment
  content, as the answer is. Airedale sends it without change and does not make it shorter.
  It can contain data that the agent read (for example a file with a credential) and error
  text that the tool or the engine wrote. `ddtrace` drops the input and the output of a span
  event of 5 MB or more (`DD_LLMOBS_EVENT_SIZE_BYTES`).
- **Tool error** (`error` in the row, `metadata.error` of the `tool` span, and the error
  tag of a pi `tool` span): empty for a successful call. For a failed call, one fixed marker from the table below. It
  never contains text that a tool, an MCP server, an SDK or a provider wrote. Airedale sends
  any other value as `tool_error`.
- **Codex MCP calls:** when Codex reports an error message for an MCP call (for example for
  a transport failure or a timeout), Airedale does not send the message, and the call gets
  `mcp_tool_failed`. When the MCP server returned an error result, that result stays in
  `result`.
- **Transcripts** (the output of the `agent` span, and the input of the pi `llm` spans)
  copy the tool output as it is in `result`. So the output of a failed call can contain
  error text that the tool or the engine wrote. Transcripts never copy the `error` field.
- **Python checks** get the same `tool_calls` as the row.
- **Claude:** Airedale makes no `tool` span for Claude. The native `ddtrace` Claude spans do
  not follow this rule: they can contain raw tool output and raw tool error text.

| Engine | Markers in `error` |
|--------|--------------------|
| Claude | `tool_error` (a tool result marked as an error), `task_failed` (a nested agent that failed) |
| Codex | `failed`, `declined` and `exit_code=<n>` (shell); `failed` and `declined` (`apply_patch`); `mcp_tool_failed`; `collab_agent_failed`; `dynamic_tool_failed` |
| Pi | `tool call failed` and `tool did not finish` (rows and spans); `tool did not run` (rows); `tool started again before it ended` (spans) |
```

`README.md:74` becomes:

```markdown
- **Pi:** the raw text about a failed run never goes to an error message, a log line or a
  span. Tool output and tool errors follow [Tool output and tool errors](#tool-output-and-tool-errors).
```

`README.md:79-80` becomes:

```markdown
- **Codex:** as for pi, raw run-failure diagnostics never go to an error message,
  a log line or a span. Tool output and tool errors follow
  [Tool output and tool errors](#tool-output-and-tool-errors).
```

In `README.md:104-106`, after "Romain accepted this.", add: `The native Claude spans can also show raw tool output and raw tool error text (see [Tool output and tool errors](#tool-output-and-tool-errors)).`

In `AGENTS.md:446`, the sentence "Raw text of pi never goes into an error, a log line or a span (see "Raw values of a failed run" below)." becomes "Raw text of pi about the run never goes into an error, a log line or a span (see "Raw values of a failed run" below); tool output and tool errors follow "Tool output and tool errors" in section 9."

New last bullet of `## 9. Conventions & invariants` in `AGENTS.md` (`AGENTS.md:887-896`):

```markdown
- **Tool output and tool errors (all engines):** `AgentToolCall.result` and `arguments` are
  experiment content: rows (`AgentToolCall.to_record()`), `tool` spans (`_emit_tool_span()`,
  `PiSpanRecorder`) and transcripts copy them without change and without a size limit, for a
  successful and for a failed call (so a failed output can contain error text that the tool
  wrote). No transcript copies `AgentToolCall.error`. `AgentToolCall.error` is `None` or a fixed
  marker of `TOOL_ERROR_MARKERS` (or `exit_code=<n>`) in `harness/base.py`.
  `tool_error_marker()` runs at each output (`to_record()`, `_emit_tool_span()`,
  `PiSpanRecorder.close_tool()`) and sends any other value as `tool_error`; an `error` key in
  the metadata of a builder is removed. An error message that an engine reports apart from the
  tool output (the Codex MCP `error.message`) is not copied. A new marker must be a fixed text
  that Airedale writes: add it to `TOOL_ERROR_MARKERS`, to
  `test_tool_error_markers_are_the_documented_list` and to the README table "Tool output and
  tool errors" (`test_readme_lists_every_tool_error_marker` checks it). The native ddtrace
  Claude spans are outside this rule.
```

The comment at `pi.py:1564` becomes:

```python
# The private report keeps a bounded copy of the output of a failed tool. The output also stays in the row
# `result` and in the span output (experiment content); the row `error` and the span error tag have a fixed text.
```

## Steps

1. **Make the checkout a `jj` repository on the draft pull request head** → When the checkout already has the six local commits of steps 2 to 7 on the older head `fc3404433f6c8b98b219f6b2b4b3643b9a8c82f0` (starting conditions), do "Resume from the earlier local commits" in "Safe stop and recovery" instead of this step, then continue at step 7. Else, in the root of the checkout of the run, run these commands in this order:
   - `gh pr list --repo DataDog/airedale --head romain.marcadier/fixed-tool-error-markers --state open --json number,headRefName,headRefOid,isDraft` gives `<N>` and `<B>`. If it prints `[]`, read the pull request link on the issue and use `gh pr view <link> --json number,headRefName,headRefOid,isDraft` instead.
   - `git worktree list --porcelain | grep -c "^branch refs/heads/<B>$"` (read-only) must print `0`: no Git worktree has `<B>` checked out. Read the printed number, not the exit status: `grep -c` exits with status `1` when it prints `0`, so do not chain this command with `&&`.
   - `jj git init --colocate`, then `jj git fetch --remote origin --branch <B>`, then `jj bookmark track <B> --remote=origin` (the message `Remote bookmark already tracked` is fine).
   - `jj log --no-graph -r '<B> | <B>@origin' -T 'commit_id ++ "\n"'` must print one commit ID (the local bookmark and the remote bookmark are on the same commit).
   - `jj new <B>`, then `jj describe -m "wip: one rule for tool output and tool error text"`, then `uv sync --frozen`.

   Then run `jj log -r @- --no-graph -T 'commit_id ++ "\n"'`, `gh pr view <N> --repo DataDog/airedale --json headRefOid,isDraft,files --jq '.headRefOid, .isDraft, .files[].path'`, `gh api repos/DataDog/airedale/pulls/<N>/commits --jq '.[].commit.verification.verified'` and `shasum -a 256 _docs/plan.md` → expect the warning `Initialized a new colocated jj repo inside a Git worktree` from `jj git init`, the same commit ID from `jj log` and from `headRefOid`, `true` for `isDraft`, `_docs/plan.md` as the only file of the pull request, `true` for each commit that is already on the pull request (step 9 signs only the new commits), and the sha256 that the issue lists for the approved plan under `## Current documents`. When one of these is false, stop before step 2, change nothing, and tell the Delivery Lead which check failed (see "Safe stop and recovery").
   Proves: the work starts on the approved draft pull request head, in a `jj` repository, and no other Git worktree is on the branch that `jj` moves.
2. **Add the shared guard, and use it for rows and base tool spans** → In `src/airedale/harness/base.py`, add `import re`, `TOOL_ERROR_MARKERS`, `TOOL_ERROR_FALLBACK`, `_EXIT_CODE_MARKER` and `tool_error_marker()` as "Contract of new code" says, and change `AgentToolCall.to_record()` and `_emit_tool_span()`. In `tests/test_harness_span_shape.py`, add these tests:
   - `test_tool_error_markers_are_the_documented_list`: `TOOL_ERROR_MARKERS` is equal to the literal set of the 11 markers.
   - `test_tool_error_marker_keeps_known_markers`: each marker, `exit_code=1`, `exit_code=-9` and `exit_code=` with 20 digits give the same value; `None` and `""` give `None`.
   - `test_tool_error_marker_replaces_other_values`: `"boom RAW-SECRET"`, `"exit_code=1; rm"`, `"exit_code="`, `exit_code=` with 21 digits, `"Failed"`, a `str` subclass whose value is `"failed"`, `0`, `False`, `1`, `{"message": "x"}` and `RuntimeError("x")` give `tool_error`.
   - `test_row_and_tool_span_carry_only_the_marker` (fixture `llmobs`): a call with a `result` of 100,000 characters, `error="RAW-ERROR-SECRET"` and `metadata={"error": "META-SECRET"}` gives a record whose `error` is `tool_error` and a span annotation whose `metadata["error"]` is `tool_error`. The record `result` and the span `output_data` are the same 100,000 characters. Neither secret is in `json.dumps` of the record or of the annotation.
   - `test_successful_call_has_no_error_in_the_row_or_the_span` (fixture `llmobs`): the record `error` is `None`, and the span metadata has no `"error"` key.
   - `test_transcript_has_the_output_and_no_error_text`: for the failed call, `_agent_transcript_messages()` has the output in `tool_results[0]["result"]`, and neither it nor `_llm_output_messages()` contains `RAW-ERROR-SECRET`, the value of the `error` field (the output of this call does not contain it). In the name, "error text" means the text of the `error` field, not error text inside a failed output.
   - In `TestDefaultRunPath`, `test_rows_and_tool_spans_get_the_same_marker` (fixtures `span_tree` and `llmobs`): `_ScriptedRunner` with one failed call whose `error` is raw text gives `HarnessResult.tool_calls[0]["error"] == "tool_error"` and the same marker in the tool span metadata.

   Run `uv run pytest tests/test_harness_span_shape.py tests/test_harness_codex.py tests/test_harness_pi.py tests/test_harness_pi_spans.py tests/test_harness_claude.py -q -p no:cacheprovider` and `uv run pyright src/airedale/harness/base.py tests/test_harness_span_shape.py`. Then run `jj commit -m "fix(harness): raw tool error text reaches rows and tool spans" -m "<body: why>"` → expect all tests to pass and `0 errors`. The pi tests at `tests/test_harness_pi.py:313`, `:679` and `:1311` still pass, because they read `AgentToolCall.error` and not the record.
   Proves: the shared rule for rows, base tool spans and transcripts; the limits of the guard contract; the pinned marker list.
3. **Give Codex MCP calls the fixed marker** → In `src/airedale/harness/codex.py`, change `_codex_mcp_tool_call()` as "Contract of new code" says (keep `getattr` with a default). In `tests/test_harness_codex.py` `TestCodexOutputSegments`, add these tests:
   - `test_mcp_call_error_message_is_not_copied`: an `mcpToolCall` item with `error=SimpleNamespace(message="MCP-RAW-ERROR")`, `result=None` and the status `failed` gives `error == "mcp_tool_failed"` and `result is None`, and `MCP-RAW-ERROR` is not in `json.dumps(call.to_record())`.
   - `test_mcp_error_result_gets_the_marker_and_keeps_the_output`: the status `failed`, `error=None` and a result with the text `ISERR-OUTPUT` give `mcp_tool_failed` and the same result.
   - `test_successful_mcp_call_has_no_error`: the status `completed` gives `None` and the same result.
   - `test_every_codex_failure_marker_survives_the_row` (parametrized): shell `failed`; shell `declined`; shell with the status `completed` and `exit_code=2` (gives `exit_code=2`); `apply_patch` `failed` and `declined`; `collabAgentToolCall` `failed` (gives `collab_agent_failed`); `dynamicToolCall` with `success=False` (gives `dynamic_tool_failed`); MCP (gives `mcp_tool_failed`). For each case, `to_record()["error"]` is equal to the `error` of the builder, and that value is in `TOOL_ERROR_MARKERS` or has the `exit_code` form.

   In `tests/test_harness_span_shape.py` `TestCodexRunSpans`, add `test_codex_tool_errors_in_rows_and_tool_spans` (fixtures `real_spans`, `llmobs` and `fake_codex`). Use the pattern of `test_failed_turn_leaves_fixed_text_and_the_transcript_on_the_spans` (`tests/test_harness_span_shape.py:399-435`), with a `thread/tokenUsage/updated` event and a `turn/completed` event with the status `completed`. The turn has a failed shell call, the two failed MCP shapes and one successful MCP call. Run `uv run pytest tests/test_harness_codex.py tests/test_harness_span_shape.py -q -p no:cacheprovider`, then `jj commit -m "fix(codex): MCP tool error message reaches rows and tool spans" -m "<body: why, and that an isError result had no marker>"` → expect all tests to pass, the rows and the tool span metadata to have `failed`, `mcp_tool_failed`, `mcp_tool_failed` and no error, each span `output_data` to be equal to the row `result`, and `MCP-RAW-ERROR` to be in no annotation (agent transcript included) and in no row.
   Proves: Codex built-in and MCP calls, successful and failed, follow the rule in rows, tool spans and the transcript, and each Codex marker is in the list.
4. **Give pi rows the fixed marker, and guard pi tool spans** → In `src/airedale/harness/pi.py`, change `_nested_call()` and `_tool_call()` as "Contract of new code" says, and replace the comment at `pi.py:1564` with the text of "Documentation text". In `src/airedale/harness/pi_spans.py`, import `tool_error_marker` from `airedale.harness.base`, and add `error = tool_error_marker(error)` as the first line of `close_tool()`. In `tests/test_harness_pi.py`:
   - change the asserts at `:313`, `:679` and `:1311` to `"tool call failed"`, and add `assert <call>.result == "boom"` next to each;
   - add `test_failed_tool_with_no_output_gets_the_marker`: a failed call with an empty output gives `tool call failed` and `result == ""`;
   - add `test_rows_and_spans_of_a_tool_call_agree`, parametrized over the tool names `ls` and `mcp__apm__search` and over `isError` `True` and `False` (fixtures `fake_pi`, `fake_span_llmobs` and `private_report_dir`; the setup of `test_output_of_a_failed_tool_is_once_in_the_report_of_a_failed_run`, `tests/test_harness_pi.py:4484-4518`, with exit status `0`, and with the tool name changed in the `toolCall` block and in both execution records). For a failed call, the row `error`, the span tag `error.message` and the span `metadata["error"]` are all `tool call failed`, and the row `result` and the span `output_data` are both the raw output. For a successful call, the row `error` is `None` and the span has no error.

   In `tests/test_harness_pi_spans.py`, add `test_close_tool_sends_only_a_marker`: on an open tool, `close_tool("a", 1, error="RAW TEXT")` gives `record.error == "tool_error"` and `record.metadata["error"] == "tool_error"`, and `error="tool started again before it ended"` stays the same. Run `uv run pytest tests/test_harness_pi.py tests/test_harness_pi_spans.py -q -p no:cacheprovider`, then `jj commit -m "fix(pi): raw failed tool output reaches the row error" -m "<body: why>"` → expect all tests to pass, also `test_output_of_a_failed_tool_is_once_in_the_report_of_a_failed_run` (the private report still has the failed output one time).
   Proves: pi built-in and MCP calls, successful and failed, and nested calls follow the rule in rows and spans; the row and the span of a call agree; the private report does not change.
5. **Add the Claude row tests** → No change to `claude.py`. In `tests/test_harness_claude.py`, add `test_claude_rows_keep_tool_output_and_fixed_markers`, parametrized over the `task_notification` status `failed` and `completed`. It calls `ClaudeRunner.run(...)` with `_claude_runner(tmp_path, path=2, messages=...)` and these raw CLI messages: an `assistant` message with the `tool_use` blocks `mcp__apm__search` (`id` `t1`) and `Bash` (`id` `t2`); a `user` message with two `tool_result` blocks (`t1` with `is_error: true` and the content `MCP-FAILED-OUTPUT`, `t2` with `is_error: false` and the content `BASH-OUTPUT`); a `system` message with `subtype: "task_notification"`, the parametrized `status`, `summary: "SUB-SUMMARY"` and `output_file`; and a `result` message with `subtype: "success"` and a `usage`. Run `uv run pytest tests/test_harness_claude.py -q -p no:cacheprovider`, then `jj commit -m "test(claude): cover tool output and tool error markers in rows" -m "<body: why>"` → expect all tests to pass, and `(name, result, error)` of `HarnessResult.tool_calls` to be `("mcp.apm.search", "MCP-FAILED-OUTPUT", "tool_error")`, `("Bash", "BASH-OUTPUT", None)` and `("claude.nested_agent", "SUB-SUMMARY", "task_failed")` (the last `error` is `None` for `completed`).
   Proves: Claude built-in, MCP and nested-agent calls, successful and failed, follow the rule in rows through the real run path.
6. **Add the Python check test** → In `tests/test_experiment_evaluators.py`, add `test_python_check_gets_the_fixed_tool_error_marker` (fixtures `run_cell`, `ddtrace_experiment` and `tmp_path`, with `ddtrace_experiment.use_cell_evaluators = True`). The runner is a `DecoratorSpanAgentRunner` subclass whose `_run_agent` returns one failed call with `error="RAW-ERROR-SECRET"`, the result `OUT` and a non-zero usage. The `python` check file returns `ctx.output_data["tool_calls"][0]["error"] == "tool_error"`. Run `uv run pytest tests/test_experiment_evaluators.py -q -p no:cacheprovider`, then `jj commit -m "test(scoring): python checks get the fixed tool error marker" -m "<body: why>"` → expect the check `value` to be `1.0`, the row `output.tool_calls[0].error` to be `tool_error`, the row `output.tool_calls[0].result` to be `OUT`, and `RAW-ERROR-SECRET` not to be in `json.dumps(row)`.
   Proves: a Python check gets the same filtered `tool_calls` as the row, with no separate handling.
7. **Write the documentation** → Apply "Documentation text" to `README.md` and `AGENTS.md`. On the resume path, the commit of this step already exists as `@-` with the earlier text and the README test: run `jj describe -m "wip: correct the transcript text"`, then only change the `README.md` and `AGENTS.md` text in the working copy to the text of "Documentation text", then run `jj squash --use-destination-message` instead of `jj commit` (it puts the change into `@-`, keeps the description of `@-`, and opens no editor), and run the other checks of this step; `jj log -r @- --no-graph -T 'description.first_line()'` must still print `docs: document one rule for tool output and tool errors`, and `jj status` must print `The working copy has no changes.` In `tests/test_harness_span_shape.py`, add `test_readme_lists_every_tool_error_marker`: read `README.md` at the repository root with `encoding="utf-8"`, take the text from the line `### Tool output and tool errors` to the next line that starts with `#`, check that each marker of `TOOL_ERROR_MARKERS` and `exit_code=<n>` is in it between backticks, and check that `README.md` does not contain `MCP tool error text can still appear`. Run `uv run pytest tests/test_harness_span_shape.py -q -p no:cacheprovider`, `rg -n 'MCP tool error text can still appear' README.md AGENTS.md`, `rg -n '^### Tool output and tool errors' README.md` and `rg -c 'Tool output and tool errors' AGENTS.md`, then `jj commit -m "docs: document one rule for tool output and tool errors" -m "<body: why>"` → expect the test to pass, the first `rg` to print nothing, the second `rg` to print one line, and the third `rg` to print a count of 2 or more (the changed sentence at `AGENTS.md:446` and the new invariant).
   Proves: `README.md` and `AGENTS.md` describe the rule that the code applies, and the README marker table cannot drift from the list.
8. **Run all local checks** → Run `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright`, `uv run pyright --pythonplatform Darwin` and `uv run pytest -q -p no:cacheprovider` → expect no format error and no lint error, `0 errors` from both pyright runs, and `N passed, 89 skipped` with no failure, where `N` is 3014 plus the number of new test cases. Then run `jj status` → expect `The working copy has no changes.` This step makes no commit.
   Proves: the change breaks no other test, type or lint rule on macOS, and each change is in a commit.
9. **Remove the design and plan files, move the pull request bookmark, then push** → Download the approved plan that `## Current documents` on the issue lists, and compare its `shasum -a 256` with `shasum -a 256 _docs/plan.md` (this issue has no design file). When they are equal, delete `_docs/plan.md` (and `_docs/` when it is empty), and run `jj commit -m "chore: remove the planning documents" -m "<body: the approved plan stays on the issue>"`. Then run, in this order:
   - `jj bookmark move <B> --to @-` (the message `No bookmarks to update` is fine: the user configuration already advanced a `romain.marcadier/*` bookmark).
   - `jj log -r '<B>@origin..<B>' --no-graph -T 'description.first_line() ++ "\n"'` → expect exactly these 7 subjects, newest first: `chore: remove the planning documents`, `docs: document one rule for tool output and tool errors`, `test(scoring): python checks get the fixed tool error marker`, `test(claude): cover tool output and tool error markers in rows`, `fix(pi): raw failed tool output reaches the row error`, `fix(codex): MCP tool error message reaches rows and tool spans`, `fix(harness): raw tool error text reaches rows and tool spans`. When the list is different, stop before the push.
   - `jj git push --remote origin --bookmark <B>` → expect one line `bookmark: <B> [move forward from <old head> to <new head>]`, and no other bookmark. Never run `jj git push --all`, and never push without `--bookmark`: the colocated repository shares its branches with the other agent checkouts.
   - `jj log -r <B> --no-graph -T 'commit_id ++ "\n"'`, `gh pr view <N> --repo DataDog/airedale --json headRefOid,files --jq '.headRefOid, .files[].path'` and `gh api repos/DataDog/airedale/pulls/<N>/commits --jq '.[] | [(.commit.message | split("\n")[0]), .commit.verification.verified] | @tsv'` (the parentheses are necessary: without them, the pipe also applies to `.commit.verification.verified`, and `jq` stops with `expected an object but got: string`).

   Check that the pull request title is `fix(harness): raw tool error text reaches tool spans and rows` and that its description says what changed and why; update it with `gh pr edit <N> --repo DataDog/airedale` when it does not → expect two equal sha256 values, the same commit ID from `jj log` and from `headRefOid` (the push signs the commits, so this ID is new), no `_docs/plan.md` in the pull request files, and `true` for each commit of the pull request. When the sha256 values differ or the plan is not listed, stop before the removal, push nothing, and tell the Delivery Lead.
   Proves: the approved plan stays on the issue before it leaves the branch, only the pull request bookmark moved, and the pull request head is the signed final commit of this plan.
10. **Hand off and end the run** → Post on the issue the full head SHA of step 9, the test counts of step 8 and the results of step 9, mention the Delivery Lead, and end the run without a CI read → expect the Delivery Lead to request the review, and the Reviewer to read CI for that head SHA in its readiness report.
    Proves: the review has its inputs, and no run waits for CI.

## Acceptance check map

| What must be true | Check | Step |
|---|---|---|
| The work starts on the approved draft pull request head, in a `jj` repository | the checks of step 1 | 1 |
| Shared row: `error` is only a marker; `result` does not change and has no size limit; no raw error text in the metadata | `test_row_and_tool_span_carry_only_the_marker`, `test_successful_call_has_no_error_in_the_row_or_the_span` | 2 |
| Shared base tool span: same rule as the row | the same tests, and `test_rows_and_tool_spans_get_the_same_marker` | 2 |
| Guard limits and the pinned marker list | `test_tool_error_markers_are_the_documented_list`, `test_tool_error_marker_keeps_known_markers`, `test_tool_error_marker_replaces_other_values` | 2 |
| Transcript: the tool output as in `result` yes (also a failed output); the value of the `error` field no | `test_transcript_has_the_output_and_no_error_text`, and the transcript check of `test_codex_tool_errors_in_rows_and_tool_spans` | 2, 3 |
| Codex built-in calls, successful and failed | `test_every_codex_failure_marker_survives_the_row`, the existing `test_command_execution_becomes_shell_tool_call`, `test_codex_tool_errors_in_rows_and_tool_spans` | 3 |
| Codex MCP calls: success and both failure shapes; the error message is not copied | `test_mcp_call_error_message_is_not_copied`, `test_mcp_error_result_gets_the_marker_and_keeps_the_output`, `test_successful_mcp_call_has_no_error`, `test_codex_tool_errors_in_rows_and_tool_spans` | 3 |
| Pi built-in and MCP calls, successful and failed; the row and the span agree | `test_rows_and_spans_of_a_tool_call_agree` | 4 |
| Pi nested calls, empty failed output, and the `tool did not ...` markers | the changed asserts at `tests/test_harness_pi.py:313,679,1311`, `test_failed_tool_with_no_output_gets_the_marker`, the existing asserts at `tests/test_harness_pi.py:314,689,918` | 4 |
| Pi tool span guard | `test_close_tool_sends_only_a_marker`, the existing `tests/test_harness_pi_spans.py:747-756` | 4 |
| Pi private report does not change | the existing `test_output_of_a_failed_tool_is_once_in_the_report_of_a_failed_run` | 4 |
| Claude built-in, MCP and nested-agent calls, successful and failed | `test_claude_rows_keep_tool_output_and_fixed_markers` | 5 |
| Python checks get the row values | `test_python_check_gets_the_fixed_tool_error_marker` | 6 |
| `README.md` and `AGENTS.md` say the rule; the old Codex exception is gone | `test_readme_lists_every_tool_error_marker`, the three `rg` checks of step 7 | 7 |
| No regression | full test suite, ruff and pyright | 8 |
| Only the pull request bookmark moves; the head is signed and has no plan file | the checks of step 9 | 9 |

## Safe stop and recovery

- **Each commit is safe.** Step 2 is the first code commit. After step 2, no row `error` field and no `metadata.error` of a base tool span can carry raw text (the output in `result` stays as it is, as the rule says). Until steps 3 and 4, the Codex MCP call and the pi row show `tool_error` instead of their final marker. So each commit can stay on the branch without a leak. Step 9 pushes all commits together, so no partial head reaches GitHub.
- **A check of step 1 fails.** Change nothing more and push nothing:
  - `gh pr list` and the issue give no open draft pull request: tell the Delivery Lead that the draft pull request is missing.
  - A Git worktree has `<B>` checked out: tell the Delivery Lead which checkout (the path from `git worktree list`). Do not move the bookmark.
  - `<B>` and `<B>@origin` are on different commits, or `jj log -r @-` is not `headRefOid`: run `jj git fetch --remote origin --branch <B>` one more time and compare again. If they still differ, tell the Delivery Lead both commit IDs: another run changed the branch.
  - The sha256 of `_docs/plan.md` is not the approved one: tell the Delivery Lead both values.
  - A commit that is already on the pull request is not signed (`verified` is `false`): tell the Delivery Lead. Pushed commits are immutable, so this run does not sign them again.
- **Resume from the earlier local commits.** Use this instead of step 1 when the checkout already has the six local commits of steps 2 to 7 on the older head `fc3404433f6c8b98b219f6b2b4b3643b9a8c82f0`. Run, in this order:
  1. Read `<N>` and `<B>` with the first command of step 1, and run the worktree check of step 1 (`git worktree list --porcelain | grep -c "^branch refs/heads/<B>$"` must print `0`). Then run `jj git fetch --remote origin --branch <B>` → expect `<B>@origin` to be updated. `jj bookmark list <B>` can show `(conflicted)`: the next commands resolve it.
  2. Run `jj diff --from fc3404433f6c8b98b219f6b2b4b3643b9a8c82f0 --to '<B>@origin' --stat` → expect only `_docs/plan.md`. Run `jj log -r 'fc3404433f6c8b98b219f6b2b4b3643b9a8c82f0..@-' --no-graph -T 'description.first_line() ++ "\n"'` → expect exactly the 6 subjects of steps 2 to 7, newest first. When one of these is false, stop and tell the Delivery Lead.
  3. Run `jj rebase -s 'roots(fc3404433f6c8b98b219f6b2b4b3643b9a8c82f0..@)' -d '<B>@origin'` → expect no conflict. Then run `jj bookmark set <B> -r @-` → `jj bookmark list <B>` no longer shows `(conflicted)`.
  4. Run `jj log -r '<B>@origin..<B>' --no-graph -T 'description.first_line() ++ "\n"'` → expect the same 6 subjects. Run `gh pr view <N> --repo DataDog/airedale --json headRefOid --jq .headRefOid` and `jj log -r '<B>@origin' --no-graph -T 'commit_id'` → expect the same commit ID. Run `gh api repos/DataDog/airedale/pulls/<N>/commits --jq '.[].commit.verification.verified'` → expect `true` for each commit. Run `shasum -a 256 _docs/plan.md` → expect the sha256 of this plan under `## Current documents` on the issue.
  5. Run `uv sync --frozen`, then continue at step 7.
- **Undo a step before the push.** Run `jj abandon <change id>` on the commit of that step (or `jj undo` right after a `jj` command), and run the checks of that step again. The earlier steps stay valid.
- **Undo after the push.** Pushed commits are immutable. Make a new commit that reverts the change (`jj revert -r <change id> -B @`), then do steps 8 and 9 again. On that later push, expect the `jj log` range of step 9 to list only the new commits.
- **The push lists another bookmark, or the pull request head is not the local bookmark after the push.** Stop. Do not push again. Report the `jj git push` output and both commit IDs to the Delivery Lead.
- **Nothing changes outside the branch.** There is no dependency, configuration, CI or data migration change. Data that Airedale sent before the merge keeps its raw error text in LLM Observability; this plan does not delete it.
- **A new test shows a marker that is not in the list.** When the value is a fixed text that Airedale writes, add it to `TOOL_ERROR_MARKERS`, to `test_tool_error_markers_are_the_documented_list` and to the README table in the same step. When the value comes from a tool, an SDK or a provider, do not add it: stop and tell the Delivery Lead.
- **The GPG signature fails in step 9.** `jj git push` stops with an error. Check with `gh pr view <N> --repo DataDog/airedale --json headRefOid` that the pull request head did not change, and never push unsigned commits. Read the `UserIsActive` assertion in `pmset -g assertions`. When it is `1`, try again, up to 3 attempts in total. Else stop, and tell the Delivery Lead that the push waits for Romain at the machine.
- **The plan file.** Step 9 removes it only after the sha256 check. Before the push, `jj undo` restores a removal that was done by mistake.
