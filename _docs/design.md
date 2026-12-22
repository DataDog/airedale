# Design: cross-engine canonical tool names for the `tool_calls` evaluator

## Problem statement

### Current behavior

The `tool_calls` evaluator compares rule strings with raw tool names. It does not know which engine wrote a name.

- Observed: the evaluator reads `output["tool_calls"][].name`, and a rule matches by exact, case-sensitive string or by a trailing-`*` prefix (`src/airedale/scoring/deterministic.py:182-185`). The details list up to 50 sorted raw names (`deterministic.py:197`).
- Observed: config accepts any non-empty string with an optional trailing `*`. It does not check names (`src/airedale/config/experiment.py:974-983`).
- Observed: each harness writes its own names for the same job:
  - Claude writes SDK names such as `Bash`, `Read`, `Write`, `Edit` (`src/airedale/harness/claude.py:681-696`), MCP tools as `mcp.<server>.<tool>` (`claude.py:1091-1096`), sub-agents as `claude.nested_agent` (`claude.py:712`), and `claude_tool` when it lost the name (`claude.py:686`).
  - Codex writes `shell` (`src/airedale/harness/codex.py:756`), `apply_patch` for one patch over many files (`codex.py:784`), `web_search` (`codex.py:801`), `mcp.<server>.<tool>` from the raw App Server fields (`codex.py:846-850`), `codex.collab_agent.<tool>` (`codex.py:868`) and `codex.dynamic_tool.<tool>` (`codex.py:886`).
  - Pi writes `read`, `bash`, `edit`, `write`, `grep`, `find`, `ls`, and `powershell` on Windows (`src/airedale/harness/pi.py:164-166`). It writes MCP tools as `mcp__<server>__<tool>`, with each character outside letters, digits and `_` replaced by `_`, and a hash suffix when the name is longer than 64 characters or collides (`src/airedale/mcp.py:318-377`). Nested `codemode` calls use the same names (`pi.py:1948-1964`). It writes `unknown` for an empty name (`pi.py:1969`).
- Observed: the Claude MCP split uses `maxsplit=2`. A server called `a__b` with tool `c` becomes `mcp.a.b__c` (`claude.py:1093-1095`).

### Impact

- The README example `forbid = ["Write", "write", "apply_patch"]` (`README.md:488`, `examples/experiment.toml:157`) is meant to stop file changes. It misses Claude `Edit`, `MultiEdit` and `NotebookEdit`, and Pi `edit`. An agent that edits a file passes. (Inferred from the name lists above.)
- `require = ["mcp.*"]` fails on each Pi run, also when Pi called an MCP tool. `forbid = ["mcp.*"]` passes on each Pi run, also when Pi called an MCP tool. (Observed: Pi names start with `mcp__`, not `mcp.`.)
- A rule written for one engine gives a wrong pass or a wrong fail on another engine, and nothing tells the user.

### Goals

1. One rule gives the same result on Claude, Codex and Pi for the jobs that the engines share, and for MCP tools.
2. Each rule that works today keeps its result for the calls it matches today.
3. A canonical name states only what the run proves, except in 3 inferred cases that the design and the README name: a Pi MCP tool found from Pi's report in the call result, a Pi MCP tool found from the probe catalog, and a Claude server name with characters outside letters, digits, `_` and `-`.
4. The run details show which cross-engine names the run produced.
5. The README says clearly what a name match does not prove.

### Exclusions

