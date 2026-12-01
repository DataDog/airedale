# Codex engine applies the scenario's effort, max_turns and allowed_builtin_tools

This document covers [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31). Facts were checked on `DataDog/airedale` `main` at `70deee5`, in the installed `openai-codex==0.171.0` wheel, in the Codex source at tag `rust-v0.171.0`, and in local runs of the pinned Codex binary against a fake model server. A "local run" below means such a run.

Tier: Medium. Risk: risky (it changes how a Codex run executes, stops and declares tools).

## Summary

- **`effort`:** the Codex runner sends the scenario's `effort` on each turn. It accepts only the 8 names of the pinned SDK enum, and it refuses any other value before Codex starts. The default `effort = "medium"` is sent too.
- **`max_turns`:** the runner counts model requests. A model request is one call from Codex to the model API. When the count goes above `max_turns`, the runner interrupts the turn and the run fails, as Claude and pi do. The default `max_turns = 64` applies to Codex too. The `max_iterations` value in the agent manifest is then true.
- **`allowed_builtin_tools`:** for an explicit list, the runner turns off each Codex built-in tool that the list does not allow, when Codex has a control for it. Codex has no control to remove `apply_patch`. When the list does not allow file edits, the runner denies all approval requests, so `apply_patch` stays declared but cannot change files. The agent span records each tool that the runner could not remove and each name that it ignored. The runner always turns off `request_user_input`, because no user can answer in an Airedale run.
- **Main risk:** Codex runs that needed more than 64 model requests now fail. Runs on models with a default effort of `low` now use `medium`, so their cost and latency go up.

## Problem

`create_runner` gives the same `allowed_builtin_tools`, `max_turns` and `effort` to each engine (`src/airedale/harness/__init__.py:79-125`). Claude applies all three. Pi applies all three. The Codex runner stores them (`src/airedale/harness/codex.py:119-126`), but `_run_agent` sends none of them (`codex.py:161-178`).

### `effort` is not sent

`thread.run()` gets `approval_mode`, `cwd`, `model` and `sandbox`, but not `effort`. The pinned SDK accepts `effort` on `AsyncThread.run()` and `AsyncThread.turn()` (`openai_codex/api.py:687-766`). So Codex uses the default effort of the model. That default is different for each model: in the bundled model catalog (`codex-rs/models-manager/models.json`), `gpt-6.2-sol`, `gpt-6-astra` and `gpt-5.6-sol` default to `low`, and `gpt-5.5` and `gpt-6-sol` default to `medium`.

### `max_turns` is not applied, but telemetry says it is

The SDK has no turn cap (`ThreadStartParams` and `TurnStartParams` have no such field). Airedale sets `max_turns = 64` for every scenario by default (`src/airedale/config/experiment.py:609`). `_build_agent_manifest` writes it as `max_iterations` in the Codex agent manifest (`src/airedale/harness/base.py:468-469`). So LLM Observability shows a cap that does not exist.

### `allowed_builtin_tools` is not applied

The thread always starts with `Sandbox.read_only` and `ApprovalMode.auto_review` (`codex.py:163-177`). `_effective_builtin_tools` always reports `shell`, `apply_patch`, `update_plan` and `web_search` (`codex.py:94`, `codex.py:132-145`). That list is also wrong for the default case: in a local run on `gpt-5.5` with no tool config, Codex declares `exec_command`, `write_stdin`, `request_user_input`, `apply_patch`, `view_image`, `get_goal`, `create_goal`, `update_goal`, `tool_search` and `web_search`, and does not declare `update_plan`.

`AGENTS.md:220-223` calls the field "informational only" for Codex. [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31) calls the same gap a bug. The two texts are in conflict. With `ApprovalMode.auto_review`, a Codex reviewer can approve a request to go out of the read-only sandbox, so a "no built-in tools" scenario can still change files.

## Why it matters

