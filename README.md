# airedale

> Config-driven evaluation harness for agentic LLM runs, reporting to Datadog
> LLM Observability Experiments.

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)

`airedale` runs an evaluation matrix of **model × scenario × task**
through provider-native agentic SDKs, exposes MCP servers and Agent Skills to
the model, and reports every run to
[Datadog LLM Observability Experiments](https://docs.datadoghq.com/llm_observability/).

---

## What it does

Given two TOML files the harness:

1. **Builds the matrix** — every combination of `model × scenario × task`,
   optionally filtered by `--model`, `--scenario`, and `--task` flags.
2. **Runs each cell** with a provider-native agentic SDK: Anthropic models use
   [`claude-agent-sdk`](https://pypi.org/project/claude-agent-sdk/) (Claude Code);
   OpenAI models use [`openai-codex`](https://pypi.org/project/openai-codex/).
   A scenario with `harness = "pi"` runs its models through the
   [pi](https://pi.dev) coding agent instead.
   MCP servers and skills are passed natively — no custom tool-calling loop.
3. **Scores each run** with a per-criterion LLM-as-judge
   (`RubricEvaluator`). Each criterion is an independent judge call; the final
   score is the mean across criteria.
4. **Reports to LLMObs** — one `async_experiment` per cell, with the run's
   token usage, tool calls, judge scores, and gateway metadata.

### Provider-native execution

| Provider    | Engine                      | LLMObs spans                        |
|-------------|-----------------------------|-------------------------------------|
| `anthropic` | `claude-agent-sdk`          | Native integration (ddtrace owns spans) |
| `openai`    | `openai-codex`              | Decorator spans (`@agent` / `@llm`) |

### Pi harness

Set `harness = "pi"` on a scenario (or in `[defaults]`) to run every model of
that scenario through the `pi` coding agent (`anthropic` and `openai` models).
To compare Claude Code with pi for the same model, define two scenarios that
are the same except for `harness`.

| Scenario `harness` | Engine | LLMObs spans |
|--------------------|--------|--------------|
| `native` (default) | Selected from the model provider (table above) | See above |
| `pi` | `pi --mode json` subprocess | `@agent` span, then one `llm` span per model call, one `tool` span per tool execution and one `task` span per compaction, with real times |

Pi is not a Python package. Install it separately so that `pi` is on `PATH`, or
set `AIREDALE_PI_COMMAND` (for example `AIREDALE_PI_COMMAND="npx -y
@earendil-works/pi-coding-agent"`). See [Pi isolation](#pi-isolation) for how a
run is kept hermetic.

**MCP server URLs with the pi harness.** Before a run starts, Airedale checks the MCP servers
of the scenario the way pi will read them. A URL whose host it cannot check exactly is refused
with a clear message, before any server is contacted: a non-ASCII (IDNA) host name such as
`http://exämple.test/mcp`, or an IPv6 literal it cannot decide. Write the host in ASCII
(`http://xn--exmple-cua.test/mcp`). The same limit does not apply to the other harnesses.

When an MCP server is itself LLMObs-instrumented, its spans link back to the
experiment so the tokens it consumes are rolled into the experiment's total. See
[How distributed tracing works](#how-distributed-tracing-works) for details.

### Private report of a failed run

The raw text that pi, the Claude CLI, Codex, a provider or a gateway writes about a
failed run (stderr, error messages, request IDs) can hold credentials. A failed
run writes it to one private file, and the error (or the log line) gives the name
of that file.

- **Pi:** the raw text about a failed run never goes to an error message, a log line or a
  span. Tool output and tool errors follow [Tool output and tool errors](#tool-output-and-tool-errors).
- **Claude:** the Airedale log line of the failed run, the logs of the Claude
  Agent SDK, and the progress text of an error result and of an `api_retry`
  message are protected. The raw text of the other outputs stays: see
  "Claude runs" below.
- **Codex:** as for pi, raw run-failure diagnostics never go to an error message,
  a log line or a span. Tool output and tool errors follow
  [Tool output and tool errors](#tool-output-and-tool-errors).
  The error names the step that failed and the type and place of the
  Codex error, for example
  `codex could not create the thread (InternalRpcError at client.py:384)`. One
  log line, `Codex eval run failed: <error>`, gives the file name, because the
  experiment row and the `--fail-fast` error show only the type and the place of
  the error.

- **File name:** `pi-run-<time>-<id>.log` for a pi run, `claude-run-<time>-<id>.log`
  for a Claude run, and `codex-run-<time>-<id>.log` for a Codex run. When
  workspace capture is on, a failed run with captured entries also writes `workspace-run-<time>-<id>.json`. Each file has mode `0600`.
  A failed or timed-out command check with output writes `command-check-<time>-<id>.log`
  on POSIX. The workspace and command reports can contain source code, credentials,
  and other private data.
- **Directory:** `$AIREDALE_OUTPUT_DIR` if it is set, else `airedale-<uid>` in the
  temporary directory of the system. The directory must belong to you, and it must
  have mode `0700`. If it does not, no file is written, and Airedale logs a fixed
  warning.
- **When:** only for a failed run with raw text or captured workspace entries.
  A run timeout or a cancellation alone writes no raw-text report.
  Airedale does not delete the file. Remove it yourself when you no longer need it.
- **Windows:** raw-text and workspace reports are not written. Airedale logs a
  fixed warning. A Codex error then ends with `; no private file was written`.
  A failed run with captured entries and a failed command check with output report `not_written`.
- **Claude runs:** the error that the run raises in the process still has raw
  text, and so do the native `ddtrace` Claude spans (child spans). Romain
  accepted this. The native Claude spans can also show raw tool output and raw tool error text
  (see [Tool output and tool errors](#tool-output-and-tool-errors)). The `ddtrace` experiment records (the experiment span, the row,
  the status, the retry summary, and the `--fail-fast` error) get only the type
  and the place of the error, for example `ValueError at claude.py:512`. The one
  exception is the message text of a cancellation error (`CancelledError`,
  `KeyboardInterrupt`): only code writes it (anyio, asyncio, the Ctrl+C handler),
  never a runner, a provider or a model, so it is not changed. Other
  progress lines can also show raw text: the description and summary of a nested
  agent, and tool inputs. The progress text of an error result and of an
  `api_retry` message shows only fixed values, numbers and counts.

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

### Windows support

Windows is **not a supported platform yet**. Some code is written for it: the
lookup and start of pi, the Windows Job Object that stops a run's process tree,
workspace capture, and command checks. Workspace capture uses the real Windows API;
command checks use a Job Object to stop the process tree when available.

A separate CI job, `test-windows (py3.13)`, runs the test suite on
`windows-latest`. Like every CI job, it runs on pull requests, in the merge
queue and on pushes to `main`, and a failed run is a regression. The tests that
need POSIX (shell scripts, file modes, process groups) are skipped on
Windows, and so are the tests of the private report, which Windows does not
write. The stderr reader of the MCP probe (it stops when a child process keeps
stderr open, and leaves no thread or file descriptor behind) and workspace
capture are tested on Windows by this job.

---

## Installation

```bash
# From source (development)
uv pip install -e .

# From PyPI (once published)
# uv pip install airedale
```

The provider execution engines (`claude-agent-sdk`, `openai-codex`) are regular
dependencies and are installed automatically.

### Environment variables

| Variable        | Purpose                                        | Required when          |
|-----------------|------------------------------------------------|------------------------|
| `DD_API_KEY`    | Datadog API key for LLMObs                      | Always                 |
| `DD_APP_KEY`    | Datadog App key (datasets & experiments API)   | Always                 |
| `DD_SITE`       | Datadog site (default `datadoghq.com`)          | Only for a non-default site |
| `ANTHROPIC_API_KEY` | Anthropic API key                          | Anthropic models, without a gateway |
| `OPENAI_API_KEY`    | OpenAI API key                             | OpenAI models, without a gateway    |
| `AIREDALE_PI_COMMAND` | Command that starts pi: a command line (split with shell rules, or Windows rules on Windows) or a JSON array of arguments; default `pi` | Optional, `harness = "pi"` only |
| `AIREDALE_OUTPUT_DIR` | Directory of the [private reports](#private-report-of-a-failed-run) of failed runs (mode `0700`, yours); default `airedale-<uid>` in the system temporary directory | Optional |

---

## Quickstart

### 1. Write your experiment config

```toml
# experiment.toml
project = "my-evals"
models   = ["anthropic/claude-sonnet-4-6", "openai/gpt-4.1"]
judge_model = "anthropic/claude-sonnet-4-6"
runs = 1

[defaults]
max_turns = 64
effort    = "medium"

# Shared skills and MCP servers are defined once and referenced by name.
[skills]
apm = "./skills/apm"

[mcp_servers.apm]
url          = "http://localhost:8000/mcp"
headers      = { source = "evals" }
tool_names   = ["search_apm_libraries"]

[scenarios.fat-mcp]
description = "Full MCP orchestrator"
skills      = ["apm"]   # reference by name
mcp_servers = ["apm"]   # reference by name

[tasks.ssi_overview]
prompt   = "What is Single Step Instrumentation?"
criteria = [
  "Correctly defines SSI",
  "Mentions supported languages",
]
```

### 2. Optionally write a gateway config

```toml
# gateway.toml
[providers.anthropic]
base_url           = "https://ai-gateway.example.com"
credentials_helper = "mytool auth token --datacenter us1"
headers            = { source = "evals", provider = "anthropic", "x-target-account" = "eval" }

[providers.openai]
base_url           = "https://ai-gateway.example.com/v1"
credentials_helper = "mytool auth token --datacenter us1"
headers            = { source = "evals", provider = "openai", "x-target-account" = "eval" }
```

### 3. Run

```bash
airedale experiment.toml \
  --gateway-config gateway.toml
```

Preview the matrix without running:

```bash
airedale experiment.toml --dry-run
```

See `examples/` for fully-worked configs and a sample skill directory.

---

## Configuration reference

### `experiment.toml`

| Key | Type | Required | Description |
|-----|------|----------|-------------|
| `project` | string | yes | LLMObs `ml_app` / project name |
| `models` | list of strings | yes | Provider-qualified models (`"<provider>/<model>"`) |
| `scenarios` | table | yes | Named scenario blocks (see below) |
| `tasks` | table | yes | Prompt + criteria definitions, keyed by task id (see below) |
| `description` | string | no | Human description applied to the dataset |
| `judge_model` | string | no | Model for normal rubric scoring (default `anthropic/claude-sonnet-4-6`) |
| `judge_type` | string | no | `rubric` (default) or opt-in `decisions` |
| `decisions_threshold` | float | no | Predicate probability threshold for `judge_type = "decisions"` (default `0.5`) |
| `runs` | int | no | Runs per cell (default `1`) |
| `dataset_name` | string | no | Stable LLMObs dataset name (default: `project`) |
| `skills` | table | no | Skill registry: each `<name>` maps to an Agent Skill directory path (referenced by name from scenarios) |
| `mcp_servers` | table | no | MCP server registry: each `<name>` maps to a server block (referenced by name from scenarios; see below) |
| `defaults` | table | no | Defaults applied to every scenario (see below) |

When `judge_type = "decisions"`, each criterion is a predicate. A probability at or above `decisions_threshold` scores `1`; otherwise it scores `0`. The threshold must be a number in `[0, 1]`. The evaluator score is the mean of the binary scores and passes at `0.8`. The request supports at most 400 criteria. Refusals and invalid or missing answers fail the evaluation. Metadata records `refusal_count`, `invalid_answer_count`, criterion status, and valid probabilities. Provider request failures raise a safe evaluator error. Decisions does not provide per-criterion free-text explanations.

#### Shared registries (`skills` / `mcp_servers`)

Skills and MCP servers are defined **once** at the top level and referenced
**by name** from scenarios (and from `[defaults]`), so they can be reused across
scenarios without copy-paste. Scenarios reference registry entries by name only:
they cannot define an MCP server inline or give a raw skill path, and naming an
entry absent from the registry is a configuration error.

#### Defaults (`[defaults]`)

Defaults are applied to every scenario that does not set the same field. When a
scenario sets a field it overrides the default **entirely** — values are never
merged (e.g. a scenario `skills` list replaces, rather than extends, the default
list). The `env` table is an exception: each of its keys falls back separately.

| Key | Type | Description |
|-----|------|-------------|
| `harness` | string | Default engine: `"native"` (default) or `"pi"` |
| `max_turns` | int | Default outer agent loop cap (default `64`). Each engine counts it in its own way; see [Engine support for scenario limits](#engine-support-for-scenario-limits) |
| `timeout_seconds` | number | Wall-clock limit for each agent run, in seconds (> 0). Unset = no limit. |
| `effort` | string | Reasoning effort hint (default `"medium"`). The valid values depend on the engine; see [Engine support for scenario limits](#engine-support-for-scenario-limits) |
| `system_prompt` | string | Default appended system prompt |
| `skills` | list of strings | Default skill names (from the `skills` registry) |
| `allowed_builtin_tools` | list of strings | Default built-in tool allow-list; see [Engine support for scenario limits](#engine-support-for-scenario-limits) |
| `mcp_servers` | list of strings | Default MCP server names (from the `mcp_servers` registry) |
| `codex_sandbox` | string | Default Codex sandbox: `"read-only"` (default), `"workspace-write"` or `"danger-full-access"`. Codex only; see [Codex sandbox](#codex-sandbox) |
| `codex_network_access` | bool | Default network access of the `workspace-write` Codex sandbox (default `false`); see [Codex sandbox](#codex-sandbox) |
| `codex_keep_session` | bool | Keep the Codex session record during each run (default `false`). Codex only; see [Codex session record](#codex-session-record) |
| `env` | table | Default agent environment rules; see [Agent environment](#agent-environment) |
| `evaluators` | array of tables | Default checks for tasks that do not set `evaluators`; a task list replaces this list. |

#### Scenario fields (`[scenarios.<name>]`)

| Key | Type | Description |
|-----|------|-------------|
| `description` | string | Human description |
| `harness` | string | `"native"` (default: engine selected from the model provider) or `"pi"` (pi coding agent for every model) |
| `system_prompt` | string | Optional; appended to the base system prompt |
| `skills` | list of strings | Skill names referencing the `skills` registry |
| `allowed_builtin_tools` | list of strings | Built-in tool allow-list. **Omitted = all built-in tools allowed**; an explicit empty list `[]` = no built-in tools; a list = exactly those (e.g. `["Read", "Grep"]`), subject to [engine limits](#engine-support-for-scenario-limits). For pi, Claude names (`Read`, `Grep`, `Glob`, `Bash`, `Edit`, `Write`, `LS`) map to the pi tools (`read`, `grep`, `find`, ...); other names go to pi unchanged. For pi, this list is the complete set of tools declared to the model (plus the MCP tools): a tool of a repo `.pi/extensions` extension is declared only when the list names it |
| `max_turns` | int | Per-scenario override for `defaults.max_turns`; see [engine limits](#engine-support-for-scenario-limits) |
| `timeout_seconds` | number | Wall-clock limit for each agent run, in seconds (> 0). When unset, inherits `[defaults].timeout_seconds` if set; otherwise no limit. |
| `effort` | string | Per-scenario override for `defaults.effort`; see [engine limits](#engine-support-for-scenario-limits) |
| `mcp_servers` | list of strings | MCP server names referencing the `mcp_servers` registry |
| `workdir` | table | Optional working-directory config (see [Working directories](#working-directories)) |
| `codex_sandbox` | string | Per-scenario override for `defaults.codex_sandbox`; see [Codex sandbox](#codex-sandbox) |
| `codex_network_access` | bool | Per-scenario override for `defaults.codex_network_access`; `true` requires `codex_sandbox = "workspace-write"` |
| `codex_keep_session` | bool | Per-scenario override for `defaults.codex_keep_session`; see [Codex session record](#codex-session-record) |
| `env` | table | Agent environment rules; see [Agent environment](#agent-environment) |

#### Agent environment

`[defaults.env]` and `[scenarios.<name>.env]` control the environment of the agent CLI. Each key falls back separately: the scenario value wins, then the default value, then the built-in value. Lists and tables replace the matching key; they are not merged.

| Key | Default | Effect |
|---|---|---|
| `allow` | `["*"]` | Parent names to inherit. `[]` inherits none. |
| `deny` | `[]` | Parent names to remove. `deny` wins over `allow`; `["*"]` removes all ordinary names. |
| `set` | `{}` | Literal string values added after filtering. Values are not expanded. |

Entries in `allow` and `deny` are exact names or prefixes with one trailing `*`. Matching ignores case on all platforms. On POSIX, variable identity remains case-sensitive; on Windows it is case-insensitive. After filtering, `set` replaces inherited values, then runner values replace both.

```toml
[defaults.env]
deny = ["AWS_*"]

# A scenario that only sets TZ keeps the default allow and deny.
[scenarios.utc.env]
set = { TZ = "UTC" }

# Example for POSIX. Add names needed by your tools and gateway helper.
[scenarios.posix.env]
allow = ["PATH", "HOME", "USER", "LANG", "TMPDIR", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"]
set = { TZ = "UTC" }

# Example for Windows. Add names needed by your tools and gateway helper.
[scenarios.windows.env]
allow = ["PATH", "USERPROFILE", "TEMP", "TMP", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"]
set = { TZ = "UTC" }
```

The following fixed rules apply before `allow` and `deny`:

- Names beginning with `DD_`, `DATADOG_`, or `_DD_` pass only when `allow` names them exactly. Patterns, including `*`, do not pass them. Pi uses this prefix denylist with exact-name exceptions too.
- Unused provider credentials never pass, even when allowed. Anthropic names are `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_OAUTH_TOKEN`, and `CLAUDE_CODE_OAUTH_TOKEN`. OpenAI names are `OPENAI_API_KEY` and `CODEX_API_KEY`. The evaluated provider's names can pass under `allow` and `deny` only when no gateway credential is in use.
- Gateway `api_key_env` names are removed for all providers. The exception is an evaluated provider's credential name when there is no gateway credential. A runner can add a gateway credential under its own name after filtering.
- Pi removes parent session names: `PI_CODING_AGENT_DIR`, `PI_CODING_AGENT_SESSION_DIR`, `PI_SESSION_ID`, `PI_SESSION_FILE`, `PI_PROVIDER`, `PI_MODEL`, `PI_REASONING_LEVEL`, `PI_CODING_AGENT`, `PI_OFFLINE`, `PI_TELEMETRY`, and `PI_SKIP_VERSION_CHECK`. It then sets its own agent directory, offline, telemetry and version-check values.
- On Windows, `SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`, `COMSPEC`, and `PATHEXT` pass even when denied, unless a fixed credential or gateway rule removes the name.
- `SHLVL` and `PWD` pass only when the parent environment has them (in any case), or when `set` or the runner gives them. When the Python path of the install is long or has a space, the installer starts the launcher through `/bin/sh`, which adds these names.

Claude's SDK sets `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION`, and `PWD`; the runner sets `CLAUDE_CODE_SDK_READS_SESSION_STATE=1`. With a gateway, it also sets `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS`, and either `ANTHROPIC_API_KEY` or `CLAUDE_CODE_API_KEY_HELPER_TTL_MS`. Codex sets `CODEX_HOME` and prepends its bundled tools directory to the filtered `PATH`; with a gateway it also sets `OPENAI_BASE_URL` and `OPENAI_API_KEY`. Claude and Codex use an internal launcher to filter variables added by their SDKs. If it is not found, the run fails rather than starting without filtering.

Configuration validation rejects unknown keys, non-string values, empty names, `=` or NUL in names, and patterns with more than one `*` or `*` except at the end. `allow` cannot use a prefix starting with a Datadog prefix, because it can never match. `set` names cannot contain `*`, differ only in case, match a gateway `api_key_env` name, or match these reserved names: provider credentials and Pi session names above; `AIREDALE_ENV_LAUNCH`, `CODEX_HOME`, `PWD`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS`, `OPENAI_BASE_URL`, `CLAUDE_CODE_API_KEY_HELPER_TTL_MS`, `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION`, and `CLAUDE_CODE_SDK_READS_SESSION_STATE`. NUL is not allowed in a `set` value. The `inherit` key is not supported. Invalid configuration exits with code `2`, including on a dry run.

| Boundary | Environment |
|---|---|
| Pi, Claude and Codex CLI | Filtered by these rules. |
| Agent shell tools | Inherit the filtered CLI environment. |
| Workspace `command` checks | Use scenario environment rules, with all provider credentials, gateway key names, and pi session names removed. Inherited Datadog names require an exact `allow`. Explicit `env.set` values apply as for the agent CLI. |
| Stdio MCP servers started by an agent | Inherit the CLI environment or a subset, plus the server's `env`. |
| MCP tool-list probe | MCP SDK defaults plus the server's `env`; these rules do not apply. |
| Managed HTTP MCP server | Operator environment; shared across scenarios, not filtered. |
| Claude gateway `apiKeyHelper` | Runs inside Claude with the filtered environment. A narrow `allow` must include what the helper needs, such as `PATH` and `HOME`. |
| Pi and Codex gateway credential helpers | Run in Airedale with the operator environment; not filtered. |
| Airedale's git and other internal subprocesses | Operator environment; not filtered. |

Experiment config records the `allow` and `deny` entries and `set` names. Each resolved run records passed and removed names, including on an error or timeout. Values are not recorded. By default, Claude and Codex no longer pass Datadog names or unused credentials; code that needs a Datadog setting must allow its exact name. Pi now also removes lower-case credential and session names on POSIX and the additional credential names listed above. Other secrets can still pass under the default `allow = ["*"]`; use a narrow list or `deny`. This is not an OS sandbox: agent tools and trusted project code run as the same user and can access files available to that user.

#### Engine support for scenario limits

| Field | Claude (`anthropic/` models, native) | Codex (`openai/` models, native) | Pi (`harness = "pi"`) |
|---|---|---|---|
| `allowed_builtin_tools` | Tools are pre-approved under `dontAsk`; other built-in tools cannot run. Omitted means the full Claude built-in set. | Unlisted tool groups are turned off (see [Codex built-in tools](#codex-built-in-tools)). `apply_patch` cannot be removed; when file edits are not allowed, the read-only sandbox (the default `codex_sandbox`) and denied approvals prevent writes. `request_user_input` is always off. | The list becomes `--tools`; Claude names are mapped to pi names. |
| `codex_sandbox`, `codex_network_access` | Ignored. Airedale turns on no sandbox for Claude (see [Codex sandbox](#codex-sandbox)). | Sandbox of the Codex thread and turn; network access only with `workspace-write`. | Ignored. |
| `codex_keep_session` | Ignored. | Codex writes its session record in the workdir during the run (see [Codex session record](#codex-session-record)). | Ignored. |
| `max_turns` | Counts SDK turns (`max_turns`). | Counts model requests from usage updates and interrupts above the cap; the run fails. The count needs usage in each response, so it is not an exact request limit. | Counts `turn_start` events and stops pi above the cap. |
| `effort` | `low`, `medium`, `high`, `xhigh`, `max`. Other values fail the run. | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`. Other non-empty values stop the experiment before it starts, including with `--dry-run` (exit `2`). Codex can adjust a listed value the model does not support. | Sent as `--thinking`: `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`. Other values log a warning and pi uses its default. |

The same value does not mean the same thing on each engine. `max_turns` counts SDK turns, model requests, or pi turns, and each engine accepts its own effort values. Compare scores across engines with care.

#### Codex built-in tools

For an explicit `allowed_builtin_tools` list, Codex turns off each supported tool group that the list does not allow:

| Codex group | Names that allow it |
|---|---|
| `shell` | `shell`, `Bash`, `BashOutput`, `KillShell`, `Read`, `NotebookRead`, `Grep`, `Glob`, `LS` |
| `apply_patch` | `apply_patch`, `Edit`, `MultiEdit`, `Write`, `NotebookEdit` |
| `web_search` | `web_search`, `WebSearch`, `WebFetch` |
| `update_plan` | `update_plan`, `TodoWrite` |
| `view_image` | `view_image` |
| goal tools | `get_goal`, `create_goal`, `update_goal` (any one allows all three) |
| sub-agents | `multi_agent`, `Task` |

Codex uses controls for shell, web search, plan, image, goals, sub-agents, and user input. It always turns off `request_user_input`, including its deferred form `message_user.request_user_input`. It cannot remove `apply_patch`; when file edits are not allowed, the read-only sandbox (the default `codex_sandbox`) and denied approvals prevent writes. The reported inventory contains the direct tools of the first model request. For a catalog model with tool search, the goal and sub-agent tools are deferred: Codex declares `tool_search`, which the model uses to find them, and the report lists `tool_search` instead of those tools. The sub-agent group also declares `list_agent_models`, but that name does not allow the group. MCP servers add `tool_search` and three MCP resource tools. A model outside the Codex catalog can declare other tools, so the reported inventory can differ. Unknown names produce a warning and are recorded in span metadata.

#### Codex sandbox

Codex runs its shell commands and file patches in its own sandbox. `codex_sandbox` selects it, with the names of the Codex CLI `--sandbox` modes. The rules for the commands that stay in the sandbox:

| `codex_sandbox` | Files | Network |
|---|---|---|
| `"read-only"` (default) | Reads only. | Off. |
| `"workspace-write"` | Writes in the workdir and in the temporary directories (`/tmp`, `$TMPDIR`). | Off, unless `codex_network_access = true`. |
| `"danger-full-access"` | No restriction: the agent can change every file that the OS user can change. | Not restricted. |

A command does not always stay in the sandbox. When `allowed_builtin_tools` is omitted, or allows the edit tools, the run uses Codex's automatic approvals (`auto_review`): the agent can ask to run a command with more access, an automatic reviewer can approve the request, and the approved command then runs outside the sandbox. So even `read-only` is not a strict guarantee of no writes and no network. When `allowed_builtin_tools` is a list without the edit tools, Codex denies every such request, and the rules above hold for every command.

For example, so that Codex agents can run a CLI that talks to a local server and writes files in the workdir:

```toml
[scenarios.cli]
codex_sandbox = "workspace-write"
codex_network_access = true
```

`codex_network_access = true` is valid only with `codex_sandbox = "workspace-write"`: Codex has a network switch only for that sandbox (`sandbox_workspace_write.network_access`), and `danger-full-access` does not restrict the network. Another value or combination is a configuration error at load (exit `2`, also with `--dry-run`). Both settings can be set in `[defaults]`; a scenario that sets one replaces the default of that setting. The span metadata of a Codex run records `codex_sandbox` (and `codex_network_access` when it is on).

**macOS.** The open Codex issue [openai/codex#10390](https://github.com/openai/codex/issues/10390) reports that the Codex CLI on macOS ignores `network_access = true` in `workspace-write`: its sandbox still blocks the network, and the outbound connections of commands time out. For that reason, [Multica](https://github.com/multica-ai/multica) runs Codex with `danger-full-access` on macOS. With `openai-codex` 0.177.4 on macOS 27.3, the command of an airedale agent turn in `workspace-write` with network access did resolve external host names and reach a local HTTP server; without network access, both were blocked. This was checked with a local fake model in place of a real one. It does not repeat the CLI scenario of that issue. macOS CI (`test_agent_turn_network_access`) checks only the local server. If the commands of an agent still cannot reach the network, `danger-full-access` is a last resort: it turns the sandbox off, so use it only on an isolated runner (a machine that holds no file or credential the run must not reach). Set `codex_network_access = false` with it, so that a `[defaults]` value of `true` does not fail validation:

```toml
[scenarios.cli]
codex_sandbox = "danger-full-access"
codex_network_access = false
```

**Security.** `read-only` keeps the commands that stay in the sandbox from changing files; with automatic approvals, an approved command can change files and reach the network in any sandbox (see above). With `workspace-write`, the agent can change or delete any file of the workdir, including the run's isolated `CODEX_HOME` (it is inside the workdir) and its copy of `auth.json`. With `codex_network_access = true`, it can also reach every host that the machine can reach: the local servers of the evaluation, but also the internet, so it can send the files and credentials that it can read (in any sandbox) to another host. With `danger-full-access`, it has the files and the network of the OS user. In a writable sandbox, leaving the edit tools out of `allowed_builtin_tools` does not prevent writes: `apply_patch` (which Codex cannot remove) and the shell, when allowed, can write in the workdir without approval. Use a writable sandbox or network access only for tasks that need them, with repositories and prompts that you trust, on a machine that holds no credential the run must not reach.

The setting applies to Codex only. The Claude and pi engines ignore it. Airedale turns on no sandbox for them: Claude's built-in tools are pre-approved under `dontAsk` (`allowed_builtin_tools` is the only gate), so `Bash` can write in the workdir and reach the network; pi tools also run as the OS user (see [Pi isolation](#pi-isolation)).

#### Codex session record

By default, Codex keeps no session record of a run. With `codex_keep_session = true`, it writes the record during the run, in the run's isolated `CODEX_HOME`:

```text
<workdir>/.dd-ai-devx-codex-home/sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl
```

Use it when the agent runs a script that reads the tool results of its own session, for example the raw answers of an MCP server. The commands of the agent have `CODEX_HOME` (unless a Codex `shell_environment_policy` removes it) and `CODEX_THREAD_ID`, so the script can find the file. Each line of the file is a JSON object. A completed MCP call is a line with `payload.type = "item_completed"` and a `payload.item` of type `McpToolCall`, with the server, the tool, the arguments and the result. Codex shortens a result above 64 KiB. The format belongs to Codex and can change with its version.

Airedale does not copy the record: it is deleted with the workdir after the run. The record holds the prompts and the tool results as plain text. In a writable sandbox, the agent can change it, so do not use it as proof of what the agent did. The setting applies to Codex only, with every `codex_sandbox`. It can be set in `[defaults]`; a scenario value replaces the default. The span metadata of a Codex run records `codex_keep_session` when it is on.

#### MCP server fields (`[mcp_servers.<name>]`)

Server blocks use the same field model as a standard `.mcp.json` file. Two
transports are supported:

- **stdio** — the agent SDK launches a local process and speaks MCP over its
  standard streams.
- **http** — the agent connects to an MCP endpoint over HTTP. This is the only
  transport that participates in distributed tracing: when the server is
  LLMObs-instrumented, the trace headers injected into its requests let its
  agent and sub-agent spans link back to the experiment (see
  [How distributed tracing works](#how-distributed-tracing-works)).

An http server may additionally carry `command`/`args`/`env`, which the harness
uses to auto-start the server when it is unreachable; `url` must then resolve to
localhost. Reachability is probed through the MCP protocol itself with a
`tools/list` call.

| Key | Type | Description |
|-----|------|-------------|
| `type` | string | `"stdio"` or `"http"`; inferred from `url`/`command` when omitted |
| `command` | string | Stdio executable, or (http) command to auto-start the server |
| `args` | list of strings | Arguments for `command` |
| `env` | table | Extra environment variables for `command` |
| `url` | string | HTTP(S) MCP endpoint (enables trace-header injection) |
| `headers` | table | Static HTTP headers (http transport only) |
| `tool_names` | list of strings | Allow-list of MCP tools; empty = all tools |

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

#### Task fields (`[tasks.<id>]`)

Each task is its own table keyed by a stable task **id** (`[tasks.ssi_overview]`).
The id is used in experiment names and datasets, and must be unique — TOML
forbids duplicate keys, so a repeated id is a parse error.

| Key | Type | Required | Description |
|-----|------|----------|-------------|
| `prompt` | string | yes | User prompt sent to the model |
| `criteria` | list of strings | no | Rubric criteria (one judge call each). Required unless a scored evaluator is configured. |
| `description` | string | no | Human-readable task description |
| `context` | string | no | Extra context appended to the prompt |
| `latency_threshold_ms` | int | no | Latency limit used by an explicit `latency` evaluator when `max_ms` is omitted; otherwise reported only. |
| `evaluators` | array of tables | no | Deterministic output checks; a task list replaces the default list. |

#### Deterministic evaluators

A task can use deterministic checks next to the judge or without it. At least
one scored check or a non-empty `criteria` list is required. An empty task list
`evaluators = []` disables default checks for that task.

```toml
[tasks.response]
prompt = "Return a count as JSON."
evaluators = [
  { type = "json_match", expected = { count = 12 } },
  { type = "tool_calls", forbid = ["tool.file_change"] },
  { type = "latency", max_ms = 30000, report_only = true },
]
```

Each entry has `type`, optional `name` (defaults to the type),
`pass_threshold` (default `1.0`, range 0 to 1), and `report_only` (default
`false`). Labels must match `[A-Za-z0-9_-]+`, be unique per task, and cannot be
`rubric_score` or `decisions_rubric_score`. Give each entry a `name` when a
task has more than one check of the same type.

| Type | Settings | Score |
|------|----------|-------|
| `regex` | `pattern`: Python regular expression | 1 when the pattern occurs in the answer; otherwise 0. |
| `json_match` | `expected`: JSON-compatible TOML value; `mode`: `subset` (default) or `exact` | Fraction of matching leaf paths. Arrays and empty nested objects are leaves. Exact mode also counts extra paths. |
| `tool_calls` | `forbid`, `require`: lists of raw or canonical tool names; at least one must be non-empty | Fraction of rules that hold. A trailing `*` matches a prefix. |
| `latency` | `max_ms`: positive integer, or use the task's `latency_threshold_ms` | 1 when agent run time is within the limit; otherwise 0. |
| `command` | `run`: non-empty argument list; `timeout_seconds`: greater than 0 and at most 3600 (default 300); `output_tail_bytes`: 0–16384 (default 0) | 1 on exit 0; 0 on a nonzero exit or timeout. |
| `python` | `file`: Python file relative to the experiment file or an absolute path; `function`: callable name | Boolean or number in [0, 1], or an `EvaluatorResult`. |

Regex patterns are trusted configuration. Python's regex engine has no timeout;
a slow pattern can block other cells and delay cancellation, even when it runs
in a thread.

JSON comparison is recursive and type-sensitive: a Boolean does not equal a
number. An answer can be JSON or contain exactly one fenced JSON block. A
non-finite number or a TOML date in `expected` is not allowed.

A rule matches the raw name or the canonical name of a recorded call. Matching
is case-sensitive; a trailing `*` matches a prefix. Unknown names remain
matchable by their raw name. Rules starting with `tool.` must match a known
canonical name or configuration fails. The result metadata lists up to 50
sorted, distinct raw names in `tool_names` and canonical names in
`canonical_names`.

| Canonical name | Claude | Codex | Pi |
|---|---|---|---|
| `tool.shell` | `Bash`, `BashOutput`, `KillShell` | `shell` | `bash`, `powershell` |
| `tool.file_read` | `Read`, `NotebookRead` | none | `read` |
| `tool.file_change` | `Write`, `Edit`, `MultiEdit`, `NotebookEdit` | `apply_patch` | `write`, `edit` |
| `tool.file_search` | `Grep`, `Glob`, `LS` | none | `grep`, `find`, `ls` |
| `tool.web` | `WebSearch`, `WebFetch` | `web_search` | none |
| `tool.subagent` | `Task`, `Agent`, `claude.nested_agent` | `codex.collab_agent.*` | none |

MCP calls use `mcp.<server>.<tool>` when the server and tool are known,
`mcp.<server>.*` when only the server is known, or `mcp.*` otherwise. The `*`
in the latter two names is literal. An exact rule never matches these forms;
a prefix rule matches only when it is at least as wide. For example,
`mcp.docs-api.*` matches `mcp.docs-api.*`, but `mcp.docs-api.get*` does not.
Each output record retains `name` and adds `canonical_name` (or `null`).

**Limits:**

1. This check runs after the agent run. It does not stop a call; pre-execution
   guards are tracked in [#41](https://github.com/DataDog/airedale/issues/41).
2. A match says which tool was called, not what it did. A shell can read,
   change or delete files, or use the network. `forbid = ["tool.file_change"]`
   does not prove that files stayed unchanged. Use workspace capture and a
   `command` check for that.
3. Codex uses `shell` for reading and searching. `require = ["tool.file_read"]`
   cannot hold for Codex built-ins.
4. Pi has no built-in web or sub-agent tool. `require = ["tool.web"]` cannot
   hold for Pi built-ins.
5. Failed, declined and nested calls count.
6. A call the engine does not report is not in `tool_calls`.
7. Pi's exact MCP name comes from its call result report, or from a probe
   catalog when the report is absent. Both are inferred: an extension hook can
   replace the report, and the probe and Pi sessions can list different tools.
   A wrong name can change a `forbid` or `require` result. Pi 1.4.0–1.5.1 and
   1.10.0–1.11.0 write the report for model and nested calls. Without a report
   or catalog, the name has at most the server. Repository `.pi/mcp.json`
   servers are not probed; a failed probe also gives no catalog. An allow-list
   in `tool_names` is not a complete catalog.
8. Claude's canonical MCP name has at most the server; an exact rule matches
   only the raw name. For server names with `__` or characters outside letters,
   digits, `_` and `-`, use `mcp.<server>.*`. For the second kind the server
   is inferred and can be wrong if Claude sanitizes names differently.

Existing raw matches remain. Results can change when Pi calls match `mcp.`
rules through canonical names, when Claude calls match server-prefix rules for
names with `__` or special characters, or when `t*`, `to*`, `too*`, `tool*`
or `tool.` rules match built-in canonical names.

##### Workspace command checks

A command runs after a successful agent run and after workspace capture, but before
workspace removal. Commands run in configuration order. `run` is an argument list,
not a shell command; use an explicit shell only when needed. On Windows, `.cmd`
and `.bat` files can run through `cmd.exe` even with an argument list.

```toml
evaluators = [{ type = "command", name = "tests", run = ["python", "-m", "pytest"], timeout_seconds = 300 }]
```

**Trust:** The command runs as the same OS user, without a sandbox, in the
workspace that the agent changed. It can execute files the agent wrote, such as
`conftest.py`, tests, or build scripts. Trust it as you trust the agent's own
commands. It can read every file the user can read, including `~/.codex/auth.json`,
the pi `auth.json`, and the Codex `auth.json` copy in the workspace.

The scenario `env` rules apply. Provider credentials, gateway `api_key_env` names,
and pi session names are removed. Inherited `DD_*`, `DATADOG_*`, and `_DD_*`
names pass only with an exact `allow`; explicit scenario `env.set` values apply
unchanged as for the agent CLI. On Windows, `SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`,
`COMSPEC`, and `PATHEXT` pass. Airedale adds no gateway token or `CODEX_HOME`.
Other parent secrets can still pass under `allow = ["*"]`.

By default, only the exit code, timeout, duration, byte counts, and report status
leave the machine. `output_tail_bytes` sends the last N bytes of stdout and stderr
to LLM Observability without redaction. Bytes are decoded as UTF-8, with replacement
characters for invalid bytes. A failed or timed-out
command with output writes a mode `0600` private report on POSIX; Windows writes
no file and reports `not_written`.

A timeout stops the process tree. Allow up to 12 seconds after the timeout for
cleanup (up to 17 seconds on Windows without a Job Object), or up to 7 seconds
after a normal exit when a child holds a pipe open, plus report-write time. A
POSIX child that leaves the process group with `setsid` can survive. On Windows, a child started before Job Object assignment can survive;
if the job is unavailable, the `taskkill` fallback cannot find children after the
command has already exited.

##### Python checks

```toml
evaluators = [{ type = "python", name = "custom", file = "checks.py", function = "score" }]
```

The function takes one `EvaluatorContext` and returns a Boolean, a finite number in
[0, 1], or an `EvaluatorResult`. It can be `async def`; synchronous functions run
in a worker thread. Functions must support concurrent calls. Each call receives a
copy of the input, output, expected output, and metadata. Result metadata must be
JSON-safe, tags must map strings to strings, and reasoning, metadata JSON, and
tags JSON are each limited to 65,536 characters. A score at or above
`pass_threshold` passes unless the result sets an assessment.

**Trust:** Python checks run inside Airedale with its full environment, including
Datadog and provider keys. They can read and change everything Airedale can. Each
file is imported once before LLM Observability starts, never on `--dry-run`. The
loader does not add the file's directory to `sys.path`, so it cannot import sibling
files through that directory. A later experiment call loads fresh source. A hanging
synchronous function keeps its thread after Ctrl+C cancels the cell. At exit,
`asyncio.run` waits without a limit on Python 3.11 and up to 300 seconds on Python
3.12 and later; a second Ctrl+C force-quits.

A latency check adds `checks.run_ms` to task output. It measures the agent run,
not workspace setup or capture. Each check reports a separate score and
assessment. The summary uses the lowest scored evaluator value for each run;
a run passes only when all scored checks pass. `report_only` checks do not
change the score or gate. `--min-score` checks the mean of these run scores for
each cell and fails on missing scored results.

---

### Working directories

By default every `(model, scenario, task)` repetition runs in a **fresh empty
temporary directory** — a hermetic sandbox. A scenario can instead configure a
`workdir` so the agent runs inside a checkout of a git repository (optionally at
a ref), with files staged in. Each run/repetition gets its **own fresh
workspace**, so file mutations never leak between repetitions.

```toml
[scenarios.regression.workdir]
repo = "self"          # "self" (repo containing experiment.toml) | a git URL | a local path
ref  = "v2.3.0"        # optional; default = the source repo's current HEAD
capture = true         # optional; record workspace changes with default limits

# Ordered setup steps applied inside each fresh worktree (all optional):
[[scenarios.regression.workdir.steps]]
op    = "restore"      # git restore --source=<from> -- <paths...> (requires a repo)
from  = "v2.2.0"
paths = ["src/api/**", "README.md"]

[[scenarios.regression.workdir.steps]]
op    = "remove"       # delete matching globs from the worktree
paths = ["secrets/**"]

[[scenarios.regression.workdir.steps]]
op      = "write"      # create/overwrite a file; exactly one of content/source
path    = "NOTES.md"
content = "Evaluate the migration."

[[scenarios.regression.workdir.steps]]
op     = "write"
path   = "fixtures/input.json"
source = "./fixtures/input.json"   # resolved relative to experiment.toml's dir
```

| Key | Type | Description |
|-----|------|-------------|
| `repo` | string | `"self"`, a git URL, or a local path. Omitted = start from an empty directory |
| `ref` | string | Branch/tag/commit to check out; default = source repo's current HEAD |
| `steps` | array of tables | Ordered setup steps, each discriminated by `op` (`restore` / `remove` / `write`) |
| `capture` | boolean or table | Opt in to a bounded record of changes after setup; default is off |

#### Workspace capture

Set `capture = true` to use the defaults. To change the limits, omit that line
and use a table instead:

```toml
[scenarios.regression.workdir.capture]
max_bytes = 262144       # whole workspace object; range 4096–2000000
max_files = 200          # entries; range 1–10000
max_file_bytes = 65536   # each patch or content; range 1–max_bytes
exclude = ["node_modules", "dist"]  # literal workspace-relative paths
```

The limits count the JSON representation with ASCII escapes. The configuration
must leave enough space for the empty object and the exclusion list. Each
`exclude` path uses `/`, has no empty, `.` or `..` part, and is at most 255 UTF-8
bytes. At most 64 paths are allowed. A leading `./` and a trailing `/` are
removed. `[defaults.workdir]` can set capture; a scenario's own `workdir`
replaces that default.

A successful run adds `workspace` to its output. Without capture, the output
keeps its four fields. The workspace object has `schema_version`, `mode`
(`git` or `files`), `status` (`ok`, `partial`, or `error`), `reason`,
`truncated`, `total_files`, `omitted_files`, `limits`, and `files`. Each file
entry has its path, change, kind, size, SHA-256, and binary flag. A git entry
can have a complete `patch`; a files entry can have complete `content`.
Otherwise `text_omitted` says why, such as `binary`, `too_large`, `too_slow`,
`budget`, `timeout`, or `credential_copy`. A text is complete or absent, never
cut. To bound memory, `budget` can also omit text before the JSON limit is reached.
Names that are not valid UTF-8 are not listed. Deleted files have no new
size or hash. Tracked submodules are not captured.

The baseline is taken after all setup steps, before the runner starts. Git mode
compares against a private index, not the real index or `HEAD`; files mode
compares against a listing of the empty workspace after setup. The capture runs
before workspace cleanup. It has a 60-second limit, separate from the runner's
timeout. A blocking file-system call can exceed that limit. Hashes stop at
64 MiB. Text input is limited to 1 MiB and 20,000 lines per side. A patch
worker has 2 seconds per text; a slow patch gets `too_slow`.

On a runner error or timeout, captured entries go to a private report, not the
row output. Capture failures do not replace the run result. Cancellation does
not start a capture. With LLM Observability enabled, the
`workspace_capture` metadata summary contains only the mode, status, reason,
truncation and counts, `run_failed`, and, for a failed run, whether the report
was `written`, `not_written`, or `none`. It contains no file names or text.

Capture runs on Linux and macOS with the required POSIX operations, and on
Windows build 17763 or later with a local NTFS workspace. Unsupported platforms,
remote volumes, other file systems, and failed root volume or case-sensitivity
checks give `error` / `unsafe_platform`, without a workspace read.

Git mode requires Git 2.32 or later and creates a private git directory in the
user cache. It uses an absolute `$XDG_CACHE_HOME` when set; otherwise it uses
`~/.cache` on Linux, `~/Library/Caches` on macOS, or `%LOCALAPPDATA%` on Windows
(falling back to `~/AppData/Local`). On POSIX the directory must belong to the
user and have mode `0700`. On Windows it must belong to the user and have a
protected access list that permits only the user, SYSTEM and Administrators.
The cache must be outside the workspace, clone cache and temporary directories.
An unsafe location gives `unsafe_storage`; an unsafe Git version or configuration
gives `git_unsafe`. The private git directory unsets `text`, `eol`, `crlf`,
`working-tree-encoding`, `ident` and `filter`, so the old side of each entry is
the raw workspace bytes after setup. A changed root gives `changed_during_capture`.
Other fixed reasons include `baseline_failed`, `guard_incomplete`, `git_failed`,
`unreadable_paths`, `timeout`, and `internal_error`; raw Git errors are not included.

The safe reader opens directories and files by descriptor or handle, does not
follow links or cross mounts, and checks that the workspace root has not changed.
On Windows it denies write sharing while it reads a file. It refuses unsafe names
and case-sensitive subdirectories; it does not capture alternate data streams.
An exclusion matches names: a tracked 8.3 alias of an excluded path is not
excluded by the long name.

On Windows, git mode checks each file that Git staged with bytes different from
`HEAD`. If the reader cannot read the same bytes, the baseline fails with
`git_unsafe`. This includes files staged through a junction, a mount point or a
case-sensitive directory, and offline files. If a junction appears after the
baseline, paths below it are refused with `partial` / `changed_during_capture`.
A junction to a large tree can make capture reach its 60-second limit.

Git can still read workspace `.gitignore` and `.gitattributes` files, even below
an exclusion, to decide which paths changed. Such a file can hide a change, but
its contents do not supply output bytes. Use a trusted Git executable and
trusted repositories.

The Codex home `.dd-ai-devx-codex-home`, the scenario skills staged for Claude
or Codex, and configured exclusions are not captured. Other repository skills
remain eligible. The copy guard hides exact copies and LF or CRLF variants of
the operator's Codex and pi `auth.json` files seen at baseline, and of the
isolated Codex `auth.json` seen at capture. It is not a secret scanner. A
refreshed credential that exists only during the run, is copied elsewhere, and
is then replaced in the isolated Codex home before capture is **not covered**.
Exclude sensitive paths explicitly;
review capture output and reports before sharing them.

Notes:

- **`repo = "self"`** refers to the git repository that contains
  `experiment.toml` (validated at load — an error if the config is not inside a
  git repo). It is cloned (`--no-hardlinks`) into an isolated cache, so the eval
  **never mutates your real checkout**.
- A repo source is **cloned once**, lazily; each workspace is a `git worktree` of
  that clone. The whole cache is deleted at the end of the run.
- `restore` requires a `repo`; `remove`/`write` work with or without one. A
  `write` `path` must stay inside the workspace (no `..`/absolute paths).
- **The repo's own project config is honored.** If a cloned repo ships
  `.claude/`, `.codex/`, `AGENTS.md`/`CLAUDE.md`, project subagents/skills, or a
  `.mcp.json`, those are discovered automatically. Claude's `.mcp.json` servers
  are merged in (and get distributed-trace headers); a scenario-configured MCP
  server **wins** on a name collision. Codex does not read `.mcp.json`.
- **Codex hermeticity.** Codex reads MCP servers (and other global config) from
  `$CODEX_HOME/config.toml` (global, default `~/.codex`). The harness **always**
  isolates `CODEX_HOME` to a fresh per-run directory so the operator's global
  Codex config never leaks into a run. Authentication still works: env auth (a
  gateway token or `OPENAI_API_KEY`) is used directly, and when relying on
  `codex login` the harness copies only `auth.json` into the isolated home — so
  login auth keeps working without pulling in the global `config.toml`. A
  repo-committed `.codex/config.toml` is not read by Codex for MCP servers.
  The Codex turn cap requires usage in each model response; missing usage can make the count too low.
  Codex can start another request before the interrupt takes effect, so the cap does not set an exact request limit.
- **Pi isolation.** <a id="pi-isolation"></a> Pi reads user-level config
  (settings, packages, extensions, MCP servers, models, skills, `AGENTS.md`,
  credentials) from its agent directory (default `~/.pi/agent`). The harness
  **always** points `PI_CODING_AGENT_DIR` at a fresh private temp directory
  **outside** the workspace (deleted after the run; also when `TMPDIR`,
  `TEMP` or `TMP` points into the workspace), so none of the operator's
  pi config loads. It holds only the generated `models.json` (gateway),
  `mcp.json` (scenario MCP servers) and, when no gateway credential or provider
  API-key env var is set, a **copy** of the operator's pi `auth.json`. Pi also
  runs with `--no-session`, `--no-skills` (so `~/.agents/skills` does not load;
  scenario skills, the `skills` paths of `.pi/settings.json`, and the skills
  that pi finds in `.pi/skills` and `.agents/skills` (also in subdirectories)
  are passed with `--skill`), `--approve` (a cloned
  repo's `.pi/` files load, like `.claude/` for Claude), `--no-context-files`
  (an `AGENTS.md`/`CLAUDE.md` in a parent directory of the workspace does not
  load; the workspace's own file is added to the system prompt) and
  `PI_OFFLINE=1` (no model-catalog refresh). Pi does not read `.mcp.json`; it reads a repo's
  `.pi/mcp.json` (its `direct` tools stay available; for its `codemode`
  tools, add `codemode` to `allowed_builtin_tools`). Because
  pi lets a project server replace a same-named scenario server, such a name
  collision fails the run. **The boundary:** the project configuration is
  **part of the experiment**, and the user configuration is not. Everything
  that the evaluated repo carries loads and counts: `.pi/extensions` and the
  tools they register (also tools with the name of an MCP tool), `.pi/mcp.json`
  servers, `.pi/skills`, `.agents/skills` and `.pi/settings.json`. Airedale does
  not filter those tools, so a repo extension can add tools to the run. The
  operator's own configuration must not load: `~/.pi/agent` extensions, skills,
  prompt templates, themes, settings, packages and `mcp.json`, `~/.agents/skills`
  and context files above the workspace. `tests/test_pi_isolation.py` checks
  only part of this against the installed `pi`: it observes extension commands,
  skill and prompt template names, and extension and MCP marker files, for a
  fake home and a project that both have them. It does not observe settings,
  themes, packages, `auth.json` or the content of context files. Context
  files are checked only through the `--no-context-files` flag.
  **Trust:** with `--approve`, a cloned repo's
  `.pi/extensions` and project packages run inside the pi process with its
  environment (as `.claude/settings.json` hooks do for Claude). Only
  evaluate repositories you trust. The shared [agent environment rules](#agent-environment)
  remove Datadog prefixes unless an exact name is allowed, and remove unused
  provider credentials and gateway key names. A Datadog key under another name
  can still pass under the default rules. A gateway credential goes to pi in
  its private `models.json`; a native provider key can pass when no gateway
  credential is used. A stdio MCP server can receive an explicitly allowed
  Datadog name, but `$NAME` in an MCP `env` value is not expanded. Experiment
  metadata records MCP `env` names with `<set>` in place of each value. The
  MCP tool-list probe uses the MCP SDK defaults and the server's own `env`, not
  the scenario rules.
  The task prompt goes to pi on stdin, so a prompt
  that starts with `@` is not read as a file.

---

### `gateway.toml`

Pass via `--gateway-config PATH`; omit it to use the standard provider APIs and
env-var keys (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY`).

| Key | Type | Description |
|-----|------|-------------|
| `providers.<name>.base_url` | string | Gateway base URL for this provider |
| `providers.<name>.credentials_helper` | string | Shell command yielding a bearer token (UTF-8 output) |
| `providers.<name>.api_key_env` | string | Env var holding a static API key (alternative to helper) |
| `providers.<name>.headers` | table | Static extra headers for every request to this provider |
| `providers.<name>.pi_models` | array of tables | Pi harness only: extra pi model definitions (pi `models.json` `models` entries, passed as-is) |

`headers`, `credentials_helper` and an `api_key_env` other than the provider's own variable apply only to a gateway: setting one without `base_url` is a load error (`ConfigError` naming the provider and the keys). Set `base_url`, or remove them.

Credential resolution priority (per provider):

1. `credentials_helper` → runs the command once, caches for 30 minutes, prefers JWT-shaped output.
   The output of the command must be UTF-8 on all platforms (on Windows too: the code page of the system is not
   used). One leading UTF-8 byte order mark is accepted. If the helper exits with 0 and its output is not valid UTF-8,
   Airedale raises a `RuntimeError` with a fixed decode-error message, and does not retry. A helper that exits with a
   non-zero code is retried as before, and the error names its exit code. Airedale never reads the error output
   (`stderr`) of the helper.
2. `api_key_env` → reads the named environment variable.
3. Falls back to the provider SDK default (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY`).

**Pi and model details.** Pi needs model details (API type, context window,
output limit, cost) that a gateway model list does not give. The pi harness does
not define models: it changes pi's *built-in* `anthropic` / `openai` provider
(`baseUrl`, `headers`, credential), and pi's built-in model catalog supplies the
details. Use the same `base_url` as for the native harness (no `/v1` for
Anthropic, `/v1` for OpenAI). A `credentials_helper` token is sent as
`Authorization: Bearer`. Only for a model that is not in pi's catalog, add its
definition:

```toml
[[providers.anthropic.pi_models]]
id = "claude-next"            # sent to the API; must equal the model name in experiment.toml
reasoning = true
input = ["text", "image"]
contextWindow = 200000
maxTokens = 64000
cost = { input = 3, output = 15, cacheRead = 0.3, cacheWrite = 3.75 }
```

`pi_models` entries go to pi as-is, and pi resolves `$NAME` and `!command` in
their values, so treat `gateway.toml` as trusted input (it already holds
`credentials_helper` commands). The run fails if pi reports a model other than
the one requested, if the final answer is incomplete (stop reason other than
`stop`, for example `length`), or if pi exits before the run settles.

---

## Skills

Scenarios can expose **Agent Skills** (SKILL.md packages) to both execution
engines. Define each skill directory once in the top-level `skills` registry
(`<name> = "<path>"`) and reference it by name from `scenario.skills` — the
harness stages each referenced skill into the engine's discoverable location
within the per-run temporary working directory before the agent starts.

For **Claude** (`claude-agent-sdk`), skills are copied to
`<cwd>/.claude/skills/<name>` and allow-listed in `ClaudeAgentOptions`.
For **Codex** (`openai-codex`), skills are copied to `<cwd>/.codex/skills/<name>`
and approved via the thread config. For **pi**, nothing is copied: each skill
directory is passed with `--skill`, together with the project skills in
`<cwd>/.pi/skills` and `<cwd>/.agents/skills`. All engines share the same
SKILL.md package format, so a single configured directory works for whichever
engine the model uses.

See `examples/skills/example-skill/SKILL.md` for a minimal skill template.

---

## How distributed tracing works

Before each run the harness calls `LLMObs.inject_distributed_headers()` and
merges the resulting trace-context headers into the static HTTP headers sent to
every HTTP-transport MCP server (`McpServerSpec.merged_headers`). When the MCP
server is itself LLMObs-instrumented, its spans (including any sub-agent or LLM
spans inside the server) link to the experiment span, making the experiment's
`token_count` a true full-stack count. Stdio-transport servers cannot receive
per-request headers; for those servers, only the tokens reported directly by the
provider SDK are counted.

---

## CLI reference

```
airedale CONFIG [options]

  CONFIG                     experiment TOML file (required positional argument)
  --gateway-config PATH      gateway TOML file; omit to use provider default APIs
  --model M                  run only these models (repeatable / comma-separated)
  --scenario S               run only these scenarios (repeatable / comma-separated)
  --task T                   run only these task ids (repeatable / comma-separated)
  --runs N                   override runs per cell
  --judge-model M            override rubric judge model; rejected for Decisions
  --jobs N                   total cells run concurrently across the matrix (default 1 = sequential)
  --dry-run                  print the matrix and exit without running
  --no-progress              disable the live progress display
  --[no-]agentless           LLMObs submission mode (default: agentless)
  --fail-fast                stop on the first task/evaluator error
  --run-timeout SECONDS      wall-clock limit for each agent run; overrides timeout_seconds
  --min-score X              exit 3 when a cell's mean score (all repetitions) is below X (0 to 1)
```

Each cell runs its `runs` repetitions sequentially, so `--jobs` is the total
number of in-flight agent runs at any time. A scenario's `timeout_seconds`
overrides `[defaults]`, and `--run-timeout` overrides both. The limit covers the
agent run, not workspace setup or judging. A slot can stay busy for the limit
plus cleanup time: about 3 seconds for Codex, 12 seconds for Pi, or 20 seconds
for Claude. Press Ctrl+C a second time to force the process to quit.

| Exit code | Meaning |
|---|---|
| `0` | Success. With `--min-score`, all cell means meet the threshold and no score is missing. |
| `1` | Runtime error, including the first error with `--fail-fast`. |
| `2` | Configuration error or invalid flag value, including unsupported Codex effort (even with `--dry-run`) or a Python evaluator import failure (not on `--dry-run`). Earlier versions failed each Codex cell instead (exit `0`, or `1` with `--fail-fast`). |
| `3` | The score gate failed. |
| `130` | The run was interrupted, including during cleanup. |

The gate uses the same rows and rules as the summary table's Score and Errors columns. It checks the mean of each cell over all repetitions. An error row, a summary warning, fewer rows than repetitions, or no cell fails the gate. `--dry-run` skips the gate. `--fail-fast` exits `1` before the gate. A first Ctrl+C during the run exits `130`; a second Ctrl+C force-quits. Cell cleanup waits at most 60 seconds before shared teardown continues. This does not bound CLI exit: `asyncio.run()` waits for a cell that ignores every cancellation, so a second Ctrl+C can be needed to force-quit.

---

## Run in CI

### Runner

Use a runner that can reach the private AI gateway, for example a self-hosted runner on the right network. The `claude-agent-sdk` wheel bundles Claude Code, and `openai-codex-cli-bin` bundles Codex. Pi is not bundled: install it or set `AIREDALE_PI_COMMAND` when using `harness = "pi"`.

### Project

Create a uv project in the CI repository. Pin Airedale to a commit in `pyproject.toml`, run `uv lock`, and commit `uv.lock`:

```toml
[project]
name = "eval-ci"
version = "0.1.0"
requires-python = ">=3.11,<3.15"
dependencies = ["airedale @ git+https://github.com/DataDog/airedale@<commit>"]
```

Replace `<commit>` with the full Airedale commit SHA. The lock file fixes Airedale, the SDKs, and their bundled CLIs so runs use the same versions.

### Secrets

Store `DD_API_KEY`, `DD_APP_KEY`, and the gateway key as CI secrets. In `gateway.toml`, use `api_key_env = "<VAR>"`, or use a `credentials_helper` that never prompts for a browser or TTY.

### Credential cache

Airedale caches helper tokens for 30 minutes for the judge and Codex. Claude Code runs the helper again after 2 hours. The token must stay valid for the full cache time.

### Command

```sh
uv run --frozen airedale experiment.toml --gateway-config gateway.toml --no-progress --jobs 4 --min-score 0.8
```

`uv run` uses the synced environment; `uv sync` alone does not put its executables on `PATH`. `--no-progress` keeps logs readable. `--jobs N` sets the number of agent runs at the same time.

### Threshold

The rubric marks one run as passing at its `pass_threshold` of `0.8`. With multiple scored evaluators, the run score is their lowest value. `--min-score 0.8` checks the mean run score of each cell.

### Exit codes

See the [CLI reference](#cli-reference) for all exit codes. A CI step can retry on `1`; do not retry on `2` or `3`. A cancelled job exits `130`.

### Example GitHub Actions workflow

```yaml
name: Evaluate
on: [workflow_dispatch]
jobs:
  evaluate:
    runs-on: [self-hosted, gateway-access]
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v6
      - run: uv sync --frozen
      - run: uv run --frozen airedale experiment.toml --gateway-config gateway.toml --no-progress --jobs 4 --min-score 0.8
        env:
          DD_API_KEY: ${{ secrets.DD_API_KEY }}
          DD_APP_KEY: ${{ secrets.DD_APP_KEY }}
          GATEWAY_API_KEY: ${{ secrets.GATEWAY_API_KEY }}
```

The CI of this repository does not run this example.

---

## Contributing

Contributions are welcome. See [`CONTRIBUTING.md`](./CONTRIBUTING.md) for the
development environment, dependency policy, testing requirements, coding style,
and pull-request conventions, and [`AGENTS.md`](./AGENTS.md) for the
architectural contract.

CI runs the whole test suite on Linux (`test (py3.11)` to `test (py3.14)`), on
Windows (`test-windows (py3.13)`) and on macOS (`test-macos (py3.13)`). See
"Continuous integration" in [`CONTRIBUTING.md`](./CONTRIBUTING.md).

---

## License

Licensed under the [Apache License 2.0](./LICENSE).