- Guards that stop a tool call before it runs: [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).
- Raw tool output and error text policy across harnesses: a separate issue (no GitHub issue yet).
- Sending `tool_calls` or the workspace diff to the LLM judge: [DataDog/airedale#38](https://github.com/DataDog/airedale/issues/38).
- Reading tool arguments, or parsing shell commands, to find what a call did.

## Proposed solution

Each harness gives each tool call one more field, `canonical_name`, when it builds the run output. The evaluator matches each rule against the raw `name` and against `canonical_name`. The raw `name` does not change.

```mermaid
flowchart LR
  E[Engine events<br/>Claude SDK / Codex App Server / pi JSON] --> H[Harness parser<br/>AgentToolCall.name unchanged<br/>+ mcp_identity when the engine reports it]
  K[Known MCP servers<br/>scenario + repo servers;<br/>Pi probe catalog when present] --> R[ToolNameResolver<br/>one per run, per engine]
  H --> B[tool_call_records]
  R --> B
  B --> O["output.tool_calls[]<br/>name + canonical_name"]
  C[Config load<br/>tool. rules checked] --> V[ToolCallsEvaluator]
  O --> V
  V --> D[score + details<br/>failed_forbid, failed_require,<br/>tool_names, canonical_names]
```

### Canonical vocabulary

There are six canonical names for built-in tools, plus three forms for MCP tools. Each built-in canonical name is a group of tools that do the same job on two or more engines.

| Canonical name | Claude | Codex | Pi |
|---|---|---|---|
| `tool.shell` | `Bash`, `BashOutput`, `KillShell` | `shell` | `bash`, `powershell` |
| `tool.file_read` | `Read`, `NotebookRead` | none (reads through `shell`) | `read` |
| `tool.file_change` | `Write`, `Edit`, `MultiEdit`, `NotebookEdit` | `apply_patch` | `write`, `edit` |
| `tool.file_search` | `Grep`, `Glob`, `LS` | none (searches through `shell`) | `grep`, `find`, `ls` |
| `tool.web` | `WebSearch`, `WebFetch` | `web_search` | none |
| `tool.subagent` | `Task`, `Agent`, `claude.nested_agent` | each name that starts with `codex.collab_agent.` | none |
| `mcp.<server>.<tool>`, `mcp.<server>.*` or `mcp.*` | `mcp.<server>.*` or `mcp.*` | `mcp.<server>.<tool>` | any of the three forms |

All other names get no canonical name. Examples: Claude `TodoWrite`, `ExitPlanMode`, `SlashCommand`, `Skill`, `claude_tool`; Codex `codex.dynamic_tool.*`; Pi `codemode`, `list_mcp_resources`, `list_mcp_resource_templates`, `read_mcp_resource`, `unknown`, and repo extension tools. They stay matchable by their raw name.

Reasons for the vocabulary:

- **Groups only, no finer names.** `apply_patch` maps to `tool.file_change` as one group. The evaluator does not read `arguments.changes`. Reason: Claude `Write` and Pi `write` can create or replace a file, and the name does not tell which. A finer name such as "create" would exist on some engines only, so a rule on it would pass on the others without a sign. A group cannot have this problem. The workspace capture and the `command` check are the correct tools to see which files changed.
- **`shell`, `bash` and `powershell` are one group.** The three run a command in a shell. The evaluator does not parse the command, because a command can do anything.
- **A new `tool.` prefix.** No engine writes a built-in name that starts with `tool.` (observed in the name lists above). So no rule that exists today changes meaning because of a built-in canonical name, except the prefix rules in invariant 3. `tool.*` selects all built-in groups, and `tool.file_*` selects the three file groups.
- **The table is per engine.** A Pi extension tool called `Write` or `shell` gets no canonical name. Reason: only the engine's own built-in tool has the known job.
- **Sub-agents are one group.** `claude.nested_agent`, Claude `Task`/`Agent` and Codex collab-agent calls all hand work to another agent. "No delegation" is a likely rule. The Claude Agent SDK reports `Task` in its init message for the `Agent` tool (https://code.claude.com/docs/en/agent-sdk/python), so both names are in the table.
- **Not reused: `CODEX_TOOL_ALIASES` and `PI_TOOL_ALIASES`** (`codex.py:136-146`, `pi.py:172-181`). They map many Claude names to one engine tool for `allowed_builtin_tools`. For example, `Read`, `Grep` and `Bash` all map to Codex `shell`. As canonical names, they would make a rule on reading also match shell calls.

### Where the mapping runs, and the output shape

The mapping runs at capture time, in each harness, when it builds the output records. Reason: only the harness knows the engine with certainty, and only the Pi harness sees Pi's own report of each MCP call and the run's tool catalog. The Pi names are sanitized and can have a hash suffix, so the evaluator cannot undo them from the name alone.

- Add: `canonical_name` on each `tool_calls` record, a string or `null`. The key is always present in harness output. Reason: a top-level field is a stable contract next to `name`. The `metadata` field is the engine's free-form data.
- Add: `AgentToolCall.mcp_identity`, the server and tool that the engine itself reports for an MCP call. It is internal: `to_record()` does not write it, so the output gets no other new key. Reason: the engine's report is the best source of which tool ran. For Codex it is proven; for Pi it is inferred (see below).
  - Codex sets it from the `server` and `tool` fields of the App Server item (`codex.py:846-847`).
  - Pi sets it from `result.details.server` and `result.details.tool` of the `tool_execution_end` record, when both are non-empty strings (`pi.py:1556-1561` keeps that `result`). Observed on 2026-12-22 in the installed pi 1.10.0 and 1.11.0 packages: the MCP tool `execute` returns `convertMcpResult`, which writes `details: {server, tool}` from the same registration that gave the tool its name (`pi-coding-agent` bundle, `createMcpToolDefinition` and `convertMcpResult`). `emitToolExecutionEnd` writes the final `result` (`pi-agent-core/dist/agent-loop.js:646`), and nested calls do the same (`pi-coding-agent/dist/core/nested-tool-calls.js`). A call that throws gets `details: {}` (`agent-loop.js:640`), so it has no identity.
  - The Pi report is inferred, not proven. Reason: before pi writes the record, a `tool_result` extension hook can replace `details` (`pi-coding-agent/dist/core/agent-session.js:451-483` and `pi-agent-core/dist/agent-loop.js:601-651`, pi 1.11.0). Repo extensions are part of the experiment (`AGENTS.md:860`), so a repo extension can change the server or the tool in the report.
  - Claude does not set it. Reason: the Claude SDK reports only the composed name.
- Change: the record builders at `src/airedale/harness/base.py:715-720` (Codex and Pi) and `claude.py:194-199` (Claude) call `tool_call_records` with a `ToolNameResolver` for the run. The Pi call builders `_tool_call` and `_nested_call` (`pi.py:1948-1986`) and the Codex builder `_codex_mcp_tool_call` (`codex.py:845-862`) set `mcp_identity`.
- Inputs of the resolver for each engine:
  - Claude: the names of `self.mcp_servers` (scenario servers and `.mcp.json` servers, `src/airedale/harness/__init__.py:115, 198-214`), each with "tools not known". Claude runs only these servers, because the harness sets `strict_mcp_config=True` (`claude.py:324-325`). Reason for "tools not known": the Claude harness does not probe tools, and `tool_names` only pre-approves tools for `allowed_tools` (`claude.py:351-357`). It is not a proven list of what Claude reports.
  - Codex: no server input. The identity of each MCP call is enough.
  - Pi: each server of `_reported_mcp_servers()` (scenario servers and repo `.pi/mcp.json` servers, `pi.py:528-545`). A server gets a tool list only when the probe catalog `run_result.mcp_tool_metadata` (`pi.py:307`) has entries for it. The probe lists all tools of a server, also the tools that `tool_names` hides (`mcp.py:617-619`). It runs only with LLMObs on (`base.py:774-778`), and experiments always turn LLMObs on (`src/airedale/experiment.py:303`). A failed probe gives no entries (`mcp.py:639-644`). A repo server is never probed (`pi.py:535`) and has no `tool_names` (`src/airedale/pi_mcp.py:112-134`), so it always has "tools not known". `tool_names` is not a tool list for the resolver. Reason: it does not contain the hidden tools that can share a sanitized name with a listed tool.
- The probe catalog is a different MCP session than Pi's. The probe opens its own session before Pi starts (`mcp.py:804-828`, `pi.py:275-292`). So a tool found from the catalog is inferred, not proven. Pi's own report has priority over the catalog. Reason: it comes from the session that ran the call, and it can be wrong only if an extension hook replaces it.
- Records without `canonical_name`, or with a value that is not a string, match by raw `name` only. Examples: hand-built outputs in tests, and outputs that a Python check builds.
- No change: the LLMObs tool spans. Reason: they are not part of the evaluator contract.

### MCP names

A canonical MCP name has one of three forms:

- `mcp.<server>.<tool>`: the server and the tool are known. `<server>` is the configured server name, and `<tool>` is the tool name that the server lists.
- `mcp.<server>.*`: the server is known, but not the tool.
- `mcp.*`: only the fact that the call is an MCP call is known.

The `*` at the end is part of the name. An exact rule never ends with `*`, because config reads a trailing `*` as a prefix marker. So an exact rule never matches the forms `mcp.<server>.*` and `mcp.*`. A prefix rule matches them only when it is at least as wide: `mcp.docs-api.*` and `mcp.*` match `mcp.docs-api.*`, but `mcp.docs-api.get*` does not. These are the same forms that Claude and Codex rules use today, so `mcp.*` and `mcp.<server>.*` rules keep their meaning.

**Codex:** the canonical name is `mcp.<server>.<tool>` from `mcp_identity`. This is the recorded name. Reason: the App Server gives the raw server and tool, so both are proven.

**Claude** (a recorded name that starts with `mcp.`):

1. For each known server, compute its recorded prefix with the existing `_normalize_tool_name("mcp__" + form + "__")` (`claude.py:1091-1096`). Do this for 2 forms: the server name as configured, and the server name with each character outside letters, digits, `_` and `-` replaced by `_`.
   - The second form is inferred, not verified. The Claude permissions documentation (https://code.claude.com/docs/en/permissions) shows examples for dots and spaces only, not a rule for each character.
2. If the prefix of exactly one server starts the name, the canonical name is `mcp.<server>.*`. This fixes the `a__b` case: `mcp.a.b__c` gets `mcp.a__b.*`.
3. Fallback: if neither form of any known server matches, or if 2 or more servers match, the canonical name is `mcp.*`. The raw name keeps the matches of today.

Limit of the second form: if Claude's real rule is not the inferred rule, a call of one server can match the second form of another configured server, and get that server's `mcp.<server>.*`. This needs 2 configured Claude servers whose names differ only in characters outside letters, digits, `_` and `-`. A server name with only letters, digits, `_` and `-` uses the first form, which does not depend on the inferred rule. Pi refuses other server names (`mcp.py:166-169`), so scenarios that also run on Pi cannot have this case.

Reason for no exact tool on Claude: Airedale has no proven tool list for a Claude run, and it is not known whether Claude changes characters in tool names. Exact cross-engine rules still match Claude calls through the raw name, as today. For example, `mcp.docs-api.get-page` matches the recorded `mcp.docs-api.get-page`.

**Pi** (a recorded name that starts with `mcp__`; Airedale gives Pi the pattern `mcp__*` for all MCP tools, `pi.py:185-186`):

1. Pi's report (inferred). If the call has an `mcp_identity` server and tool, and the recorded name is the plain name (`pi_mcp_tool_name`, `mcp.py:318-331`) or the hash name (`_pi_hashed_tool_name`, `mcp.py:372-377`) of that pair, the canonical name is `mcp.<server>.<tool>`. Reason for the name check: it shows that the report agrees with the name of this call. Pi gives a tool only these 2 names (observed in `createMcpToolName` of the installed pi 1.11.0, and in `mcp.py:380-412`). The check does not show that the report came from the registration, because an extension hook can replace it. If the check fails, the resolver ignores the report and goes on with step 2.
2. Find the candidate servers: each known server that can own the name. A server can own the name when one of these is true:
   - the name starts with the Pi prefix of the server, `_pi_plain_tool_name(server, "")` (`mcp.py:358-369`). For example, `docs-api` gives `mcp__docs_api__`.
   - the name ends with `_` and 8 lowercase hex digits, and the Pi prefix of the server starts with the part of the name before these 9 characters. Reason: a hash name keeps only the first 55 characters of the plain name (`mcp.py:372-377`), so it can cut a long prefix.
3. Find the owners: each pair of a candidate server with a known tool list and a tool in that list, where the name is the plain name or the hash name of the pair. The owners can be on different servers. This check includes plain names and hash names of all candidate servers together.
4. Catalog match (inferred). If there is exactly one owner, and each candidate server has a known tool list, the canonical name is `mcp.<server>.<tool>` of that owner.
5. Otherwise, if there is exactly one candidate server, the canonical name is `mcp.<server>.*`.
6. Otherwise, the canonical name is `mcp.*`.

Reason for each condition in step 4: one recorded name can be the plain name of one tool and the hash name of another tool. `tests/test_pi_tool_names.py:90-98` shows this: the hash name of tool `b__c` of server `a` is `mcp__a__b__c_01b8a75b`, which is also the plain name of tool `c_01b8a75b` of server `a__b`. Step 3 finds both owners, so the name gets `mcp.*`. And a candidate server without a tool list can have an unknown tool with the same name, so one owner is not enough then.

Limit of step 4: the catalog comes from the probe session, not from Pi's session. If the 2 sessions list different tools (for example, a server that gives each session its own tool list), the one owner in the catalog can be the wrong tool. Then an exact rule can match the wrong call: a `require` rule can pass, or a `forbid` rule can fail, because of a call of another tool. Step 4 is used only when the call has no Pi report: a call that threw an error, a nested call whose result has no report, or a pi version that does not write the report.

Example: server `docs-api`, tool `get-page`.

| Engine | Recorded name | Canonical name |
|---|---|---|
| Codex | `mcp.docs-api.get-page` | `mcp.docs-api.get-page` |
| Claude | `mcp.docs-api.get-page` | `mcp.docs-api.*` (exact rules match the raw name) |
| Pi, with its report | `mcp__docs_api__get_page` | `mcp.docs-api.get-page` (inferred, from Pi's report) |
| Pi, no report, with the probe catalog | `mcp__docs_api__get_page` | `mcp.docs-api.get-page` (inferred) |
| Pi, no report, no catalog | `mcp__docs_api__get_page` | `mcp.docs-api.*`, because `get_page` can come from `get-page` or from `get_page` |

### Matching rules

- A rule matches a call when it matches the raw `name` or the `canonical_name`. Reason: raw rules keep working, and canonical rules work on all engines.
- Exact matching stays case-sensitive. Reason: canonical names are lowercase, so a cross-engine rule does not need case folding. Case-insensitive raw matching would change the result of old rules, for example `Write` would start to match Pi `write`.
- A trailing `*` stays a prefix match, on both names. Examples: `tool.*`, `tool.file_*`, `mcp.*`, `mcp.docs-api.*`, `mcp.docs-api.get*`.
- `forbid` holds when no call matches. `require` holds when at least one call matches. The score is the fraction of rules that hold. These do not change.
- A name with no canonical name matches by raw name only. Reason: `unknown` and `claude_tool` mean that Airedale lost the name. If they matched each `forbid` rule, runs would fail for no clear reason. The details show these names so that a user can see them.

### Evaluator details

The details get one more key, `canonical_names`: the sorted distinct canonical names of the run, at most 50, the same limit as `tool_names`. `failed_forbid`, `failed_require`, `tool_names` and the reasoning text do not change. Reason: a user can see at once why `require = ["tool.file_read"]` failed on Codex, or that a Pi MCP call got only `mcp.docs-api.*`.

### Config validation

- Rules that do not start with `tool.` stay free strings with an optional trailing `*`. Reason: raw names are open: Pi repo extension tools, MCP tools that are known only at run time, and new engine tools. A closed list would refuse valid rules.
- A rule that starts with `tool.` must be able to match a canonical name. `tool.file_write` and `tool.x*` fail config load with a `ConfigError`. Reason: Airedale owns the `tool.` names, so such a rule can never match and is a typo. A typo fails the run before it starts. Reason for an error and not a warning: config has no warning channel today (no warning call in `src/airedale/config/`), and a warning in a CI log is easy to miss.

### Contracts of new code

In these contracts, `N` is the number of `tool_calls` records of the run, `L` is the length of the longest tool name, `M` is the length of the longest rule, `R` is the number of rules of one evaluator, `S` is the number of known MCP servers, and `P` is the number of known server and tool pairs in the Pi catalog.

**`airedale.tool_names.CANONICAL_TOOL_NAMES`** (add, new module `src/airedale/tool_names.py`)

1. Signature or shape: `frozenset[str]` with `tool.shell`, `tool.file_read`, `tool.file_change`, `tool.file_search`, `tool.web`, `tool.subagent`.
2. Limits: none.
3. Errors: none.
4. Memory and size: 6 short strings for the life of the process.
5. Concurrency: not mutable; safe from each thread.

**`airedale.tool_names.is_valid_tool_rule(rule: str) -> bool`** (add)

1. Signature or shape: the input is one `forbid` or `require` entry that passed the existing checks. The result is `False` only when the rule starts with `tool.` and can match no canonical name: an exact rule not in `CANONICAL_TOOL_NAMES`, or a prefix rule whose text before `*` starts no canonical name. Otherwise the result is `True`.
2. Limits: any `str`. An empty string gives `True`, because the existing check refuses it first. No length limit; the time is linear in the rule length.
3. Errors: it does not raise. The caller in `_parse_evaluators` raises `ConfigError("<prefix>: <key> entry '<rule>' is not a canonical tool name (canonical names: tool.file_change, tool.file_read, tool.file_search, tool.shell, tool.subagent, tool.web)")`. `<prefix>` and `<key>` are the existing text of the message at `experiment.py:979`. Config load stops, and no state is kept.
4. Memory and size: working memory is at most one copy of the rule (the text before `*`), so it is at most `M` characters. Python frees it when the function returns. Nothing is kept.
5. Concurrency: a pure function.

**`airedale.harness.base.AgentToolCall.mcp_identity`** (add; a field of the existing dataclass at `base.py:98-116`)

1. Signature or shape: `mcp_identity: tuple[str, str] | None = None`, the server and the tool that the engine reports for an MCP call. `to_record()` does not write it.
2. Limits: set only when both strings are non-empty. Pi: from `result.details` of the `tool_execution_end` record, when `result` and `details` are objects and `details.server` and `details.tool` are strings. Any other shape leaves `None`. Codex: from the `server` and `tool` fields of the item.
3. Errors: none. A malformed `details` leaves `None`, and the run goes on as today.
4. Memory and size: 2 references to strings that the harness already holds, for each call.
5. Concurrency: set one time when the harness builds the call, in the task of the run; read only after that.

**`airedale.tool_names.ToolNameResolver`** (add)

```python
class ToolNameResolver:
    def __init__(
        self,
        engine: Literal["claude", "codex", "pi"],
        mcp_tools: Mapping[str, Sequence[str] | None] | None = None,
    ) -> None: ...

    def canonical(self, name: str, mcp_identity: tuple[str, str] | None = None) -> str | None: ...
```

1. Signature or shape: `engine` selects the built-in table and the MCP rule. `mcp_tools` maps each MCP server name that the run knows to its complete tool list, or to `None` when the run does not know the complete list. An empty sequence counts as `None`. The order of servers does not change the result. `canonical(name, mcp_identity)` returns a name from `CANONICAL_TOOL_NAMES`, a name in one of the three MCP forms, or `None`. `mcp_identity` is the field of the call.
2. Limits: `name` can be any `str`; `""` gives `None`. Server and tool names can have any characters. Duplicate tools are ignored. The time of one `canonical` call is linear in `S × L`, plus the number of owners found.
3. Errors: `__init__` raises `ValueError` for an engine outside the three values. This is a programming error, and no runner passes such a value. `canonical` does not raise.
4. Memory and size:
   - The index that `__init__` builds is the peak. For Pi, it has 2 names and 2 index entries for each known pair (`2 × P`), and one prefix for each server (`S`). A hash name has at most 64 characters, and a plain name has the length of `mcp__<server>__<tool>`. For Claude, it has 2 prefixes for each server (`2 × S`). For Codex, it is empty. The Pi runner builds `mcp_tools` from the keys of the probe catalog: one list entry for each pair (`P`), which refers to the strings of the catalog and does not copy them. The resolver reads these lists and does not copy them.
   - One `canonical` call uses temporary strings of length `O(L)` and the result string. Python frees the temporary strings when the call returns.
   - The runner keeps the resolver and `mcp_tools` only while `tool_call_records` runs. Python frees both when the record builder returns. The probe catalog itself lives as long as today (`base.py:153`). Building the Pi index costs one `sha256` for each known pair, the same work that the existing collision check already does on each Pi run with LLMObs (`base.py:311`, `mcp.py:497-550`).
5. Concurrency: the state does not change after `__init__`. Calls from many threads or tasks are safe. Each run builds its own resolver.

**`airedale.harness.base.tool_call_records(calls: Sequence[AgentToolCall], resolver: ToolNameResolver) -> list[dict[str, Any]]`** (add)

1. Signature or shape: one dict for each call, in the same order. Each dict is `call.to_record()` plus `"canonical_name": resolver.canonical(call.name, call.mcp_identity)`.
2. Limits: an empty list gives an empty list. There is no cap, as today.
3. Errors: the same as `AgentToolCall.to_record()` today (`base.py:108-116`). No new error.
4. Memory and size: the result is the `tool_calls` list of the run output, as today, with one more string for each record (`N` strings). It lives as long as the output, as today. No other memory stays after the call.
5. Concurrency: each run calls it one time, in the task of the run.

**Record format `output.tool_calls[]`** (change)

1. Signature or shape: `{"name": str, "canonical_name": str | null, "arguments": any, "result": any, "error": str | null, "metadata": object}`. `name` and `metadata` have the same values as today.
2. Limits: `canonical_name` is `null` for a name with no mapping. Harness output always has the key.
3. Errors: none. A reader that finds no key, or a value that is not a string, uses `name` only.
4. Memory and size: one string for each call. An MCP canonical name is at most the server length plus the tool length plus 5 characters.
5. Concurrency: none (data).

**Evaluator details of `tool_calls`** (change)

1. Signature or shape: `{"failed_forbid": list[str], "failed_require": list[str], "tool_names": list[str], "canonical_names": list[str]}`.
2. Limits: `canonical_names` is sorted, distinct, and has at most 50 entries. The time of `_score` is linear in `R × N × (L + M)`.
3. Errors: no change. A missing `tool_calls`, or one that is not a list, still raises `DeterministicEvaluatorError` (`deterministic.py:180-181`).
4. Memory and size:
   - Working memory while `_score` matches and sorts: one set of distinct raw names and one set of distinct canonical names, each with at most `N` entries. The sets refer to the strings of the output; they do not copy them. Each sort for the details makes one list of at most `N` entries at a time, and only the first 50 entries stay.
   - A prefix rule needs its text before `*`. Today the code makes this copy (`rule[:-1]`, `deterministic.py:185`) one time for each name. The new code makes it one time for each rule, before it compares the names. Only one such copy exists at a time, of at most `M` characters, and Python frees it before the next rule.
   - Python frees the sets, the sort lists and the prefix copy when `_score` returns. The result keeps at most 50 + 50 names, plus the failed rules (at most `R`).
5. Concurrency: `_score` uses only local state, so one evaluator can serve many cells.

### Engine limits

The README must state these limits next to the vocabulary:

1. The check runs after the run, on the calls that the harness recorded. It does not stop a call. Guards are [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).
2. A name match tells which tool the agent called. It does not tell what the call did. A `tool.shell` call can read, change or delete files, or use the network. So `forbid = ["tool.file_change"]` does not prove that no file changed. Use the workspace capture and a `command` check for that.
3. Codex has no read tool and no search tool; it uses `shell` (`codex.py:126-133`, and `codex.py:138` maps `Read` and `Grep` to `shell`). `require = ["tool.file_read"]` never holds on Codex.
4. Pi has no built-in web tool and no built-in sub-agent tool (`pi.py:164-166`). `require = ["tool.web"]` never holds on Pi.
5. Failed, declined and nested calls count, as today (`README.md:516-517`).
6. A call that the engine does not report to the harness is not in `tool_calls`.
7. On Pi, an exact MCP name comes from Pi's own report on the call result, or else from the probe catalog. Both are inferred. The name from the report can be wrong when an extension `tool_result` hook replaces the report. The name from the catalog can be wrong when the server lists other tools in Pi's session than in the probe session. In both cases, a wrong name can change a `require` or `forbid` result. Without both, the call gets at most `mcp.<server>.*`. Repo `.pi/mcp.json` servers are never probed and carry no `tool_names`, so their calls without a report get at most `mcp.<server>.*`. A failed probe has the same effect. `tool_names` alone is not enough.
8. On Claude, the canonical MCP name has at most the server. An exact MCP rule matches a Claude call only through the raw name. For a server name with `__`, or with characters outside letters, digits, `_` and `-`, use `mcp.<server>.*`. For the second kind, the server is inferred and can be wrong (see the Claude limit in `MCP names`).

### Documentation changes

- `README.md:488` and `examples/experiment.toml:157`: replace `forbid = ["Write", "write", "apply_patch"]` with `forbid = ["tool.file_change"]`. Reason: the old list misses the edit tools.
- `README.md:503`: the `tool_calls` row says that rules take raw or canonical names.
- `README.md:516-524`: replace the engine example table with the vocabulary table, the matching rules, the three MCP forms, the engine limits, and the result changes listed in invariant 3.
- `AGENTS.md:223`: the evaluator bullet says that `tool_calls` rules match the raw name or the canonical name. `AGENTS.md:557-610`: add `tool_names.py` to the module layout. `AGENTS.md:676-684`: name the `tool_calls` record keys.

### Components

- Reuse: `pi_mcp_tool_name`, `_pi_plain_tool_name`, `_pi_hashed_tool_name` (`mcp.py:318-377`); `run_result.mcp_tool_metadata` (`base.py:153`); `PiRunner._reported_mcp_servers` (`pi.py:528-545`); Claude `_normalize_tool_name` (`claude.py:1091-1096`); the trailing-`*` match (`deterministic.py:184-185`). The import path `config.experiment` → `tool_names` → `mcp` has no cycle, because `mcp.py` imports config only for type checks (`mcp.py:31, 38`).
- Change: `AgentToolCall` (`base.py:98-116`); `ToolCallsEvaluator._score` (`deterministic.py:178-199`); the `tool_calls` branch of `_parse_evaluators` (`experiment.py:974-983`); the record builders (`base.py:715-720`, `claude.py:194-199`); the Pi call builders (`pi.py:1948-1986`); the Codex MCP call builder (`codex.py:845-862`); the docs above; the exact details check in `tests/test_deterministic.py:96`.
- Add: `src/airedale/tool_names.py`, `tool_call_records`, `tests/test_tool_names.py`, and the harness-to-evaluator tests.

## Edge cases and invariants

### Invariants

1. The raw `name` and the `metadata` of each record are the same as before this change.
2. If a rule matches a call today, it still matches that call. The set of calls that a rule matches can only grow. So a `require` rule can only go from fail to pass, and a `forbid` rule can only go from pass to fail.
3. The result of an existing rule changes only in these cases. The README lists them:
   - On Pi, each rule that starts with `mcp.` can now match MCP calls through their canonical names: `mcp.*` matches each MCP call; a rule that names a server, such as `mcp.docs-api.*`, matches when the canonical name has that server; a rule that names a tool or the start of a tool, such as `mcp.docs-api.get-page` or `mcp.docs-api.get*`, matches when the canonical name has that tool (from Pi's report or from the catalog).
   - On Claude, a prefix rule whose text before `*` is a start of `mcp.<server>.`, such as `mcp.a__b.*`, now also matches the calls of a server whose name has `__` or characters outside letters, digits, `_` and `-`, when the server is found.
   - The prefix rules `t*`, `to*`, `too*` and `tool*`, and each rule that starts with `tool.`, now also match the built-in canonical names.
4. A canonical name that starts with `tool.` comes only from the fixed table.
5. Each MCP call has a canonical name that starts with `mcp.`.
6. A canonical name has a server only from the engine's report (Codex: proven; Pi: inferred), or when exactly one known server can own the recorded name. It has a tool only from the engine's report, or, on Pi, when exactly one pair can own the name and each candidate server has a complete tool list in the catalog. The resolver never picks the longest, the first or the most likely match.
7. An exact rule never matches the forms `mcp.<server>.*` and `mcp.*`.
8. The evaluator does not read `arguments`, `result` or `metadata` of a record.
9. A config loads as today, unless a `forbid` or `require` rule starts with `tool.` and can match no canonical name. No engine records a built-in name that starts with `tool.` (observed in the name lists of the problem statement).

### Edge cases

- Empty `tool_calls`: each `forbid` rule holds and each `require` rule fails, as today.
- A record with a `name` that is not a string is skipped, as today. A `canonical_name` that is not a string is ignored.
- A Codex `apply_patch` call that only deletes files is `tool.file_change`. Reason: a delete is a change.
- A Pi nested `codemode` call gets the same mapping as a model call. `codemode` itself gets no canonical name. Whether pi writes its report for an MCP call made through `codemode` is not known; without it, the catalog step applies.
- A Pi MCP call whose report names a pair that does not give the recorded name: the report is ignored, and the catalog step applies.
- Pi, no report and no catalog for `docs-api` (failed probe or repo server), recorded `mcp__docs_api__get_page`: the canonical name is `mcp.docs-api.*`. Neither `mcp.docs-api.get-page` nor `mcp.docs-api.get_page` matches it.
- Pi, a catalog where 2 tools of one server have the same plain name (for example `get-page` and `get_page`): Pi gives both a hash name (`mcp.py:334-355`), and each hash name has one owner. If the plain name is recorded without a report, it has 2 owners and gets `mcp.<server>.*` (or `mcp.*` when there are 2 or more candidate servers).
- Pi, the plain name of one tool is the hash name of another tool (`tests/test_pi_tool_names.py:90-98`): without a report, 2 owners, so the name gets `mcp.<server>.*` or `mcp.*`, never one of the two tools.
- Pi, a server with a sanitized prefix longer than 55 characters: its hash names cut the prefix. The server is still a candidate through the hash-name test of step 2.
- Pi, a plain tool name that ends with `_` and 8 hex digits also passes the hash-name test of step 2. This can add candidate servers. More candidates can only make the result less exact, never wrong.
- A Pi repo extension that registers a tool called `mcp__<server>__x` is a candidate for that server. Reason: Pi itself treats it as an MCP tool, and repo configuration is part of the experiment (`AGENTS.md:860`). It is not in the probe catalog, so it gets at most `mcp.<server>.*`, unless its result has a report that names a pair with that name, or its name is the name of a catalog tool.
- A Pi repo extension tool called `mcp__docs.x` has no candidate server, so it gets `mcp.*`.
- The `tool.` names belong to Airedale. A Pi repo extension tool called `tool.shell` matches the rule `tool.shell` by raw name. A Pi repo extension tool called `tool.foo` can be matched only by a prefix rule such as `tool*`, because config refuses `tool.foo`.
- A Codex MCP tool that is literally called `*` gives the canonical name `mcp.<server>.*`, which looks like the server-level form. The matching result is the same for each rule.
- Rule `*` matches each call, as today.

## Alternatives considered

- **Replace `name` with the canonical name.** Rejected: old raw rules would stop matching, reports would lose the engine name, and engine-only rules (for example "forbid Codex `apply_patch` only") would be impossible.
- **Map only at evaluation time.** Rejected: the evaluator cannot undo the sanitized and hashed Pi MCP names without Pi's report or the run's server and tool list. It would also need to guess the engine from `metadata.source`.
- **Use one engine's names as the canonical names** (Claude `Bash`, Pi `bash` or Codex `shell`). Rejected: these strings already are raw names, so old rules such as `forbid = ["bash"]` would start to match other engines without a sign.
- **Split `apply_patch` by `arguments.changes` into create, edit and delete.** Rejected: Claude and Pi `write` cannot be split by name, so these names would exist on some engines only, and the evaluator would depend on engine argument shapes.
- **A list of canonical names for each call.** Rejected: with groups only, each raw name has at most one canonical name. A list adds a shape that no rule needs.
- **Put the canonical name in `metadata`.** Rejected: `metadata` is engine-specific free data, and `name` is top-level.
- **Write Pi's reported server and tool into the record `metadata`.** Rejected: the resolver needs them, but a user does not need a second copy next to `canonical_name`, and the Pi `metadata` stays as today.
- **Use only the probe catalog for Pi.** Rejected: the probe is another MCP session, so its tool list is not a proof. Pi's own report comes from the session that ran the call. It is also inferred, because an extension hook can replace it, but it is wrong in fewer cases.
- **Use only Pi's report, and no catalog step.** Rejected: a call that threw an error, and a pi version without the report, would then never get an exact name. A `forbid` rule on an exact tool would then pass for an attempted call of that tool. The catalog step is kept, marked as inferred, with its limit in the README.
- **Case-insensitive matching.** Rejected: it changes old results (`Write` would match Pi `write`) and it does not fix `apply_patch`, `shell` or MCP names.
- **Unmapped names (`unknown`, `claude_tool`) match each `forbid` rule.** Rejected: runs would fail for a lost name with no clear reason. The details show these names.
- **Check all rules against a closed list, or warn on unknown names.** Rejected: raw names are open, and config has no warning channel. Only the `tool.` names, which Airedale owns, are checked.
- **Use `tool_names` as the tool list of a Pi server.** Rejected: hidden tools are not in it, and a hidden tool can have the same sanitized name as a listed tool. An exact name would then be a guess.
- **Give the sanitized rest of the name as the tool when only the server is known** (for example `mcp.docs-api.get_page`). Rejected: it is the exact canonical name of a real tool `get_page`, so an exact rule for that tool would match a call of `get-page`.
- **Check only hash names, or only plain names, when looking for an owner.** Rejected: one recorded name can be the plain name of one tool and the hash name of another (`tests/test_pi_tool_names.py:90-98`).
- **Pick the longest matching server prefix for nested names such as `a` and `a__b`.** Rejected: Pi can give such a name to either server. A guess can name the wrong server.
- **Give Claude an exact tool from the recorded name.** Rejected: Airedale has no proven Claude tool list, and the Claude character rule for tool names is not known. The raw name already gives the exact match of today.
- **Drop the inferred second form of Claude server names.** Rejected: Claude and Codex scenarios can use server names with dots or spaces, and `mcp.<server>.*` would then never match them on Claude. The form is kept, marked as inferred, with its limit.

## Assumptions and risks

- **Assumption, verified:** experiments always turn LLMObs on, so the Pi probe runs (`experiment.py:303`, `base.py:774-778`). If the probe fails for a server, that server has "tools not known", and its calls without a report get at most `mcp.<server>.*`.
- **Assumption, verified for pi 1.10.0 and 1.11.0 (installed packages, 2026-12-22):** pi writes `details: {server, tool}` in the result of a successful MCP call, and `tool_execution_end` carries that result. **Not known for pi 1.4.0, 1.5.0 and 1.5.1**, the versions of the Airedale reference tests (`tests/conftest.py:222`). Check: read the MCP tool result code of these releases (`earendil-works/pi` tags), or record a reference answer with `tests/support/pi_reference.mjs`. If they do not write the report, their MCP calls use only the catalog step (inferred), and the design does not change. This cannot reverse the design.
- **Assumption, verified for pi 1.4.0, 1.5.0 and 1.5.1:** Pi names MCP tools as `pi_mcp_tool_name` and `pi_registered_tool_names` do (`tests/fixtures/pi_reference/names.json`, `tests/test_pi_tool_names.py:81-87`). Pi is not pinned (`README.md:941`). If a later Pi changes the rule, the name check of step 1 fails and a recorded name can have no owner. Then it falls back to `mcp.<server>.*` or `mcp.*`, and `mcp.*` still holds. A new recording of the reference fixture shows the change.
- **Assumption, verified:** Claude runs only the servers that the harness gives it (`strict_mcp_config=True`, `claude.py:324-325`).
- **Assumption, verified:** Pi loads MCP servers only from the scenario and the repo, because user configuration is isolated (`AGENTS.md:860`). If a later Pi loads user servers, their calls without a report fall back to `mcp.*`; the isolation test must fail first.
- **Inferred, not verified: Pi's report.** A `tool_result` extension hook can replace `details` before pi writes the record (`pi-coding-agent/dist/core/agent-session.js:451-483`, `pi-agent-core/dist/agent-loop.js:601-651`, pi 1.11.0). Then the report can name another server or tool, and a `require` or `forbid` result can be wrong. The name check of step 1 catches a report that does not agree with the recorded name, but not a report that names another pair with the same name. The README states the limit.
- **Inferred, not verified: the catalog step.** The probe opens its own MCP session before Pi starts (`mcp.py:804-828`, `pi.py:275-292`). A server can list other tools in Pi's session. Then a catalog match can name the wrong tool, and a `require` or `forbid` result can be wrong. Mitigation: Pi's report has priority, so the catalog step applies only to calls without a report. The README states the limit.
- **Inferred, not verified: the Claude second form of server names.** The Claude permissions documentation shows examples for dots and spaces only. If Claude's real rule is different, a call can get `mcp.*` instead of its server, or, with 2 configured servers whose names differ only in characters outside letters, digits, `_` and `-`, the `mcp.<server>.*` of the other server. The README states the limit. The live check of recorded names, a separate follow-up issue, can verify the rule.
- **Not known, and it cannot reverse the design:** whether Claude changes characters in MCP tool names. The design gives no exact tool on Claude, so this does not change a canonical name.
- **Risk: the table gets out of date.** An engine adds or renames a tool. That tool gets no canonical name, so a `forbid` rule on a canonical name can pass when it should fail. Mitigation: `tool_names` and `canonical_names` in the details show the gap. The table test lists each name, so a change to the table is a reviewed code change.
- **Risk: some old rules change result** (invariant 3). Mitigation: the change can only make more calls match. The README and the pull request description list each case.
- **Risk: users read a pass as proof.** Mitigation: the engine limits section in the README.
- **Escalation:** none. The change needs no authority that the squad does not have.

## Success criteria

Tags: `[unit]` means a unit test in `tests/test_tool_names.py` or `tests/test_deterministic.py`. `[config]` means a config-load test in `tests/test_config_experiment.py`. `[harness]` means a harness-to-evaluator test: a full runner run on a fake engine stream (the fake Claude transport in `tests/test_harness_claude.py:287-302`, `fake_codex` in `tests/test_harness_codex.py`, `fake_pi` in `tests/test_harness_pi.py:2254`), then the `tool_calls` evaluator on `HarnessResult.to_output_data()`. `[docs]` means a reader check of the docs. `[suite]` means the full offline checks. `[review]` means a check by a reviewer.

Verified feasibility of the `[harness]` tests: the Claude `claude_query_func` path does not wait for MCP server status (`claude.py:226-239`); only the client path waits (`claude.py:249`). An existing Pi test runs `fake_pi` with an MCP server spec and a fake probe catalog (`tests/test_harness_pi.py:580-594`). The fake pi events can carry any `result`, also one with `details` (`tests/test_harness_pi.py:89`).

1. `[unit]` For each engine, each raw name in the vocabulary table gives its canonical name. A name from another engine's table gives `None` (for example Pi `Write`, Codex `bash`, Claude `shell`).
2. `[unit]` `codex.collab_agent.spawn_agent` gives `tool.subagent`. `codex.dynamic_tool.x`, `claude_tool`, `unknown`, `codemode` and `list_mcp_resources` give `None`.
3. `[unit]` Pi report: the identity (`docs-api`, `get-page`) with the name `mcp__docs_api__get_page` gives `mcp.docs-api.get-page` with no catalog. The identity (`docs-api`, `other`) with the same name is ignored, and the result is `mcp.docs-api.*`. The identity of a hash name gives its pair.
4. `[unit]` For each case of `tests/fixtures/pi_reference/names.json`, with the case's tool lists as complete lists and no report, each recorded name gives `mcp.<its server>.<its tool>`, `mcp.<its server>.*` or `mcp.*`. No name gives another server or another tool.
5. `[unit]` Owners on 2 servers, no report: with the complete lists `{"a": ["b__c", "b--c"], "a__b": ["c_01b8a75b"]}`, the name `mcp__a__b__c_01b8a75b` gives `mcp.*`. The hash name of `b--c` gives `mcp.a.b--c`. With `a__b` as "tools not known", the name `mcp__a__b__c_01b8a75b` still gives `mcp.*`.
6. `[unit]` Server known, tool not known, no report: server `docs-api` as "tools not known" and name `mcp__docs_api__get_page` give `mcp.docs-api.*`. The rules `mcp.docs-api.get-page`, `mcp.docs-api.get_page` and `mcp.docs-api.get*` do not match the record, and `mcp.docs-api.*` does. The same result for a server that has `tool_names = ["get-page"]` and no catalog, and for a repo server.
7. `[unit]` Catalog match, no report: the complete list `{"docs-api": ["get-page"]}` and name `mcp__docs_api__get_page` give `mcp.docs-api.get-page`. The complete list `{"docs-api": ["get-page", "get_page"]}` and the same name give `mcp.docs-api.*`.
8. `[unit]` Pi fallbacks: a name with no candidate server gives `mcp.*`. Servers `a` and `a__b` as "tools not known" and name `mcp__a__b__c` give `mcp.*`. A server name of 70 characters with a complete list resolves the hash name of its tool.
9. `[unit]` Claude MCP: server `a__b` and name `mcp.a.b__c` give `mcp.a__b.*`. Server `my.srv` and name `mcp.my_srv.t` give `mcp.my.srv.*`. Servers `a` and `a__b` with `mcp.a.b__c` give `mcp.*`. No matching server gives `mcp.*`. In each case, the raw name still matches the rules that match it today.
10. `[unit]` Codex MCP: the identity (`docs-api`, `get-page`) gives `mcp.docs-api.get-page`, which is the recorded name.
11. `[unit]` Old rules: the records and rules of `tests/test_deterministic.py:88-150`, which have no `canonical_name`, give the same value, `failed_forbid` and `failed_require` as before. `canonical_names` is `[]`.
12. `[unit]` Canonical rules: a rule matches on the raw name or on the canonical name. `tool.*`, `tool.file_*`, `mcp.*` and `mcp.docs-api.get*` match as prefixes (the last one matches `mcp.docs-api.get-page`). Matching is case-sensitive. An exact rule does not match `mcp.docs-api.*`, and `mcp.docs-api.get*` does not match it. A `canonical_name` that is not a string is ignored. 60 distinct canonical names give 50 entries in `canonical_names`.
13. `[config]` `tool.file_write` and `tool.x*` fail config load with the `ConfigError` text of the contract. `tool.shell`, `tool.*`, `tool.file_*`, `Write`, `mcp__*`, `t*` and `*` load.
14. `[harness]` The same task on Claude, Codex and Pi: a shell call, a file change, and an MCP call to server `docs-api`, tool `get-page`. The Pi `tool_execution_end` result has `details: {"server": "docs-api", "tool": "get-page"}`, and Pi has no probe catalog. Rules `forbid = ["tool.file_change"]` and `require = ["tool.shell", "mcp.*", "mcp.docs-api.*", "mcp.docs-api.get-page"]` give, on each engine, value `0.8`, `failed_forbid == ["tool.file_change"]` and `failed_require == []`.
15. `[harness]` In each output of criterion 14, each record has the `canonical_name` key, and `name` and `metadata` are as today (`Bash`, `shell`, `bash`, and so on). The Claude MCP record has `mcp.docs-api.*`, and the Codex and Pi MCP records have `mcp.docs-api.get-page`.
16. `[harness]` Pi without `details` and with a fake probe catalog that lists `get-page`: the MCP record has `mcp.docs-api.get-page`, and the rules of criterion 14 give the same result.
17. `[harness]` Pi with a nested `codemode` call of `mcp__docs_api__get_page` (the event pattern at `tests/test_harness_pi.py:636-675`), once with `details` and once with only the fake catalog: the nested record has `mcp.docs-api.get-page`, and the `codemode` record has `null`.
18. `[harness]` Pi with `tool_names = ["get-page"]`, no `details` and no probe catalog: `mcp.docs-api.*` holds, and `mcp.docs-api.get-page` fails. This shows engine limit 7.
19. `[docs]` The README has the vocabulary table, the matching rules, the three MCP forms, the engine limits (with the 3 inferred cases) and the result changes of invariant 3. The README example and `examples/experiment.toml:157` use `tool.file_change`. `AGENTS.md` lists `tool_names.py` and the record keys.
20. `[suite]` `uv run pytest` and `uv run ruff check .` pass offline.
21. `[review]` The Reviewer checks that each `[unit]`, `[config]` and `[harness]` criterion has a test that fails without the change. The Reviewer also checks that `name` and `metadata` do not change, and that no new log line or error text contains an MCP tool name (the new `ConfigError` contains only the configured rule).
22. `[review]` If the issue is classified as risky, the Adversarial Reviewer attacks two points: a resolver input that gives a wrong server or tool outside the 3 inferred cases, and an old rule whose result changes outside invariant 3.
23. `[review]` Romain approves this design before the plan starts, because the change modifies scores of some existing rules (invariant 3).