- Airedale exists to compare providers under the same conditions. Today an `openai/` cell of a "no built-in tools, low effort, 2 turns" scenario runs with a shell, the model's default effort and no cap. Its scores, tokens and latency are not comparable with the `anthropic/` cell.
- The manifest says that a cap applied, and it lists tools that the model did not have. A reader of LLM Observability has no sign that the comparison is biased.
- A Codex run that loops has no limit except a wall-clock timeout, which Airedale does not have yet ([DataDog/airedale#33](https://github.com/DataDog/airedale/issues/33)).

## Solution

### Typical case

Scenario: `allowed_builtin_tools = ["Read", "Grep"]`, `max_turns = 2`, `effort = "low"`, model `openai/gpt-5.5`.

1. Before Codex starts, the runner checks `effort`. `"low"` is valid.
2. The runner maps the tool list. `Read` and `Grep` map to the Codex `shell` tool. No name allows file edits. So the run has: shell on; web search, plan tool, image view, goal tools, sub-agents and `request_user_input` off; approval mode `deny_all`; sandbox `read_only` (as today).
3. The runner starts the thread, then starts one turn with `effort="low"`.
4. The model asks for `ls`, then for `grep`, then for a third command. After the third model response, the count is 3, which is above 2. The runner interrupts the turn.
5. The run fails with `codex exceeded max_turns=2`. The spans show the partial transcript (2 shell calls and the third call). The experiment records a task error for this run.
6. The agent manifest has `max_iterations: 2` and the tools `shell` and `apply_patch`. The agent span metadata has `codex_unremovable_builtin_tools: ["apply_patch"]`.

### `effort`

- **Accepted values:** `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`. These are the declared members of `ReasoningEffort` in the pinned SDK (`openai_codex/generated/v2_all.py:4099-4107`). Reason: the SDK enum accepts any non-empty string through `_missing_` (`v2_all.py:4109-4116`), so a typo such as `"hgih"` reaches the server with no error. The declared members are the only fixed list that the pinned SDK gives.
- **Any other value:** the run fails with `unsupported Codex effort 'hgih' (expected one of: none, minimal, low, medium, high, xhigh, max, ultra)`. The check runs in `_check_before_probe`, so no MCP server and no Codex process starts. Reason: this is the same behavior as Claude (`_claude_effort`, `src/airedale/harness/claude.py:1048-1053`), and a silent fallback such as the pi warning (`src/airedale/harness/pi.py:836-842`) would hide a typo in a comparison.
- **Where it is sent:** on `AsyncThread.turn()`, as a `ReasoningEffort` member (imported from the public `openai_codex.types`). `None` sends nothing, so Codex uses its default.
- **Default `"medium"`:** sent as any other value. Reason: Claude also receives `medium` by default, so the two engines then run at the same requested effort. The cost: runs on models with a default of `low` now reason more, and use more tokens and time. The README states this change.
- **Per-model limits:** Codex can replace an effort that the model does not support (`codex-rs/core/src/session/model_catalog_settings.rs:26-62`). The result depends on the model catalog that Codex loaded. In a local run on `gpt-5.5`, `ultra` was sent as `xhigh`, and `max` was sent unchanged. Airedale cannot see the effective value through the pinned SDK in this change. The agent span records the requested `effort`, and the README states that Codex can change it.

### `max_turns`

**What it counts.** One count is one model request. Reason: Claude's `max_turns` counts model round-trips, and pi counts `turn_start` events, one for each model call (`pi.py:1587-1590`). A Codex SDK "turn" is one prompt and can contain many model requests, so counting `turn/started` would give 1 for every run.

**The signal.** Codex sends `thread/tokenUsage/updated` after each sampling request that returns usage (`codex-rs/core/src/session/turn.rs:3867-3873`). It also sends the same notification when rate limits change or when it estimates the context again (`codex-rs/core/src/session/mod.rs:5855-5907`). Those extra notifications do not add to the cumulative `total` usage. So the runner counts one model request for each `thread/tokenUsage/updated` of this turn where the cumulative total goes up. The runner computes that total with `UsageMetrics.from_codex(...).total_tokens`, which is `total_tokens`, or `input_tokens + output_tokens` when `total_tokens` is 0 (`src/airedale/types.py:149-161`). Reason: a gateway that fills only the input and output counts passes the usage check of Airedale, so the cap must see the same total.

**One stream consumer.** The runner calls `thread.turn()` and reads `handle.stream()` once. It does not call `thread.run()` or `handle.run()`. Reason: `run()` reads the same stream (`api.py:895-901`), and a second reader would lose events. While it reads the stream, the runner collects what `run()` collects today (`openai_codex/_run.py:102-135`): the items of `item/completed`, the last usage of `thread/tokenUsage/updated`, and `turn/completed`. It selects each event by `event.method` and the `turn_id` of the payload, and it reads the payload by attribute, as `_codex_output_segments` reads items (`codex.py:271-281`). The final answer is the text of the last `agentMessage` item with phase `final_answer`, else the last one with no phase, as in `_run.py:45-57`. Reason: `openai_codex.types` does not export `ItemCompletedNotification`, `AgentMessageThreadItem` or `MessagePhase`, and the private `_collect_async_turn_result` can change in any SDK release.

**When the cap is exceeded:**

1. When the count becomes `max_turns + 1`, the runner calls `handle.interrupt()` once.
2. When `interrupt()` raises `InvalidRequestError` (from the public `openai_codex.errors`), the runner ignores it. Reason: in a local run, a final-answer response sends its usage just before `turn/completed`, so the turn can end before the interrupt arrives. Codex then answers `no active turn to interrupt`. Any other error from `interrupt()` stops the drain at once (the next step is skipped), and the runner logs it.
3. The runner continues to read the same stream until `turn/completed` arrives (status `interrupted`, or `completed` after the race above), for at most 30 seconds. Reason: the items that arrive before completion belong in the partial transcript, and the upstream test shows that an interrupt ends the turn with `interrupted` (`codex-rs/app-server/tests/suite/v2/turn_interrupt.rs:148-169`). The 30-second limit makes sure that a server that does not answer cannot block the run. Leaving the `AsyncCodex` context then stops the Codex process.
4. In every case of steps 2 and 3, the runner returns `AgentRunResult` with the collected items and usage, and `error=RuntimeError("codex exceeded max_turns=<n>")`. So the spans still show the partial transcript (`base.py:711-712`). The run fails even when the last model request gave a final answer. Reason: Claude ends with `error_max_turns` and pi fails in the same case, so a run that needs more than `max_turns` model requests fails on all 3 engines.

The cap allows `max_turns` model requests. Codex reports a request only after the response is complete, so request number `max_turns + 1` is sent and paid before the runner sees it. Pi has the same limit, because it can stop only after `turn_start`.

**Other outcomes:** a turn with status `completed` and a count not above the cap gives the answer, usage and items as today. A turn with status `failed` raises its error message as `run()` does today (`_run.py:60-65`). A turn with status `interrupted` that the runner did not interrupt fails with `codex turn interrupted`.

**Default `max_turns = 64`:** applied as any other value. Reason: rejecting or ignoring the default would keep the Codex cell different from the Claude cell, which is the bug. The error message names the cap, so a scenario that needs more model requests can raise `max_turns`.

**`max_iterations`:** the manifest keeps `max_iterations = max_turns`. With the cap enforced, the value is now true. `None` writes no value, as today.

### `allowed_builtin_tools`

**Codex tool controls.** The pinned Codex has these controls (`codex-rs/core/config.schema.json`, `codex-rs/core/src/tools/spec_plan.rs`). The local runs confirm the result of each control.

| Codex tools | Control | Source |
| --- | --- | --- |
| `shell` (declared as `exec_command` and `write_stdin` when unified exec is on) | `features.shell_tool = false` removes it | `spec_plan.rs:1289-1297` |
| `web_search` | `web_search = "disabled"` removes it | `spec_plan.rs:736-751`, `spec_plan.rs:1720-1741` |
| `update_plan` | `tools.update_plan.enabled` (default `false`) | `spec_plan.rs:1357-1359`, schema `UpdatePlanToolConfig` |
| `view_image` | `features.view_image = false` removes it | `spec_plan.rs:1497-1509` |
| `get_goal`, `create_goal`, `update_goal` | `features.goals = false` removes all 3 | schema `features.goals`, local run |
| sub-agent tools (declared as `multi_agent_v1` on models outside the catalog) | `features.multi_agent = false` removes them | schema `features.multi_agent`, local run |
| `request_user_input` | `tools.experimental_request_user_input.enabled = false` removes it | `spec_plan.rs:1373-1405`, schema `ExperimentalRequestUserInput` |
| `apply_patch` | none: Codex adds it when the model catalog gives the model a patch tool type | `spec_plan.rs:1483-1486` |
| `tool_search` | none: Codex adds it when the model supports search and some tools are deferred | `spec_plan.rs:425-449` |

`apply_patch` depends on the model: in a local run, Codex declared it for `gpt-5.5` and did not declare it for a model outside the catalog. `tool_search` only finds tools that the run already has as deferred tools, so it adds no capability.

**Names that the list accepts for Codex.** The Codex names, and the Claude names that have the same job. Reason: one `allowed_builtin_tools` list in `[defaults]` must work for every engine, as the pi aliases do (`PI_TOOL_ALIASES`, `pi.py:184-193`).

| Codex tools | Names that allow them |
| --- | --- |
| `shell` | `shell`, `Bash`, `BashOutput`, `KillShell`, `Read`, `NotebookRead`, `Grep`, `Glob`, `LS` |
| `apply_patch` | `apply_patch`, `Edit`, `MultiEdit`, `Write`, `NotebookEdit` |
| `web_search` | `web_search`, `WebSearch`, `WebFetch` |
| `update_plan` | `update_plan`, `TodoWrite` |
| `view_image` | `view_image` |
| goal tools | `get_goal`, `create_goal`, `update_goal` (one name turns on all 3, because one control covers them) |
| sub-agent tools | `multi_agent`, `Task` |

`Read`, `Grep`, `Glob` and `LS` map to `shell`, because Codex reads files only through its shell. In the read-only sandbox, with `deny_all`, that shell cannot write files. `Task` maps to the sub-agent tools, because both start a sub-agent.

**Rules:**

- **Always:** `request_user_input` is off. Reason: an Airedale run has no user who can answer, and Claude's full built-in set (`CLAUDE_BUILTIN_TOOLS`, `claude.py:87-105`) has no question tool. No name turns it on. A name `request_user_input` in the list is ignored with a warning.
- **List omitted (all allowed):** no other tool config is set, and the approval mode stays `auto_review`. Reason: this keeps today's tools for default runs. The reported set (`CODEX_BUILTIN_TOOLS`) changes to what Codex declares for a catalog model with this config: `shell`, `apply_patch`, `web_search`, `view_image`, `get_goal`, `create_goal`, `update_goal`, `tool_search`. `update_plan` leaves the list, because Codex turns it off by default. The local Codex test on `gpt-5.5` keeps this constant and the declared tools equal. For other models the set can differ (for example sub-agent tools, or no `apply_patch`). The README states this limit.
- **Explicit list (also `[]`):** each Codex tool in the controls table that no name allows is turned off with its control. `update_plan` is turned on only when a name allows it.
- **File edits not allowed:** when no name allows `apply_patch`, the approval mode is `ApprovalMode.deny_all` (approval policy `never`, `openai_codex/_approval_mode.py:34-35`). With the read-only sandbox, `apply_patch` and the shell then cannot change files. In a local run, the patch was rejected and no file was written. Reason: `apply_patch` cannot be removed, and `auto_review` can approve a write outside the sandbox. A rejected `apply_patch` call still uses 1 model request, so it counts toward `max_turns`. A Claude cell with no tools cannot spend a request this way. This is the cost of keeping the run.
- **File edits allowed:** the approval mode stays `auto_review`, as today.
- **Names with no Codex tool** (for example `ExitPlanMode`): the run continues. The runner logs one warning, and the agent span metadata has `codex_ignored_builtin_tools`. Reason: a scenario that is shared with Claude can name Claude-only tools, and failing the Codex cell would stop the comparison. The warning keeps the difference visible.
- **Tools that Codex keeps:** the constant `CODEX_UNREMOVABLE_BUILTIN_TOOLS` lists them. Its value is `("apply_patch",)`, and it also gets `tool_search` if the local Codex test with `[]` on `gpt-5.5` shows it. For an explicit list, the manifest and the `llm` span tool definitions list the allowed tools plus each tool in this constant that the list does not allow. The agent span metadata has `codex_unremovable_builtin_tools` with those tools. Reason: the manifest must show what the model had, not what the scenario asked for. For a model outside the catalog, Codex does not declare `apply_patch`, so the manifest lists 1 tool too many. The README states this limit.

**`AGENTS.md` conflict.** [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31) is correct: the field is applied for Codex where Codex has a control. `AGENTS.md` and `README.md` change to say which Codex tools each name controls, that `apply_patch` stays declared with writes denied, and that `request_user_input` is always off.

**Boundary with [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).** This change adds no scenario field. The sandbox stays `read_only`. The approval mode changes only as a result of `allowed_builtin_tools`. A tool-call guard, a sandbox level that a scenario can select, and a clean subprocess environment stay in [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).

## Data flow

### Tool list to Codex controls

```mermaid
flowchart TD
    A["scenario allowed_builtin_tools"] -->|"every run"| R["request_user_input off"]
    A -->|"omitted"| B["no other tool config, approval auto_review"]
    A -->|"explicit list, also []"| C["map each name with the alias table"]
    C -->|"name with no Codex tool"| D["warning and codex_ignored_builtin_tools"]
    C -->|"Codex tools allowed"| E["turn off each controllable tool not allowed"]
    E -->|"apply_patch not allowed"| F["approval deny_all, apply_patch stays declared"]
    E -->|"apply_patch allowed"| G["approval auto_review"]
    F --> H["codex_unremovable_builtin_tools"]
    B --> I["thread_start with sandbox read_only"]
    F --> I
    G --> I
    I --> J["manifest and llm span list the tools that Codex declares"]
```

An explicit list always ends with each controllable tool off unless allowed. Only the tools in `CODEX_UNREMOVABLE_BUILTIN_TOOLS` stay, and `apply_patch` cannot write. The omitted case keeps today's tools, except `request_user_input`.

### One run with a turn cap

```mermaid
sequenceDiagram
    participant R as CodexRunner
    participant C as Codex app-server
    R->>R: check effort (refuse unknown value, nothing started)
    R->>C: thread_start(sandbox read_only, approval mode, tool config)
    R->>C: turn(prompt, effort)
    C-->>R: turn handle
    loop one reader of handle.stream(), select by event.method
        C-->>R: item/completed (keep the item)
        C-->>R: thread/tokenUsage/updated (count when total goes up)
    end
    alt count is above max_turns
        R->>C: interrupt()
        C-->>R: ok, or InvalidRequestError "no active turn" (ignored)
        C-->>R: turn/completed, interrupted or completed (wait at most 30 s)
        R->>R: run fails "codex exceeded max_turns=n", spans keep partial transcript
    else turn/completed, status completed
        R->>R: answer, usage, items as today
    else turn/completed, status failed
        R->>R: raise the turn error as today
    end
```

Only one reader consumes the stream, so no event is lost. The run fails on the cap in every case, also when the turn ends before the interrupt arrives.

## Assumptions and constraints

### Assumptions

- **One usage increase for each model request.** This comes from the Codex source (`turn.rs:3867-3873`, `mod.rs:5708-5907`). The local Codex test checks it: the fake model server counts the requests that it receives, and that count must equal Airedale's count.
- **Usage is present.** A gateway that sends no usage gives no count, so the cap does not apply. Airedale already fails a run with no usage (`_raise_if_missing_usage`), so such a run cannot succeed without the cap.
- **Sub-agents.** A Codex sub-agent runs in another thread, and its notifications are not in this turn's stream. So the cap counts only the model requests of the main agent, as for Claude.
- **Compaction.** A compaction that calls the model adds to `total` usage, so it counts as a model request. This is correct, because it is a model call.
- **`deny_all` blocks writes.** With approval policy `never` and the read-only sandbox, Codex rejects a patch. A local run showed this, and the local Codex test checks it.
- **Tool inventory.** The controls table and the 2 constants come from the pinned binary. An SDK upgrade can add a built-in tool. The local Codex test then fails, because the declared tools no longer match the constants.

### Constraints

- No new dependency, no new scenario field, no new CLI flag.
- Unit tests stay offline and use `codex_factory` with a fake client.
- The runner imports only from the public `openai_codex`, `openai_codex.types` and `openai_codex.errors` modules.
- The local Codex test uses the `openai-codex-cli-bin` binary that the lock file already installs, and a fake model server on `localhost`. It uses no network and no real credentials.
- No change for Claude and pi.

### Out of scope

- A table of every scenario field for each engine, and a CI recipe: [DataDog/airedale#44](https://github.com/DataDog/airedale/issues/44).
- A tool-call guard, a configurable sandbox, and a clean subprocess environment: [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).
- A wall-clock timeout for each run: [DataDog/airedale#33](https://github.com/DataDog/airedale/issues/33).

## Alternatives considered

- **Count `turn/started`:** simple, but it fires once for each prompt, so the count is always 1 and the cap never applies.
- **Count tool-call items (`item/started`):** close to model requests, but parallel tool calls in one response count more than once, and the final response has no tool call. The count would not match Claude or pi.
- **Interrupt at `max_turns` when the last response asked for a tool:** it saves the extra paid request, but it depends on the order of items and usage events, which the pinned SDK does not document. The extra request costs at most 1 of 65 requests with the default cap.
- **Reject `max_turns` for Codex, or report it as not supported:** simpler, but every Codex run would fail or show a difference from Claude, because the default is 64.
- **Validate `effort` against the model catalog of each model:** more exact, but it needs a `model/list` call before each run, and a gateway can serve models that are not in the catalog. Codex changes an unsupported value itself.
- **Warn and continue on an unknown `effort`:** it matches pi, but a typo then runs at the default effort with no sign in the results.
- **Import the notification types from `openai_codex.generated.v2_all`:** typed, but that module is generated and not in the public exports, so a release can rename it. Selecting by `event.method` uses only the documented method names.
- **Keep `allowed_builtin_tools` informational:** no risk to current runs, but the bias that [DataDog/airedale#31](https://github.com/DataDog/airedale/issues/31) reports stays.
- **Refuse a Codex run when the list excludes `apply_patch`:** fully honest, but `[]` is a common scenario, and every Codex cell of it would fail. `deny_all` gives the same result for files. The remaining cost is 1 model request for each rejected patch.
- **Keep `request_user_input` in the omitted case:** no change to default runs, but the tool waits for an answer that no user can give, and Claude's full set has no such tool.
- **Use a Codex hook to deny `apply_patch`:** it could remove the tool call, but it is not verified that the pinned Codex loads hooks from Airedale's isolated `CODEX_HOME`.

## Success criteria and verification

### Success criteria

- An `openai/` cell receives the scenario's `effort`, stops at its `max_turns`, and has only the built-in tools that the list allows, plus the tools in `CODEX_UNREMOVABLE_BUILTIN_TOOLS`. `apply_patch` cannot write when the list does not allow it.
- Each difference that remains is visible in the agent span metadata and in the docs.
- The agent manifest reports only a cap that applies, and the tools that Codex declares for a catalog model.
- Runs with the list omitted keep today's tools and approval mode, except `request_user_input`.

### Acceptance criteria

Each line gives the check type and the expected result.

- **Unit test, effort sent:** `effort = "low"` gives `effort=ReasoningEffort.low` on `turn()`. The default `"medium"` gives `ReasoningEffort.medium`. `None` sends no effort.
- **Unit test, effort refused:** `effort = "hgih"` fails with the message that lists the 8 values, and the fake `codex_factory` is never called.
- **Unit test, effort list:** the accepted list equals the declared members of `ReasoningEffort` in the installed SDK. An SDK upgrade that changes the enum makes this test fail.
- **Unit test, cap:** `max_turns = 2` and a fake stream with 3 usage increases: `interrupt()` is called once, the run fails with `codex exceeded max_turns=2`, and the spans keep the items that arrived before completion.
- **Unit test, interrupt race:** `max_turns = 2`, the third usage increase comes from a final answer, `interrupt()` raises `InvalidRequestError`, and `turn/completed` arrives with status `completed`. The run fails with `codex exceeded max_turns=2`, and the spans keep the items and usage.
- **Unit test, other interrupt error:** `interrupt()` raises another `CodexError`. The run fails with the cap error, keeps the items collected so far, and does not wait for the drain limit.
- **Unit test, duplicate usage:** 2 usage notifications with the same total count once.
- **Unit test, usage without `total_tokens`:** usage notifications where `total_tokens` is 0 and `input_tokens + output_tokens` goes up count as model requests, and the cap applies.
- **Unit test, under the cap:** 2 usage increases with `max_turns = 2`: no interrupt, and the answer, usage and items equal those of today's `run()` path for the same events.
- **Unit test, single reader:** the fake handle raises if `run()` is called or if `stream()` is read twice. The cap and the normal path pass.
- **Unit test, events of another turn:** `item/completed` and usage events with a different `turn_id` are not collected and not counted.
- **Unit test, no completion after interrupt:** the fake stream never sends `turn/completed`. The run fails with the cap error after the drain limit (set short in the test).
- **Unit test, no cap:** `max_turns = None` never calls `interrupt()`.
- **Unit test, failed and foreign interrupt:** a turn with status `failed` raises its error. A turn with status `interrupted` that the runner did not interrupt fails with `codex turn interrupted`.
- **Unit test, tools omitted:** only `request_user_input` is turned off; approval `auto_review`; sandbox `read_only`; manifest built-ins equal `CODEX_BUILTIN_TOOLS`.
- **Unit test, tools `[]`:** shell, web search, plan, image view, goals, sub-agents and `request_user_input` are off; approval `deny_all`; manifest built-ins equal `CODEX_UNREMOVABLE_BUILTIN_TOOLS`; metadata `codex_unremovable_builtin_tools` has the same tools.
- **Unit test, Claude names:** `["Read", "Grep"]` gives shell on, approval `deny_all`, manifest built-ins `shell` plus the unremovable tools. `["Edit"]` gives shell off and approval `auto_review`. `["Task"]` turns on sub-agents. `["ExitPlanMode", "request_user_input"]` logs warnings and sets `codex_ignored_builtin_tools` to both names.
- **Unit test, manifest:** a Codex run with `max_turns = 2` writes `max_iterations: 2`.
- **Local Codex test** (real Codex binary from the lock file, fake model server on `localhost`, model `gpt-5.5`, no network, skipped on Windows because it tests Codex, not the host), **tools `[]`:** the `tools` of the first model request are exactly the tools in `CODEX_UNREMOVABLE_BUILTIN_TOOLS`. There is no `exec_command`, `write_stdin`, `web_search`, `update_plan`, `view_image`, goal tool, sub-agent tool or `request_user_input`.
- **Local Codex test, omitted:** the `tools` of the first request, with `exec_command` and `write_stdin` reported as `shell`, equal `CODEX_BUILTIN_TOOLS`, and they do not contain `request_user_input`.
- **Local Codex test, model outside the catalog:** with `[]`, the `tools` of the first request contain no sub-agent tool.
- **Local Codex test, cap:** the fake model always asks for a tool. With `max_turns = 2`, the run fails with the cap error, and the fake server received exactly 3 model requests.
- **Local Codex test, cap on a final answer:** the fake model asks for a tool twice, then gives a final answer. With `max_turns = 2`, the run fails with the cap error and has the 3 responses in its items, with no other error.
- **Local Codex test, effort:** with `effort = "low"`, the request body has `reasoning.effort = "low"`.
- **Local Codex test, writes denied:** with `[]`, the fake model asks `apply_patch` to add a file. The file does not exist after the run, and the request counts toward `max_turns`.
- **Docs check:** `AGENTS.md` and `README.md` no longer call the field informational for Codex. They state the alias table, the tools that stay, the limit for models outside the catalog, that `request_user_input` is always off, the model-request cap, and that Codex can change an effort.
- **Command check:** `uv run pytest`, `uv run ruff check`, `uv run ruff format --check .` and `uv run pyright` pass.
- **Diff check:** no change to `pyproject.toml` or `uv.lock`, no new scenario field, and no import from `openai_codex.generated` or a private `openai_codex` module.

### Review requirements

- The Reviewer does a standard review. The Adversarial Reviewer attacks the pull request, because the change is risky.
- The Reviewer checks that only one code path reads `handle.stream()`, and that `run()` is never called on the handle.
- The Reviewer checks that the cap error is raised on every path where the count is above `max_turns`, also when `interrupt()` raises and when completion arrives first.
- The Reviewer compares the controls table and the alias table in the code with this document, and checks that each name that is not in the alias table is ignored with a warning.
- The Reviewer checks that each acceptance criterion has a test or a recorded check in the pull request.
- Romain approves the design and the plan, and merges.

### Rollout and recovery

There is no live service. The change applies in the next release. The release note states the 3 behavior changes for Codex: the cap of 64 model requests, the effort of `medium` sent by default, and `request_user_input` always off. To recover, revert the commit. No data or configuration depends on it. A scenario that fails on the cap can raise `max_turns`.
