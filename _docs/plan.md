# Plan: cross-engine canonical tool names for the `tool_calls` evaluator

## Execution brief

- **Outcome:** the approved design is implemented in draft [DataDog/airedale#106](https://github.com/DataDog/airedale/pull/106). Each `tool_calls` record gets `canonical_name`, the evaluator matches raw and canonical names, a `tool.` typo fails config load, and the docs state the engine limits. The design is `_docs/design.md` (`sha256: 402e93582f52720049a8b51780ea663aff280e9f5344f1c9768a6e7b7e07c2b1`). Its choices are closed; this plan does not change them.
- **Order:** the pure resolver module first, then the harness fields and wiring, then the evaluator and config, then the cross-engine harness tests, then the docs and the full checks, then a check that the new tests need the change, then the removal of the 2 review documents and one push. Each code step is one commit, so a failed step can be dropped alone.
- **Time:** about 5 hours of Implementer work in one run: about 2 hours for the resolver and its tests, 1 hour for the harness changes, 30 minutes for the evaluator and config, 1 hour for the harness tests, 30 minutes for the docs and the checks (the full test suite takes about 4 minutes), and 15 minutes for the final checks and the push.
- **Riskiest step:** the cross-engine harness tests (step 8). All 3 fake runs that they need were run as probes before this plan (starting conditions), so the risk is now in the assertions, not in the test setup.
- **Pi report:** pi 1.4.0, 1.5.0 and 1.5.1 write `details: {server, tool}` in the result of an MCP call, for model calls and for nested calls (starting conditions). So the Pi tests use the report as the normal path, and they test the catalog path with a failed call, which is the real case without a report.

## Starting conditions

- Verified: `origin/main` is `79fb5cd37dc86e0de53757768dedbfd8982c5470`, the commit that the design cites (`git rev-parse origin/main` after `git fetch`, 2026-12-23).
- Verified: draft [DataDog/airedale#106](https://github.com/DataDog/airedale/pull/106) is open on branch `romain.marcadier/canonical-tool-names`. Before this plan is committed, its head is `5f6135a663018c1eaf6a3ca54b383195fa69d71e` with only `_docs/design.md`, and it has no review comments (`gh pr view 106 --repo DataDog/airedale --json state,isDraft,headRefOid,files,comments,reviews`, 2026-12-23).
- Assumed: before implementation, the Delivery Lead has `_docs/plan.md` committed on top of that head, and gives its sha256 in the hand-off comment. The starting head of step 1 is the PR head at that time. Step 1 checks it.
- Verified: Romain approved the design and moved the issue to `plan` on 2026-12-23 (Delivery Lead comment on the issue). This satisfies design success criterion 23 (Romain approves the design before the plan starts).
- Verified: pi 1.4.0, 1.5.0 and 1.5.1 write the MCP report. Source: `gh api repos/earendil-works/pi/contents/<path>?ref=<tag>` for the tags `v1.4.0` (`4a080252`), `v1.5.0` (`f9a26365`) and `v1.5.1` (`dd30101c`), whose `packages/coding-agent/package.json` versions are 1.4.0, 1.5.0 and 1.5.1 (read 2026-12-23):
  - `packages/coding-agent/src/extensions/mcp/tools.ts`: `convertMcpResult` returns `details: { server, tool, ... }` (line 282 at `v1.4.0` and `v1.5.0`, line 231 at `v1.5.1`), and the tool `execute` returns it (`createMcpToolDefinition`).
  - `packages/agent/src/agent-loop.ts:930-936`: `tool_execution_end` carries `result: finalized.result`. Line 925: a thrown error gives `details: {}`. Line 900: an `afterToolCall` hook can replace `details` (the reason why the design marks the report as inferred).
  - `packages/coding-agent/src/core/nested-tool-calls.ts:241-247`: a nested call (for example from `codemode`) emits `tool_execution_end` with `result: outcome.result`, and lines 1-8 say that nested calls run through the same tool pipeline. So a nested MCP call also has the report. The design called this case "not known"; the fact does not change a design choice, and the README states it (step 9).
  - The installed pi 1.10.0 and 1.11.0 do the same (the design cites them).
- Verified: a successful fake Claude run. Implementer probe, 2026-12-23: `ClaudeRunner(cwd=tmp_path, claude_query_func=f, mcp_servers=[McpServerSpec(name="docs-api", command="x")])`, where `f` yields `claude_agent_sdk` message objects (an `AssistantMessage` with `ToolUseBlock`s `Bash`, `Edit` and `mcp__docs-api__get-page`, a `UserMessage` with one `ToolResultBlock` for each, and a `ResultMessage` with subtype `success` and a usage). `runner.run(...)` returned the names `['Bash', 'Edit', 'mcp.docs-api.get-page']`.
- Verified: a successful fake Codex `run()`. Implementer probe, 2026-12-23: `fake_codex` with `item/completed` events for a `commandExecution`, a `fileChange`, an `mcpToolCall` (`server="docs-api"`, `tool="get-page"`) and an `agentMessage` with `phase="final_answer"`, one `_usage_event(5)` and `_completed()` (helpers at `tests/test_harness_codex.py:73-77, 142-148, 210-212`). `CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory).run(...)` returned the names `['shell', 'apply_patch', 'mcp.docs-api.get-page']`.
- Verified: the 3 fake Pi runs of step 8. Planner probe, 2026-12-23, macOS arm64, `uv` virtual environment of `79fb5cd3`, a throwaway test module in `tests/` (deleted after the run) that imports `fake_pi`, `_assistant`, `_usage`, `_bounded` and `MODEL` from `test_harness_pi`, with `PiRunner(cwd=tmp_path, pi_command=command, mcp_servers=[McpServerSpec(name="docs-api", command="x", tool_names=("get-page",))])` and `runner.run(...)`. Result: `4 passed in 2.57s`.
  - Report run: toolCall blocks `bash`, `edit`, `mcp__docs_api__get_page`, and a `tool_execution_end` for each; the MCP end record has `result = {"content": [...], "details": {"server": "docs-api", "tool": "get-page"}}`. Names `['bash', 'edit', 'mcp__docs_api__get_page']`, and the collector's `execution.result` of the MCP call has that `details`.
  - Catalog run: the same calls, the MCP end record has `isError: true` and `details: {}`, with `base.LLMObs` set to `fake_span_llmobs` and `base._mcp_tool_metadata_catalog` returning `{("docs-api", "get-page"): McpToolMetadata()}` (the pattern of `tests/test_harness_pi.py:580-594`). The MCP record has `error` `boom`, and `run_result.mcp_tool_metadata` is that catalog.
  - Nested run, with and without the report: a model call `codemode` and a nested `mcp__docs_api__get_page` with `parentToolCallId`. Names `['codemode', 'mcp__docs_api__get_page']`; the nested record has `parent_tool_id: "call_1"`, and the collector's `_nested_call` gets the `details` of the event.
- Verified: local baseline. Planner run of `uv run pytest -q -rs` on `79fb5cd3`, macOS arm64, 2026-12-23: `3014 passed, 89 skipped in 206.83s`. The skips are platform skips (for example `Windows NT API required` in `tests/test_workspace_nt.py`). The counts depend on the machine, so step 1 records the counts of the machine that runs the plan.
- Verified: `fake_pi` is a fixture of `tests/test_harness_pi.py:2254`, not of `tests/conftest.py`, so the Pi harness tests stay in `tests/test_harness_pi.py`. `fake_codex` is in `tests/conftest.py:66`.
- Verified: `tests/` has no `__init__.py`, and the tests import helper modules of `tests/support/` as `support.<module>` (`tests/test_codex_binary.py:19`). An import of `tests.support.<module>` fails with `ModuleNotFoundError: No module named 'tests'` (Implementer probe, 2026-12-23).
- Verified: `jj new` and `jj commit` do not move a bookmark to the new commit; a push of the bookmark without `jj bookmark set` does not select the work commit (Implementer probe in a disposable `jj` repository, 2026-12-23).
- Verified: `jj git push --bookmark romain.marcadier/canonical-tool-names` signs each unsigned commit that it pushes, so the commit id changes and the tree stays the same. On the first push of the PR, it reported `Updated signatures of 1 commits`, and the head changed from `17532b3564b76f0bda41ddd03c75e602f31f9f49` (`git log -1 --format='%H %G?'`: `N`, unsigned) to `5f6135a663018c1eaf6a3ca54b383195fa69d71e` (`G`, signed), with the same tree (Implementer observation, 2026-12-23). The checkout is co-located, so read-only `git` commands can read both commits.
- Verified: `tests/test_config_experiment.py:1305-1309` loads `examples/experiment.toml`, so the changed example is checked by config load.
- Verified: `tests/test_harness_span_shape.py:302` defines `_ScriptedRunner(base.DecoratorSpanAgentRunner)`, the only runner subclass in the tests. Its runs go through the record builder at `base.py:718`.
- Verified: on `79fb5cd3`, `uv run pytest -q --co tests/test_deterministic.py tests/test_config_experiment.py -k "canonical or tool_rule or test_invalid_entry"` collects 36 tests (`test_tool_rules_and_metadata` and the 35 rows of `TestTaskEvaluators::test_invalid_entry`), and `uv run pytest -q --co -k "canonical or mcp_identity or sets_the_identity or tool_name_resolver" tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py tests/test_harness_span_shape.py` collects 0 tests. Step 11 depends on these counts.
- Verified: no import cycle for the new module. `src/airedale/mcp.py` imports only `airedale.safe_log` at module level, and config only for type checks (`mcp.py:31, 38`). `airedale.safe_log` imports only the standard library. `src/airedale/harness/claude.py` imports `airedale.harness.base`, so `tool_names.py` must not import from `airedale.harness`.
- Verified: CI runs `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright`, `uv run pyright --pythonplatform Darwin` and `uv run pytest -rs` (`.github/workflows/ci.yml:39-87`), on Linux, Windows and macOS.

## Contracts of plan-level code

The contracts of `CANONICAL_TOOL_NAMES`, `is_valid_tool_rule`, `ToolNameResolver`, `AgentToolCall.mcp_identity`, `tool_call_records`, the record format and the evaluator details are in the design (`Contracts of new code`). This plan adds 3 items.

**`airedale.tool_names.claude_recorded_mcp_name(name: str) -> str`** (new function in `src/airedale/tool_names.py`)

1. Signature or shape: the body of today's `_normalize_tool_name` (`src/airedale/harness/claude.py:1091-1096`): a name that starts with `mcp__` and splits into 3 parts at the first 2 `__` becomes `mcp.<part 2>.<part 3>`; any other name is returned unchanged. `claude.py` imports it, and `_normalize_tool_name` returns its result, so the recorded Claude names do not change. The Claude MCP rule of the resolver uses it to compute the recorded prefix of each server. Reason for the move: `tool_names.py` cannot import `claude.py` without an import cycle.
2. Limits: any `str`; an empty string is returned unchanged. The time and the result size are linear in the name length.
3. Errors: none.
4. Memory and size: one result string; nothing is kept.
5. Concurrency: a pure function.

**`_tool_name_resolver(self, run_result: AgentRunResult) -> ToolNameResolver`** (new method of `AgentRunner` in `src/airedale/harness/base.py`, defined in each runner)

1. Signature or shape: it returns the resolver for one run.
   - `AgentRunner` (base): raises `NotImplementedError(f"{type(self).__name__} must define _tool_name_resolver")`. Reason: a new runner must choose its engine; it must not get the Codex rules without a sign.
   - `CodexRunner` (`codex.py`): `ToolNameResolver("codex")`.
   - `ClaudeRunner` (`claude.py`): `ToolNameResolver("claude", {server.name: None for server in self.mcp_servers})`.
   - `PiRunner` (`pi.py`): `ToolNameResolver("pi", tools)`, where `tools` maps each server of `self._reported_mcp_servers()` to the tools of `run_result.mcp_tool_metadata` for that server, in catalog order, or to `None` when the catalog has none.
   - `_ScriptedRunner` (`tests/test_harness_span_shape.py:302`): `ToolNameResolver("codex")`, with the import inside the method.
2. Limits: `run_result.mcp_tool_metadata` can be empty (no LLMObs, or a failed probe); then each Pi server maps to `None`. `tool_names` is not read.
3. Errors: the base method raises `NotImplementedError`, and the run fails, as for any other runner bug. `ToolNameResolver` raises `ValueError` only for an unknown engine, which these calls cannot pass.
4. Memory and size: one list entry for each catalog pair and one dict entry for each server, as in the design contract of `ToolNameResolver`. The caller drops the resolver when `tool_call_records` returns.
5. Concurrency: called one time per run, in the task of the run, after the engine stopped.

**`tests/support/canonical_tools.py`** (new test helper module, imported as `support.canonical_tools`)

1. Signature or shape: the tests import it as `support.canonical_tools`, as `tests/test_codex_binary.py:19` imports `support.env_markers`. `CROSS_ENGINE_RULES: ToolCallsEvaluatorConfig` with `forbid=("tool.file_change",)` and `require=("tool.shell", "mcp.*", "mcp.docs-api.*", "mcp.docs-api.get-page")`; `score_output(output: dict[str, Any]) -> EvaluatorResult`, which runs `build_evaluator(CROSS_ENGINE_RULES)` on the output (the pattern of `tests/test_deterministic.py:22-25`); `assert_cross_engine_result(output: dict[str, Any]) -> None`, which asserts value `0.8`, `failed_forbid == ["tool.file_change"]` and `failed_require == []`.
2. Limits: the output must be `HarnessResult.to_output_data()`.
3. Errors: an `AssertionError` with the evaluator metadata when the result differs.
4. Memory and size: one evaluator per call.
5. Concurrency: none (test code).

## Steps

1. Check the starting head and record the baseline → `jj git fetch`; `gh pr view 106 --repo DataDog/airedale --json headRefOid --jq .headRefOid`; `gh pr diff 106 --repo DataDog/airedale --name-only`; then `jj new <that head> -m "wip: canonical tool names for tool_calls"`, `shasum -a 256 _docs/design.md _docs/plan.md`, `uv sync --locked --prerelease=allow` and `uv run pytest -q -rs` → expect `gh pr diff` to list exactly `_docs/design.md` and `_docs/plan.md`; the 2 sha256 values to be the design value of this plan's brief and the plan value of the Delivery Lead hand-off; and a pytest summary line with only `passed` and `skipped` counts (no `failed`, no `error`). Write the 2 counts in the work notes, for example `3014 passed, 89 skipped` on the planner's macOS arm64 machine.
   Proves: the work starts on the approved documents, and later failures come from this change, not from the base.

2. Add the built-in vocabulary and the Claude and Codex MCP rules: create `src/airedale/tool_names.py` with `CANONICAL_TOOL_NAMES`, the 3 per-engine tables of the design vocabulary, `is_valid_tool_rule`, `claude_recorded_mcp_name` (plan contract above), and `ToolNameResolver` for engines `claude` and `codex` (Claude steps 1-3 and the Codex rule of the design `MCP names`). The module imports only the standard library at module level; the Pi branch of `ToolNameResolver.__init__` imports the helpers of `airedale.mcp` inside the method, so `airedale.config.experiment` does not load the MCP SDK when it imports `is_valid_tool_rule`. Change `_normalize_tool_name` in `claude.py` to return `claude_recorded_mcp_name(name)`. Create `tests/test_tool_names.py` with `test_builtin_names_per_engine` (parametrized over each row of the design table), `test_names_of_another_engine_are_not_mapped` (Pi `Write`, Codex `bash`, Claude `shell`), `test_prefix_and_unmapped_names` (`codex.collab_agent.spawn_agent`, `codex.dynamic_tool.x`, `claude_tool`, `unknown`, `codemode`, `list_mcp_resources`), `test_claude_recorded_mcp_name_is_unchanged` (the cases of today's split, including `mcp__a__b__c`), `test_claude_mcp_names` (`a__b`, `my.srv`, `a` with `a__b`, no server) and `test_codex_mcp_identity` → `uv run pytest tests/test_tool_names.py tests/test_harness_claude.py -q`, `uv run pyright src/airedale/tool_names.py src/airedale/harness/claude.py tests/test_tool_names.py` and `uv run python -c "import airedale.tool_names, airedale.config.experiment, airedale.harness.claude"` → expect all tests pass, 0 pyright errors, and no import error.
   Proves: design success criteria 1 (each table name maps), 2 (prefix and unmapped names), 9 (Claude MCP forms) and 10 (Codex MCP identity), at unit level, with no import cycle and the same recorded Claude names.

3. Add the Pi MCP rule: extend `ToolNameResolver` with Pi steps 1-6 of the design (report, candidate servers, owners, catalog match, server form, `mcp.*`). Reuse `pi_mcp_tool_name`, `_pi_plain_tool_name` and `_pi_hashed_tool_name` from `src/airedale/mcp.py:318-377`. Add to `tests/test_tool_names.py`: `test_pi_report_gives_the_exact_name`, `test_pi_report_that_disagrees_is_ignored`, `test_pi_report_with_a_hash_name`, `test_pi_reference_names_never_name_another_pair` (reads each case of `tests/fixtures/pi_reference/names.json`, uses the case's tool lists as complete lists, and asserts a result in {own exact name, `mcp.<own server>.*`, `mcp.*`}), `test_pi_owners_on_two_servers` (the lists of `tests/test_pi_tool_names.py:93`), `test_pi_server_known_tool_not_known`, `test_pi_catalog_match` and `test_pi_fallbacks` (no candidate, `a` with `a__b`, a 70-character server name) → `uv run pytest tests/test_tool_names.py -q` → expect all tests pass.
   Proves: design success criteria 3 (Pi report), 4 (reference names never give another pair), 5 (owners on 2 servers), 6 (server known, tool not known, at resolver level), 7 (catalog match) and 8 (fallbacks).

4. Add the record fields: add `mcp_identity: tuple[str, str] | None = None` to `AgentToolCall` (`src/airedale/harness/base.py:98-116`) without a change to `to_record()`, and add `tool_call_records` to `base.py`. Set the identity in `_codex_mcp_tool_call` (`src/airedale/harness/codex.py:845-862`) and in the Pi `_tool_call` and `_nested_call` (`src/airedale/harness/pi.py:1948-1986`) from `execution.result["details"]` when `result` and `details` are dicts and `server` and `tool` are non-empty strings. Add `TestCodexOutputSegments::test_mcp_tool_call_sets_the_identity` to `tests/test_harness_codex.py`, `TestEventCollector::test_mcp_identity_from_result_details` (parametrized: valid report, `details: {}`, `details` not a dict, `server` not a string, empty `tool`) to `tests/test_harness_pi.py`, and `test_tool_call_records_adds_only_canonical_name` to `tests/test_tool_names.py` → `uv run pytest tests/test_tool_names.py tests/test_harness_codex.py tests/test_harness_pi.py -q` → expect all tests pass, also the existing equality test at `tests/test_harness_pi.py:302`.
   Proves: the identity reaches the resolver only from the engine report, malformed reports give `None`, and the output gets no other new key (design contract of `AgentToolCall.mcp_identity` and `tool_call_records`).

5. Wire the resolvers into the runners: add `_tool_name_resolver` to `AgentRunner`, `CodexRunner`, `ClaudeRunner`, `PiRunner` and `_ScriptedRunner` (plan contract above), and call `tool_call_records(run_result.tool_calls, self._tool_name_resolver(run_result))` at `base.py:718` and `claude.py:197`. Add `TestRunnerConfig::test_tool_name_resolver_inputs` to `tests/test_harness_pi.py`: a scenario server with `tool_names=("get-page",)` and a repo `.pi/mcp.json` server both map to `None` without a catalog, and a catalog entry gives that server its list → `uv run pytest tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py tests/test_harness_span_shape.py tests/test_experiment_capture.py -q` → expect all tests pass, with no change to existing assertions.
   Proves: `tool_names` and repo servers never give a tool list (design success criterion 6, runner part), each runner names its engine, and the record change does not break the existing output-shape tests.

6. Change the evaluator: in `ToolCallsEvaluator._score` (`src/airedale/scoring/deterministic.py:178-199`), match each rule against the raw names and the string canonical names, compute the text before `*` one time per rule, and add `canonical_names` (sorted, at most 50). Change only the exact metadata assertion at `tests/test_deterministic.py:96` to add `"canonical_names": []`. Add `test_tool_rules_match_canonical_names` (raw or canonical; `tool.*`, `tool.file_*`, `mcp.*` and `mcp.docs-api.get*` match `mcp.docs-api.get-page`; case-sensitive; no exact rule and no `mcp.docs-api.get*` match `mcp.docs-api.*`), `test_non_string_canonical_name_is_ignored` and `test_canonical_names_detail_has_at_most_50`. Each of the 3 new tests also asserts the `canonical_names` key, so it fails on `main@origin` (step 11) → `uv run pytest tests/test_deterministic.py -q` → expect all tests pass, and in `test_tool_rules_and_metadata` the value and the `failed_*` lists are the same as before.
   Proves: design success criteria 11 (old rules give the same results) and 12 (canonical matching and the detail cap), and the bounded prefix copy of the design evaluator contract.

7. Change config validation: in the `tool_calls` branch of `_parse_evaluators` (`src/airedale/config/experiment.py:974-983`), raise the `ConfigError` of the design contract when `is_valid_tool_rule` is `False`. Add 2 rows to `TestTaskEvaluators::test_invalid_entry` (`forbid = ["tool.file_write"]` and `require = ["tool.x*"]`, message `not a canonical tool name`), `test_canonical_tool_rule_error_text` (full message text), and `test_tool_rules_accept_raw_and_canonical_names` (`tool.shell`, `tool.*`, `tool.file_*`, `Write`, `mcp__*`, `t*`, `*`) to `tests/test_config_experiment.py` → `uv run pytest tests/test_config_experiment.py -q` → expect all tests pass.
   Proves: design success criterion 13 (a `tool.` typo fails config load; other rules load).

8. Add the cross-engine harness tests: create `tests/support/canonical_tools.py` (plan contract above). Build each fake as in the verified probes of the starting conditions. In the 3 files below, import `support.canonical_tools` (not `tests.support.canonical_tools`: `tests/` has no `__init__.py`) and `airedale.tool_names` inside the new test functions, not at the top of the module. Reason: step 11 runs the old tests of these modules on `main@origin`, where `airedale.tool_names` does not exist.
   - `test_canonical_tool_rules_claude` in `tests/test_harness_claude.py`: `Bash`, `Edit`, `mcp__docs-api__get-page`; assert `assert_cross_engine_result`, the raw names `Bash`, `Edit`, `mcp.docs-api.get-page`, `metadata` with exactly the keys `tool_use_id` and `source` (`claude.py:694`), and `canonical_name` `tool.shell`, `tool.file_change`, `mcp.docs-api.*`.
   - `test_canonical_tool_rules_codex` in `tests/test_harness_codex.py`: `shell`, `apply_patch`, `mcp.docs-api.get-page`; the same assertions, with the metadata keys of `codex.py:760-767, 788-793, 854-861` and the canonical names `tool.shell`, `tool.file_change`, `mcp.docs-api.get-page`.
   - In `tests/test_harness_pi.py`, class `TestCanonicalToolNames`:
     - `test_canonical_tool_rules_pi_report`: the report run of the probe, no catalog. `assert_cross_engine_result`, raw names `bash`, `edit`, `mcp__docs_api__get_page`, `metadata` with exactly `source`, `tool_id` and `duration_ms`, canonical names `tool.shell`, `tool.file_change`, `mcp.docs-api.get-page`.
     - `test_canonical_tool_rules_pi_catalog`: the catalog run of the probe (failed MCP call, `details: {}`, fake catalog). The same rule result, and the MCP canonical name `mcp.docs-api.get-page`.
     - `test_canonical_nested_codemode_call`, parametrized `report` and `catalog`: the nested run of the probe; the nested record has `mcp.docs-api.get-page`, and the `codemode` record has `null`.
     - `test_canonical_tool_rules_pi_without_report_or_catalog`: the MCP end record has `details: {}`, no catalog, `tool_names=("get-page",)`. `mcp.docs-api.*` holds, and `mcp.docs-api.get-page` fails (value `0.6`, `failed_require == ["mcp.docs-api.get-page"]`).

   → `uv run pytest -q -k "canonical" tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py` → expect 7 tests collected and passed (1 Claude, 1 Codex, 5 Pi with the 2 parameters).
   Proves: design success criteria 14 (same rule result on the 3 engines), 15 (record keys, raw names, unchanged metadata, and the canonical MCP name of each engine), 16 (Pi catalog path), 17 (nested `codemode` call) and 18 (Pi without report or catalog: engine limit 7).

9. Update the docs:
   - `README.md:488` and `examples/experiment.toml:157` use `forbid = ["tool.file_change"]`.
   - The `tool_calls` row at `README.md:503` says that rules take raw or canonical names.
   - `README.md:516-524` gets: the vocabulary table, the matching rules, the 3 MCP forms, the 8 engine limits of the design (with the 3 inferred cases, and the fact that pi 1.4.0 to 1.5.1 and 1.10.0 to 1.11.0 write the report for model and nested calls), and the result changes of design invariant 3.
   - `AGENTS.md:223` gets the matching rule, `AGENTS.md:557-610` gets `tool_names.py`, and `AGENTS.md:676-684` names the record keys.

   → `grep -c 'forbid = \["Write", "write", "apply_patch"\]' README.md examples/experiment.toml`, `grep -n 'tool.file_change' README.md examples/experiment.toml`, `grep -nE 'tool\.subagent|mcp\.<server>\.\*|canonical_name' README.md AGENTS.md` and `uv run pytest tests/test_config_experiment.py -k example -q` → expect a count of 0 for each file, matches at the 2 example lines, matches in both files, and `test_example_loads_evaluator_labels` passed.
   Proves: design success criterion 19 (docs) for the parts that a command can check. The reader part is in step 12.

10. Run the full offline checks → `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright`, `uv run pyright --pythonplatform Darwin` and `uv run pytest -q -rs` → expect "already formatted", no lint error, 0 pyright errors on both platforms, and a pytest summary line with no `failed` and no `error`, the same `skipped` count as step 1, and a `passed` count above the count of step 1.
    Proves: design success criterion 20 (the suite and lint pass offline), with the same checks as CI.

11. Check that the new tests need the change: keep the tip of the work (`TIP=$(jj log -r @- --no-graph -T change_id)` when `@` is the empty working-copy change on top of the last step commit), start a scratch change on `main@origin` (`jj new main@origin -m "scratch: tests without the change"`), and restore only the tests from the tip (`jj restore --from "$TIP" tests/`). Then run 4 commands:
    - `uv run pytest -q tests/test_tool_names.py` → expect exit code 2, `ModuleNotFoundError: No module named 'airedale.tool_names'` and `1 error` during collection.
    - `uv run pytest -q -rA tests/test_deterministic.py tests/test_config_experiment.py -k "canonical or tool_rule or test_invalid_entry"` → expect 43 tests collected, with 7 failed and 36 passed. The 7 failed tests: `test_tool_rules_and_metadata`, `test_tool_rules_match_canonical_names`, `test_non_string_canonical_name_is_ignored`, `test_canonical_names_detail_has_at_most_50`, the 2 new `tool.` rows of `test_invalid_entry`, and `test_canonical_tool_rule_error_text`. The 36 passed tests: the 35 unchanged rows of `test_invalid_entry` and `test_tool_rules_accept_raw_and_canonical_names`. Reason for the last one: it checks that raw rules still load, which is true on `main@origin` too.
    - `uv run pytest -q -rA -k "canonical or mcp_identity or sets_the_identity or tool_name_resolver" tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py tests/test_harness_span_shape.py` → expect 14 tests collected, all failed: `test_canonical_tool_rules_claude`, `test_canonical_tool_rules_codex`, `test_mcp_tool_call_sets_the_identity`, the 5 rows of `test_mcp_identity_from_result_details`, `test_tool_name_resolver_inputs`, and the 5 items of `TestCanonicalToolNames`.
    - `uv run pytest -q tests/test_deterministic.py tests/test_harness_claude.py tests/test_harness_codex.py tests/test_harness_pi.py tests/test_harness_span_shape.py -k "not (canonical or tool_rule or mcp_identity or sets_the_identity or tool_name_resolver)"` → expect no `failed` and no `error`.

    Then abandon the scratch change (`jj abandon @`) and go back to the work (`jj new "$TIP"`), and check `jj log -r @-` → expect the tip commit of step 10.
    Proves: the first part of design success criterion 21 (each new test fails without the change, except the raw-rule load test, which is a no-regression check), and the changed test modules still import and pass on `main@origin`.

12. Check the diff for new text and the reader items → `jj diff --from main@origin --git -- src | grep -nE '^\+.*(logger\.|warnings\.warn|print\(|raise )'` and a read of the README section → expect only the new `ConfigError` raise in `experiment.py`, the `ValueError` for an unknown engine in `tool_names.py` and the `NotImplementedError` of `AgentRunner._tool_name_resolver`, with no MCP tool name in their text; and a README section that has each item of step 9.
    Proves: the rest of design success criterion 21 (no MCP tool name in a new log or error text; `name` and `metadata` unchanged, from the assertions of step 8) and the reader part of criterion 19.

### Remove the design and plan files

13. In the same run, after steps 10-12 pass and before the push, remove the 2 review documents: `rm _docs/design.md _docs/plan.md` (and `_docs/` when it is empty), commit `chore: remove review documents`, then `uv run pytest -q tests/test_tool_names.py tests/test_deterministic.py tests/test_config_experiment.py` → expect `jj diff --from main@origin --name-only` to show no path under `_docs/`, and the tests to pass.
    Proves: the PR that leaves draft contains only code, tests and docs, and the removal did not touch them.

14. Push one time and check the pushed commit and the PR files:
    - Describe each step commit in conventional-commit form (for example `feat(scoring): match tool_calls rules on canonical tool names`).
    - Move the PR bookmark to the final checked commit, the removal commit of step 13: `jj bookmark set romain.marcadier/canonical-tool-names -r @-`, with `@` the empty working-copy change on top of it. Reason: `jj new` and `jj commit` do not move it.
    - Record the checked commit and its tree before the push: `PRE_COMMIT=$(jj log --no-graph -r @- -T commit_id)` and `PRE_TREE=$(git rev-parse "$PRE_COMMIT^{tree}")` (read-only `git`).
    - Push with signing on, as configured: `jj git push --bookmark romain.marcadier/canonical-tool-names`. This push signs each unsigned commit, so the commit ids change and the trees stay the same (observed on the first push of the PR: `17532b35` became `5f6135a6`, same tree).
    - Record the pushed commit: `POST_COMMIT=$(jj log --no-graph -r 'romain.marcadier/canonical-tool-names' -T commit_id)`.
    - Check it: `gh pr view 106 --repo DataDog/airedale --json headRefOid --jq .headRefOid`, `git rev-parse "$POST_COMMIT^{tree}"`, `git diff --quiet "$PRE_COMMIT" "$POST_COMMIT"` and `git log -1 --format='%G?' "$POST_COMMIT"` (all read-only `git`).
    - Check the PR files with a list file outside the repository: `PR_FILES=$(mktemp)`, `gh pr diff 106 --repo DataDog/airedale --name-only > "$PR_FILES"`, `grep -nE '^_docs/' "$PR_FILES"`, `rm "$PR_FILES"`. Then run `jj status`.

    → expect, before the push, `jj log --no-graph -r 'romain.marcadier/canonical-tool-names' -T commit_id` to be `$PRE_COMMIT`. After the push, expect:
    - `headRefOid` to be `$POST_COMMIT`;
    - the tree of `$POST_COMMIT` to be `$PRE_TREE`, and `git diff --quiet` to exit 0 (the pushed content is the checked content);
    - `%G?` to print `G` (a good signature);
    - `gh pr diff` to exit 0 with a non-empty list, and `grep` to exit 1 with no output;
    - `jj status` to show no new file in the working copy.

    CI starts. Then the Reviewer reviews, and the Adversarial Reviewer attacks the resolver and invariant 3 if the Delivery Lead classifies the issue as risky. If the tree or the diff check fails, stop and report it: the pushed head is then not the checked commit.
    Proves: design success criteria 21 (Reviewer checks) and 22 (Adversarial Reviewer attack when risky) can start on a complete, signed head that has the checked content and no review documents.

## Acceptance map

| Design success criterion | Step | Check |
|---|---|---|
| 1. Each table name gives its canonical name; another engine's name gives `None` | 2 | `test_builtin_names_per_engine`, `test_names_of_another_engine_are_not_mapped` |
| 2. Collab-agent prefix and unmapped names | 2 | `test_prefix_and_unmapped_names` |
| 3. Pi report, disagreeing report, hash name | 3 | `test_pi_report_*` |
| 4. Pi reference names never give another pair | 3 | `test_pi_reference_names_never_name_another_pair` |
| 5. Owners on 2 servers | 3 | `test_pi_owners_on_two_servers` |
| 6. Server known, tool not known; `tool_names` and repo servers | 3, 5 | `test_pi_server_known_tool_not_known`, `test_tool_name_resolver_inputs` |
| 7. Catalog match | 3 | `test_pi_catalog_match` |
| 8. Pi fallbacks | 3 | `test_pi_fallbacks` |
| 9. Claude MCP forms | 2 | `test_claude_mcp_names`, `test_claude_recorded_mcp_name_is_unchanged` |
| 10. Codex MCP identity | 2, 4 | `test_codex_mcp_identity`, `test_mcp_tool_call_sets_the_identity` |
| 11. Old rules give the same results | 6 | `test_tool_rules_and_metadata` and the other tests of `tests/test_deterministic.py` |
| 12. Canonical matching and the 50-name cap | 6 | `test_tool_rules_match_canonical_names`, `test_non_string_canonical_name_is_ignored`, `test_canonical_names_detail_has_at_most_50` |
| 13. `tool.` typo fails config load | 7 | `test_invalid_entry` rows, `test_canonical_tool_rule_error_text`, `test_tool_rules_accept_raw_and_canonical_names` |
| 14. Same result on 3 engines | 8 | `test_canonical_tool_rules_claude`, `test_canonical_tool_rules_codex`, `test_canonical_tool_rules_pi_report` |
| 15. Record keys, raw names, metadata, MCP canonical names | 8 | the same 3 tests |
| 16. Pi catalog path | 8 | `test_canonical_tool_rules_pi_catalog` |
| 17. Nested `codemode` call | 8 | `test_canonical_nested_codemode_call` |
| 18. Pi without report or catalog | 8 | `test_canonical_tool_rules_pi_without_report_or_catalog` |
| 19. Docs | 9, 12 | grep commands, example load test, reader check |
| 20. Suite and lint offline | 10 | the 5 CI commands |
| 21. Reviewer checks | 11, 12, 14 | the 4 commands on `main@origin`, diff grep, Reviewer review |
| 22. Adversarial Reviewer attack when risky | 14 | Delivery Lead classification and challenge |
| 23. Romain approves the design | done | starting conditions (approved 2026-12-23) |

## Safe stop and recovery

- Each code step is one commit on top of the starting head, and the PR stays a draft until step 14. To undo a step, abandon its commit (`jj abandon <change>`); the steps before it stay valid. Nothing outside the repository changes before step 14, and no data migrates.
- Stop at a step whose expected observation is not seen. Report the step, the command, and its output to the Delivery Lead. Do not push in that case: the PR then still has its review documents and no code, which is a safe state.
- If step 1 finds another head, other files, or other sha256 values, stop before any code change and report them. Reason: the work must start on the approved documents.
- If step 1 shows a `failed` or an `error` on the base, stop and report it under `Follow-up:` with its root cause if known. Do not fix it in this PR.
- If step 11 shows a split other than the expected one, stop: a new test that passes on `main@origin` (other than the raw-rule load test) does not prove its criterion. Fix the test in the step that added it, then run steps 10 and 11 again.
- If a step shows that a design choice is wrong (for example a design invariant that a test proves false), stop before the commit, and report to the Delivery Lead with the evidence and a proposed replacement choice. The issue then goes back to `design`; the plan does not change the design.
- A CI failure after the push that comes from a commit not in this PR is not fixed here. Report it under `Follow-up:` with its root cause if known.
