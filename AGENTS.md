# AGENTS.md — airedale

Context for AI agents and human contributors working on this codebase. Read this
fully before making changes. It is both a contributor guide and the architectural
contract that every module must honor.

---

## 1. What this project is

`airedale` is a **config-driven evaluation harness** for agentic LLM runs.
Given two TOML files it runs an evaluation matrix and reports every cell to
**Datadog LLM Observability Experiments**.

The evaluation matrix is:

```
model  ×  scenario  ×  task   (each cell repeated `runs` times)
```

- **model** — a provider-qualified model string `"<provider>/<model>"`
  (e.g. `anthropic/claude-sonnet-4-6`, `openai/gpt-5.5`). Providers supported:
  `anthropic`, `openai`.
- **scenario** — a named config block describing the *runtime* offered to the
  model: which MCP servers are visible (and how to start them if needed), which
  skills are exposed, and optional prompt/tool tweaks.
- **task** — a prompt (+ optional context) plus evaluation criteria used by an
  LLM-as-judge scorer.

Each `(model, scenario, task)` cell becomes **one LLMObs experiment** with a
single-record dataset view, run `runs` times.

### Execution model — provider-native agentic SDKs

The model provider selects the execution engine:

| provider    | engine                                  |
|-------------|-----------------------------------------|
| `anthropic` | `claude-agent-sdk` (Claude Code)        |
| `openai`    | `openai-codex` (Codex)                  |

A scenario can set `harness = "pi"` (default `"native"`, which is the table
above). Then every model of that scenario runs through the **pi** coding agent
(`pi --mode json` subprocess, `harness/pi.py`), for both providers. Pi has no
Python API and no ddtrace integration. It gets the same outer `@agent` span as
Codex, but its children are more detailed: the pi JSON stream shows each step
while it runs, so `harness/pi_spans.py` makes one `llm` span for each model
call, one `tool` span for each tool execution (nested tool calls are children
of the tool that made them) and one `task` span for each compaction, all with
their real start and end times. When LLMObs is enabled, pi also loads the
collector extension `harness/pi_llmobs_extension.ts` (`-e`). It adds the
request time, the time to the first response byte, the HTTP status, the request
ID and the pi messages of each model request to the stream (as
`entry_appended` records; limits in the `pi_spans.py` docstring). The extension
does not make spans and does not send data out of pi: Python makes all the
spans. Its data comes from the pi process (repo code can write the same
entries), so it is validated, limited, and used for telemetry only.

MCP servers and skills are passed **natively** to these SDKs — we do NOT
reimplement a tool-calling loop. This is what enables:

- **Skills & subagents** support (both SDKs consume the open SKILL.md format).
- **Native LLMObs spans** for Claude (the ddtrace integration owns its spans);
  **decorator spans** (`@agent` / `@llm`) for Codex and pi, which have no native
  integration (shared in `harness/base.py` `DecoratorSpanAgentRunner`; pi
  overrides `_run_model_calls` to make one `llm` span per model call).
- **Distributed tracing for complete token counting:** before each run we call
  `LLMObs.inject_distributed_headers(...)` and merge the resulting headers into
  the HTTP headers sent to MCP servers. When the MCP server is itself
  LLMObs-instrumented, its spans (orchestrator + sub-agents) link to the
  experiment span, so the experiment's `token_count` reflects the full cost.

---

## 2. Configuration contract

Two TOML files. Parsing lives in `config/experiment.py` and `config/gateway.py`.
Use the stdlib `tomllib` (Python ≥ 3.11). Unknown keys should raise a clear
`ConfigError` (defined in `config/__init__.py`).

### 2.1 `experiment.toml`

```toml
# Required: LLMObs ml_app / project name that experiments & datasets land in.
project = "my-evals"

# Optional human description applied to the dataset.
description = "Example eval suite"

# Required: provider-qualified models to evaluate.
models = ["anthropic/claude-sonnet-4-6", "openai/gpt-5.5"]

# Optional: judge model for the rubric scorer. Default below.
# Decisions uses gpt-6-luna instead of this setting.
judge_model = "anthropic/claude-sonnet-4-6"

# Optional: "rubric" (default) or "decisions".
judge_type = "rubric"

# Optional: Decisions predicate threshold (default 0.5, range [0, 1]).
# Set this only when judge_type = "decisions".
# decisions_threshold = 0.5

# Optional: how many times to run each (model, scenario, task) cell. Default 1.
runs = 1

# Optional: stable dataset name. Defaults to `project`.
dataset_name = "my-evals"

# --- Shared registries: defined once, referenced by name -----------------
# Skill registry. Table key = skill name; value = Agent-Skills SKILL.md dir.
[skills]
apm = "./skills/apm"

# MCP server registry. Table key = server name. Fields mirror the .mcp.json
# model: type/command/args/env/url/headers. `type` is optional and inferred
# ("http" when `url` is set, "stdio" when only `command` is set).
[mcp_servers.apm]
# HTTP transport (supports distributed-trace header injection):
url = "http://localhost:8000/mcp"
headers = { source = "evals" }        # optional static headers
tool_names = ["search_apm_libraries"] # tools allow-listed for this server
# Optional managed auto-start: on an http server, `command` (+ args/env) is the
# command used to launch the server if it is unreachable. Reachability is probed
# via the MCP protocol itself (a tools/list call). `url` MUST then be localhost
# (any loopback host, IPv4 or IPv6).
command = "python"
args = ["-m", "my_mcp_server"]
env = { MCP_MODE = "both" }

# stdio transport (alternative to url; launched directly by the agent SDK):
[mcp_servers.tools]
command = "python"
args = ["-m", "my_stdio_server"]
env = { FOO = "bar" }
tool_names = ["do_thing"]

# Optional defaults applied to every scenario unless the scenario sets the same
# field. A scenario replaces each field entirely. The env keys fall back separately.
[defaults]
max_turns = 64          # outer agent loop cap (each engine counts it in its own way)
effort = "medium"       # reasoning effort checked and sent by each engine
# May also default the list/table fields, all optional:
# system_prompt = "..."
# skills = ["apm"]
# allowed_builtin_tools = ["Read", "Grep", "Glob"]
# mcp_servers = ["apm"]
# codex_sandbox = "read-only"         # Codex only; "read-only" (default) | "workspace-write" | "danger-full-access"
# codex_network_access = false        # Codex only; true requires codex_sandbox = "workspace-write"
# codex_keep_session = false          # Codex only; true keeps the session record during the run
# A default workdir is also allowed; a scenario setting its own [scenarios.X.workdir]
# replaces it entirely (no merge).
# [defaults.workdir]
# repo = "self"

# --- Scenarios: named runtime configurations -----------------------------
# Table key = scenario name (used in experiment names / tags). Scenarios
# reference shared skills / MCP servers BY NAME (no inline definitions).
[scenarios.fat-mcp]
description = "Full MCP orchestrator tool"
# harness = "pi"                      # optional; "native" (default) | "pi" (pi coding agent for every model)
system_prompt = "..."                 # optional; appended to the base system prompt
skills = ["apm"]                      # optional; names from the [skills] registry
# allowed_builtin_tools omitted -> ALL built-in tools allowed.
# allowed_builtin_tools = [] -> no built-in tools; = ["Read", ...] -> exactly those.
mcp_servers = ["apm"]                 # names from the [mcp_servers.<name>] registry
max_turns = 64                        # optional per-scenario override
effort = "medium"                     # optional per-scenario override
# codex_sandbox = "workspace-write"   # optional per-scenario override (Codex only)
# codex_network_access = true         # optional per-scenario override (Codex only)
# codex_keep_session = true           # optional per-scenario override (Codex only)

# --- Working directory: where the agent runs (optional) ------------------
# Without a `workdir` the cell runs in a fresh empty temp dir (hermetic
# sandbox). With one, each run/repetition gets a fresh git worktree of a
# cached clone (or an empty dir when `repo` is omitted), with ordered setup
# steps applied.
[scenarios.regression.workdir]
repo = "self"          # "self" (repo containing experiment.toml) | git URL | local path
ref  = "v2.3.0"        # optional; default = source repo's current HEAD
[[scenarios.regression.workdir.steps]]
op    = "restore"      # git restore --source=<from> -- <paths...> (needs a repo)
from  = "v2.2.0"
paths = ["src/api/**", "README.md"]
[[scenarios.regression.workdir.steps]]
op    = "remove"       # filesystem-delete matching globs from the worktree
paths = ["secrets/**"]
[[scenarios.regression.workdir.steps]]
op      = "write"      # create/overwrite a file (exactly one of content/source)
path    = "NOTES.md"
content = "Evaluate the migration."

# --- Tasks: prompts + evaluation criteria --------------------------------
# Table key = task id (unique by construction; TOML forbids duplicate keys).
[tasks.ssi_overview]
description = "[glossary] SSI definition"   # optional
prompt = "What is Single Step Instrumentation?"
context = "..."                              # optional extra context appended to the prompt
criteria = [                                 # rubric criteria, one judge call each; optional with a scored evaluator
    "Defines SSI correctly",
    "Mentions supported languages",
]
latency_threshold_ms = 30000                 # optional; used by an explicit latency evaluator
# evaluators = [{ type = "regex", pattern = "instrumentation" }]
```

Notes:
- Skills and MCP servers are defined **once** in the top-level `skills` and
  `mcp_servers` registries and referenced **by name** from scenarios
  (and from `[defaults]`), so they can be reused across scenarios without
  copy-paste. A scenario naming a skill/server absent from the registry is a
  `ConfigError`. Inline `[scenarios.<name>.mcp_servers.<x>]` tables and raw skill
  paths inside a scenario are rejected.
- `harness` (scenario or `[defaults]`): `"native"` (default; engine selected
  from the model provider) or `"pi"`. Any other value is a `ConfigError`.
- `[defaults]` may set `harness`, `max_turns`, `timeout_seconds`, `effort`, `system_prompt`, `skills`,
  `allowed_builtin_tools`, `mcp_servers`, `codex_sandbox`, `codex_network_access`,
  `codex_keep_session`, and `env`. A scenario value replaces the matching default
  entirely. For `env`,
  `allow`, `deny`, and `set` each fall back separately; their lists or tables are
  not merged. Agent CLI and child shell environments use these rules, but managed
  HTTP MCP servers and Airedale's own helpers do not. The filter is not an OS
  sandbox: trust the evaluated repo and model commands.
- `system_prompt` is optional on both scenarios and `[defaults]`; when present it
  is appended to the base system prompt.
- Tasks can set `evaluators`, an array of deterministic output checks (`regex`, `json_match`, `tool_calls`, `latency`, `command`, `python`). `[defaults].evaluators` applies to tasks that omit the field; a task list replaces it. Labels are unique and cannot use judge labels. A task needs criteria or at least one scored check. `report_only` checks do not affect the score. `tool_calls` rules match raw or canonical names; MCP names can be `mcp.<server>.*` when the tool is not known.
- `command` checks run an argument list in the changed workspace after capture; they use scenario environment rules with provider credentials, gateway key names, and pi session names removed. They are not sandboxed. `python` checks import a trusted file before LLMObs starts and run in the Airedale process with its full environment. See the README for output, cleanup, and security limits.
- Tasks are a table keyed by id (`[tasks.<id>]`), not an array of tables. The id
  comes from the table key, so it is unique by construction (TOML rejects
  duplicate keys); an array-of-tables `[[tasks]]` form is a `ConfigError`, and an
  in-body `id` key is rejected as unknown.
- `allowed_builtin_tools` semantics: **omitted ⇒ all built-in tools allowed**; an
  explicit empty list `[]` ⇒ no built-in tools; a non-empty list ⇒ exactly those.
  In code this is the `None`-vs-`()`-vs-tuple distinction on
  `ScenarioConfig.allowed_builtin_tools`. For Claude (`dontAsk` permission mode)
  the "all" case pre-approves the full `CLAUDE_BUILTIN_TOOLS` set. Codex maps
  names to tool controls as listed in the README. It always turns off
  `request_user_input`; `apply_patch` remains declared, but denied approvals and
  the read-only sandbox (the default `codex_sandbox`) prevent writes when edits
  are not allowed; a writable sandbox lets `apply_patch` and the shell write in
  the workdir. The report lists the direct tools of the first model request: for
  a catalog model with tool search, goal and sub-agent tools are deferred and
  found through `tool_search`. The sub-agent group also declares
  `list_agent_models`, which does not allow that group; MCP servers add
  `tool_search` and resource tools. The user-input override also removes the
  deferred `message_user.request_user_input`. Other models can declare different
  tools. For pi the
  list becomes `--tools` (Claude names such as `Read`/`Glob` are mapped to the pi
  tools `read`/`find`; "all" = `PI_BUILTIN_TOOLS`), plus `mcp__*` when any MCP
  server exists, because pi declares an MCP tool only when `--tools` matches it.
  `mcp__*` matches pi's real names (pi shortens long names and adds a hash on
  collisions); the scenario `tool_names` allow-list is enforced by
  `toolExposure` (`hidden` + `direct`) in the generated `mcp.json`.
- **Engine support for `max_turns` and `effort`:** Claude counts SDK turns and
  accepts `low`, `medium`, `high`, `xhigh`, and `max`; another value raises.
  Codex counts model requests and accepts `none`, `minimal`, `low`, `medium`,
  `high`, `xhigh`, `max`, and `ultra`; another value raises. Pi counts
  `turn_start` events and maps `off`, `minimal`, `low`, `medium`, `high`,
  `xhigh`, and `max` to `--thinking`; another value logs a warning. When you
  change how an engine applies `allowed_builtin_tools`,
  `max_turns`, or `effort`, update this bullet and the README table "Engine
  support for scenario limits".
- **Codex sandbox:** `codex_sandbox` (`"read-only"` default, `"workspace-write"`,
  `"danger-full-access"`: the Codex CLI `--sandbox` names) and
  `codex_network_access` (bool, default `false`) are scenario/`[defaults]`
  fields, checked at load (`ConfigError`); `codex_network_access = true`
  requires `"workspace-write"`. Only Codex uses them; Claude and pi ignore
  them (airedale turns on no sandbox for those engines; see the README section
  "Codex sandbox"). The sandbox binds the commands that stay in it: with
  `ApprovalMode.auto_review` (`allowed_builtin_tools` omitted, or allowing the
  edit tools) an approved request for more access runs outside it, also in
  `read-only`; with `deny_all` such requests are denied.
  `codex_sandbox_plan` (`harness/codex.py`) maps them: the
  thread always gets the SDK preset; without network the turn repeats it (the
  former behavior for `read-only`); with network the Codex config gets
  `sandbox_workspace_write.network_access=true`, plus `writable_roots=[]`,
  `exclude_slash_tmp=false` and `exclude_tmpdir_env_var=false` (the values of
  the turn preset; without them a workdir's `.codex/config.toml` adds writable
  roots, even for an untrusted project), and the turn gets **no**
  sandbox, because the SDK turn preset always sends `networkAccess: false` and a
  turn policy replaces the thread policy for that turn and the next ones
  (checked against the `openai-codex` 0.172.0 app-server). The span metadata
  records `codex_sandbox` (and `codex_network_access` when on). macOS:
  openai/codex#10390 reports that, in the Codex CLI, Seatbelt ignores
  `network_access` and the outbound connections of commands time out. With
  0.172.0 in `workspace-write` with network, in `command/exec` and in a
  `CodexRunner` agent turn driven by a local fake model through the gateway
  path, DNS and a localhost server were reachable (a turn that repeats the
  sandbox preset loses the network). With 0.177.4 on macOS 27.3, the
  `CodexRunner` agent-turn check had DNS and a localhost server reachable with
  network access and blocked without it; macOS CI
  (`test_agent_turn_network_access`) checks only the localhost server. These
  checks do not repeat the CLI scenario of openai/codex#10390. Check DNS with
  the system resolver (`socket.getaddrinfo`), not `dig` or `nslookup`: they
  send their own queries and do not use the macOS resolver socket, so they can
  resolve a name that the agent commands cannot. The README gives
  `danger-full-access` as a last resort on an isolated runner if agent
  commands still cannot reach the network, always with
  `codex_network_access = false` (a `[defaults]` value of `true` would
  otherwise fail validation).
  Re-check on a Codex upgrade.
- **Codex session record:** `codex_keep_session` (bool, default `false`) is a
  scenario/`[defaults]` field, checked at load (`ConfigError`). Only Codex uses
  it; Claude and pi ignore it. `CodexRunner` starts the thread with
  `ephemeral=not keep_session`, so Codex writes
  `sessions/YYYY/MM/DD/rollout-*.jsonl` in the isolated `CODEX_HOME` of the run.
  Nothing copies the record out: it is deleted with the workdir. The span
  metadata records `codex_keep_session` when on. `tests/test_codex_binary.py`
  checks its place, an MCP call with its result, and that a command of the agent
  finds it during the run. Re-check on a Codex upgrade.
- A scenario need not reference any MCP server — scenarios with no MCP servers
  are valid (model answers from skills/builtins only).
- `type` is optional; when omitted it is inferred ("http" if `url` is set,
  "stdio" if only `command` is set). Only `stdio` and `http` are supported.
- A `stdio` server defines `command` (+ optional `args`/`env`) and MUST NOT set
  `url`. An `http` server defines `url` (+ optional `headers`); it MAY also set
  `command` (+ `args`/`env`) as a managed auto-start command, in which case `url`
  MUST be localhost (any loopback host, IPv4 or IPv6).
- `tool_names` is the allow-list of MCP tools exposed; empty/omitted means "all
  tools the server advertises".
- `workdir` is a defaultable scenario block (override-entirely, like `skills`):
  - `repo`: `"self"` (the git toplevel containing `experiment.toml`, resolved &
    validated eagerly at load), a git URL, or a local path (resolved relative to
    the config dir). Omitted ⇒ start from an **empty** directory.
  - `ref`: branch/tag/commit checked out as the workspace base; default = the
    source repo's current HEAD.
  - `steps`: ordered ops, each discriminated by `op`:
    - `restore` — `from` (ref) + `paths` (non-empty pathspecs); requires a `repo`.
    - `remove` — `paths` (non-empty globs); filesystem-deletes from the worktree.
    - `write` — `path` (workspace-relative, no `..`/absolute) + exactly one of
      `content` (inline) or `source` (file copied in, resolved against the config
      dir).
  - `capture`: opt in with `true` or a table. Defaults: `max_bytes=262144`,
    `max_files=200`, `max_file_bytes=65536`, `exclude=[]`. `false` or omission
    leaves capture off. The limits and literal relative exclusions are validated
    at load; see the README for their ranges. The baseline is after setup and
    before runner creation. Git worktrees use a private index; empty workspaces
    use a file listing. The real index and `HEAD` are not changed.
  - Capture uses the safe reader on Linux, macOS, and Windows build 17763 or
    later on local NTFS. Other platforms and unsafe volume or root checks give
    `error` / `unsafe_platform` with no workspace read. On Windows the reader
    denies write sharing during reads, refuses unsafe names and case-sensitive
    subdirectories, and does not capture alternate data streams. Exclusions match
    names, so an excluded long name does not exclude a tracked 8.3 alias.
    Git mode proves each staged blob that differs from `HEAD` with the reader;
    a mismatch or refusal (including a junction, mount point, case-sensitive
    directory or offline file) gives `git_unsafe`. A junction made after the
    baseline gives `partial` / `changed_during_capture` for paths below it; a
    large tree can reach the 60-second limit. On Windows a failed run with
    captured entries reports `not_written` for its private report.
  - The private git directory is created in the user cache, outside the workspace,
    clone cache and temporary directories. On Windows the cache uses an absolute
    `XDG_CACHE_HOME`, then `LOCALAPPDATA`, then `~/AppData/Local`; its protected
    access list permits only the user, SYSTEM and Administrators. Unsafe storage
    or Git configuration fails closed. Git must be version 2.32 or later. The
    private git directory unsets `text`, `eol`, `crlf`, `working-tree-encoding`,
    `ident` and `filter`, so the old side of each entry is the raw workspace bytes
    after setup. The 60-second capture limit is separate from the runner timeout;
    a blocking file-system call can exceed it. Each patch worker request has a
    2-second limit.
  - The Codex home, staged scenario skills and configured exclusions are not
    captured. The copy guard hides exact copies and LF or CRLF variants of
    operator Codex and pi `auth.json` files seen at baseline and of isolated
    Codex `auth.json` at capture. It is not a secret scanner: a refreshed
    version copied during a run and replaced in the isolated home before capture
    is not covered. Git can
    read excluded ignore and attributes files for its rules, but their bytes do
    not supply the output. The safe reader does not follow links or cross mounts.
  - Each run/repetition gets a **fresh** workspace: a repo source is cloned once
    (lazily, `--no-hardlinks` for local sources so `repo="self"` never touches
    your checkout) into a cache, and every workspace is a `git worktree` of it.
  - **Project files are always honored.** A cloned repo's own `.claude/`,
    `.codex/`, `AGENTS.md`/`CLAUDE.md`, project subagents/skills, and `.mcp.json`
    are discovered automatically; a bare temp dir has none, so it stays hermetic.
  - **MCP discovery is harness-specific.** Claude: `strict_mcp_config` stays
    `True` and we parse `<cwd>/.mcp.json` ourselves into specs (repo HTTP servers
    thus also get distributed-trace headers); Codex does **not** read `.mcp.json`
    (its servers come from `$CODEX_HOME/config.toml`). Scenario-configured servers
    **win** on a name collision; discovered servers are not auto-started.
  - **Codex hermeticity.** Codex reads MCP servers (and all other global config)
    from `$CODEX_HOME/config.toml` (global, default `~/.codex`), so an operator's
    ambient servers would leak into runs (the Codex analog of Claude's
    `strict_mcp_config`). `CodexRunner._codex_env()` therefore **always** isolates
    `CODEX_HOME` to a fresh, empty per-run dir under `cwd`, so no global config
    ever loads. Auth is preserved on both paths: env auth (gateway token /
    `OPENAI_API_KEY`) is used directly; otherwise only `auth.json` is **copied**
    from the operator's real `CODEX_HOME` into the isolated dir, so `codex login`
    keeps working without inheriting the global `config.toml`. A repo-scoped
    `<cwd>/.codex/config.toml` is **not** read by Codex for MCP servers
    (verified), so there is no Codex project MCP discovery.
  - **Pi hermeticity.** Pi reads all user-level config (settings, packages,
    extensions, `mcp.json`, `models.json`, skills, `AGENTS.md`, `auth.json`)
    from its agent dir (default `~/.pi/agent`). `PiRunner` **always** sets
    `PI_CODING_AGENT_DIR` to a fresh private temp dir **outside** `cwd`
    (removed after the run; a temp parent inside `cwd`, for example from
    `TMPDIR`/`TEMP`/`TMP`, also through a symlink or another letter case, is
    skipped for the system
    temp dirs or the home dir, else the run fails) that holds only the generated `settings.json`,
    `models.json`, `mcp.json`, the appended system prompt and — only without
    gateway/env auth — a **copy** of the operator's pi `auth.json`. Pi runs with
    `--no-session`, `--no-skills` (blocks `~/.agents/skills` and `.agents/skills` above
    `cwd`; passed with `--skill`, in pi's precedence order: scenario skills,
    the `skills` paths of `<cwd>/.pi/settings.json`, the `<cwd>/.pi/skills`
    root (pi's directory loader has the rules of its discovery), then the
    skill files that pi's discovery finds in `<cwd>/.agents/skills`
    (`airedale.skills._pi_skill_entries`); collisions use the frontmatter
    `name`, as pi does. The frontmatter is cut and parsed as pi does it
    (`airedale.pi_frontmatter`): YAML 1.2 (`ruamel.yaml` for the syntax, with the
    core-schema scalar rules of the `yaml` package that pi uses, so `yes`, `1_000` and
    dates are strings and `0xff` is a number), checked over the whole document:
    a repeated key at any depth, `!!set` with a value that is not null, and `!!omap` /
    `!!pairs` with a bad item make pi skip the skill (an alias item in `!!omap` / `!!pairs` makes `pi_skill_dirs` raise
    `UnsupportedFrontmatterError`: the reader does not copy how the package reads it); numbers are keys of the same value
    when JavaScript says so. Skill discovery follows directory symlinks as pi does (checked in 1.4.0, 1.5.0 and 1.5.1), loads a file once by its real path (a link to a skill already loaded is not a collision) and **refuses** (`ValueError` naming the skill root and the link, before any probe) a symbolic link that leads back to a directory of the current walk path: pi follows such a cycle until the OS link limit and takes the skill names (for a skill with no `name`, the parent directory of the alias it meets first) from that limit, which cannot be copied. A link that is not a cycle (two links to one directory, a link to the project: the walk skips `.*`) behaves as in pi. A skill with no `name` that is reached through links whose parent directories have **different names** (its derived name depends on the link that pi reads first, and the order of a directory listing depends on the OS) is **refused** before the probe; the same derived name through every link is kept. Every alias of a file is compared, also one that is dropped as a shadowed or duplicate skill. The trees with links of `tests/test_pi_skills.py` are compared with pi's package manager and loader (`skill_tree`) by `(name, real file)` pair; the trees with a cycle are tested for the refusal. `tests/test_pi_skills.py` compares this with the installed
    pi releases. A tab is read exactly or not at all: tabs after `:`, before a
    comment or `:`, at the end of a line, and after a `-` or `?` that the scanner reads as an indicator are
    white space and are placed (not in the continuation line of a plain value); any
    other tab that the parser rejects (inside a plain value, as indentation) makes
    `pi_skill_dirs` raise `UnsupportedFrontmatterError`, because a tab that is read as a space could
    hide a name collision. Not reproduced: ignore files in `.agents/skills`, and
    the `!`/`+`/`-` filters of the settings `skills` list),
    `--approve` (project `.pi/` files are honored), `--no-context-files` (pi
    would read `AGENTS.md`/`CLAUDE.md` of every parent dir of `cwd`; the
    `cwd` file, chosen in pi's order with `AGENTS.override.md` first, is
    appended to the system prompt in pi's `project_context` format) and
    `PI_OFFLINE=1`. Parent
    `PI_*` session variables are removed from the env. Pi does not read
    `.mcp.json`; it reads `<cwd>/.pi/mcp.json` itself and merges it over the
    scenario servers. `airedale.pi_mcp_config` translates this merge and pi's validation of
    each entry (pi 1.4.0, 1.5.0 and 1.5.1; `tests/test_pi_mcp.py` compares all three with
    the installed pi releases when they are there). A run raises when the repo
    file would replace or change a scenario server (a definition, an override
    such as `"enabled": false`, a BOM is allowed); an entry that pi rejects
    (invalid, or a name that differs only in `-`/`_`) is no collision, and `{}`
    is a no-op override. The guard **fails closed**: the scenario entries it
    compares with are the ones written for pi, with the trace headers of the
    run (a repo entry that repeats a server replaces it, and drops the
    headers); an explicit `"type": null` is not a missing type; the URLs are read
    like JavaScript's `URL` (`airedale.whatwg_url`: tabs and newlines removed,
    `127.1` is `127.0.0.1`; a `%` zone id in an IPv6 host fails, as in pi), and a host that the reader cannot decide in every
    detail (any non-ASCII host: IDNA removes and maps characters, odd IPv6) counts as accepted by pi, whatever else
    fails in it (only an ASCII character that no mapping removes, such as a space, is a sure failure).
    **Known limit:** the strict check of the *scenario* servers needs an exact answer, so a scenario MCP server whose URL has a
    non-ASCII (IDNA) host, or an IPv6 literal that the reader cannot decide, is refused before the probe (pi may accept it); use the ASCII
    (punycode) form of the host. This is deliberate (fail closed) and documented in the README.
    Two scenario servers whose names differ only in `-`/`_` also raise (pi
    would run only one). `allowed_builtin_tools` is the complete `--tools`
    list for pi (plus `mcp__*` and pi's MCP resource tools when MCP servers are present; the resources of a server with a `tool_names` allow-list stay unavailable, as it is `hidden`; on Windows the all-tools default also has `powershell`): a repo extension tool is declared only when
    the scenario names it. Nested tool calls (`parentToolCallId`, for example
    from `codemode`) are in `tool_calls` after the model call that made them,
    in start order (each one after its own parent), with `parent_tool_id`; `usage` session entries (`entry_appended`, for example
    cache warming) count in the run usage. A run fails when any model call (assistant message) has no
    usable `usage` record (`airedale.types.is_valid_pi_usage`: an object with `input`
    and `output`, counts that are finite whole numbers >= 0, a `cost.total` that
    is there, finite and >= 0; pi 1.4.0 and 1.5.0 always write it, 0 for a model with an unknown price), even if the run total is not zero. A `usage` that is
    present in a tool result or a compaction result must be usable too (a
    compaction result or a tool result can have none); a `usage` entry must have a
    usable `usage`. A `message_end` record without a `message` object, or whose message has no non-empty string `role` (pi always writes both; custom role names are fine), is malformed too. Raw text of pi about the run never goes into an error, a log line or a span (see "Raw values of a failed run" below); tool output and tool errors follow "Tool output and tool errors" in section 9. A `tool_execution_start` or `tool_execution_end` record whose `toolCallId` or `toolName` is not a string, whose `parentToolCallId` (when there) is not a string, or whose `isError` is not a boolean (required on an end record: a failed tool must not read as a success), or whose `durationMs` (when there) has the wrong type, is malformed (it is not read as the empty id, as no parent or as a success) and is not given to the spans. An `agent_settled` record whose `aborted` is missing or not a boolean (pi always writes a boolean) is malformed and does not settle the run. A stdout record is parsed like `JSON.parse` (`airedale.js_json`): `NaN` and `Infinity` make it malformed, and an integer is the nearest double (`9007199254740993` is `9007199254740992`), and above the range of a double it is `Infinity`. A stdout record that is not valid UTF-8 counts as a malformed record (it is not decoded with replacement characters) and fails the run. An assistant message whose `content` is not a list (`null`, no field, a string), or has a block that is not a text (`text` string), thinking (`thinking` string) or toolCall (`id` and `name` strings, `arguments` object) block of pi-ai, is damaged and fails the run; `content: []` is a valid response. A final response with no text is valid and gives an empty answer (the diagnostic text is only for a run with no final message). `reasoning` tokens above `output` tokens make the record damaged (in every provider of pi-ai 1.4.0 and 1.5.0 the thinking tokens are inside the output tokens). `total_tokens` is always the sum of the parts (`input`, `output`, `cacheRead`, `cacheWrite`), whatever the `totalTokens` of pi says: pi writes it in other ways for other APIs (the provider's total for OpenAI Responses and Google, no cache for Bedrock), and a different value is not an error; the field must only be a valid count. A zero record is data: a run whose records are all valid and all zero succeeds (pi has no generic check of the total). Parallel calls of one turn with the same id (even "") are open together and pi ends them in the order of completion, so their results can not be matched: the run fails. Pi can reuse a `toolCallId` (even
    ""): the collector keeps each execution, binds the n-th transcript call
    with an id to the n-th top-level execution (no `parentToolCallId`) with that id, and gives a nested call to
    the latest execution with the parent id at its start if that one is still open; if it has ended, the call waits for the next execution with that id, and
    only at the end of the run takes the ended one (the span recorder does the same: `close()`). A call of a response with
    `stopReason` `error` or `aborted` (pi runs no tool for it, and may retry with the same
    ids) takes no execution and shows "tool did not run".
    A reported URL has only scheme, host and port (read with `airedale.whatwg_url`); when the reader is not sure about the host (non-ASCII, odd IPv6) or cannot read the URL, it is reported as `<redacted>`. Project `.pi/mcp.json` servers that pi loads (valid, not `enabled: false`; read once after the metadata probe, right before pi starts, so a task that edits the file changes nothing, and a probed server that edits it is seen) are also listed in
    the span metadata and the agent manifest (`PiRunner._reported_mcp_servers`),
    but they are not probed for tools, and they get no distributed-trace
    headers: pi reads the repo file as it is, and a project entry replaces a
    user-level entry with the same name, so the runner cannot add headers
    without changing the evaluated repo (Codex does not use project servers
    at all). Pi names MCP tools with a hash suffix
    when long or when names of one server collide after sanitizing;
    `pi_mcp_tool_names` reproduces this from the server's complete tool list
    (the metadata probe keeps every tool for this), with JavaScript's UTF-16
    rules (a character outside the BMP is two `_`). Tools of two servers can also
    get the same name (`mcp__a__b__c` from server `a` / `b__c` and server `a__b` / `c`):
    pi hashes the tool of the server that connects second, which the runner cannot
    know. The local checks (a scenario server that pi rejects, which cannot be written or fails pi's own validation, or has a URL that the reader cannot decide exactly (strict: `validate_server_config(exact=True)`; the guard for repo entries keeps its fail-closed meaning); a repo entry that replaces a scenario server; tool names that can collide; a scenario skill whose name collides with a project skill) run before the metadata probe, which starts the stdio servers and calls the HTTP ones (`_check_before_probe`). A scenario with `tool_names` lists that can collide fails before pi starts
    ("possible" collision: a list is an allow-list, hidden tools can change the
    result; the check runs pi's registration loop for every connection order (`pi_registered_tool_names`), hash-suffixed names included, which pi does not check again; `pi_possible_tool_name_collisions`: servers that cannot get a common name are checked apart (a hash name counts as a possible name of a tool only when pi can give it: the plain name is longer than 64 characters, or is shared inside the server, or can be taken by another possible name; `_pi_possible_names` repeats this until no set changes, so 7 servers are not refused only because each tool could have a hash name); a group of more than 6 servers that can share a name is **refused** with `PiToolNameOrderError`, as not all orders can be tried and there is no approximation); for the probed tools of servers
    without a list, `_mcp_tool_definitions` logs a warning (fixed text: server names and a count, never an advertised tool name) and keeps the names.
    Project `.pi/mcp.json` servers stay in the `--tools` selection
    (`mcp__*`); their `codemode`-exposed tools need `codemode` in
    `allowed_builtin_tools` (never added implicitly: it can call other models). `--approve` lets repo `.pi/extensions` run in-process with
    the harness env — the same trust as Claude project hooks; evaluate only
    trusted repos. The prompt is sent on **stdin** (pi reads `@path` argv
    entries as files, even after `--`). A run fails unless pi settles and the
    final assistant message has `stopReason == "stop"`; malformed JSONL also
    fails it. The pi process group is always stopped and reaped (also on
    cancellation — also a second one during cleanup — and when pi exits while a
    child keeps stdout open; exit is detected from `returncode`, not
    `process.wait()`, which can wait for the pipes). On Windows (no process
    groups, no `os.killpg`) the runner puts pi in a
    Windows Job Object (`src/airedale/windows_job.py`, `ctypes`, `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) that holds the whole tree: pi is assigned to it right after the spawn, `TerminateJobObject` stops every process on cleanup (also when pi already exited), and the job handle is closed in a `finally` (so a dead Airedale also kills the tree). Children that pi starts between the spawn and the assignment are not in the job (a few microseconds; pi needs far longer to start its first child). When the job cannot be made or assigned (a warning is logged), the old path runs: `taskkill /PID <pid> /T /F`, then `TerminateProcess` if pi still runs; its limit is that when pi already exited its children are not found. The job calls are tested with a fake Windows API. CI runs the whole suite on Linux (`test (py3.11)` to `test (py3.14)`), on `windows-latest` (`test-windows (py3.13)`) and on `macos-15` (`test-macos (py3.13)`). On macOS this includes `tests/test_codex_binary.py`, which checks the sandbox and the loopback network switch of the pinned Codex binary, but not external DNS. Every job runs on pull requests, in the merge queue and on pushes to `main`. A failed run of any job is a regression, and the PR is not ready to merge (`CONTRIBUTING.md`, "Continuous integration").
    The private agent dir is outside `cwd`, but pi's tools (`bash`, `read`
    with an absolute path) run as the same OS user, and the pi env has
    `PI_CODING_AGENT_DIR`, so a model command can read `models.json` /
    `auth.json`. The other harnesses are at the same level: Claude's `Bash`
    gets `ANTHROPIC_API_KEY` (airedale does not set
    `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`) or can run the `apiKeyHelper`
    command; Codex copies `auth.json` into `cwd` and its read-only sandbox
    allows reads. Only an OS sandbox around tool execution blocks this. So
    trust covers the model's commands too, not only the repo code.
    Pi has no turn limit: the runner counts `turn_start` events and stops the
    pi process group above `max_turns`. `effort` becomes `--thinking` when it
    is a pi thinking level. Codex counts model requests from usage updates and
    interrupts above `max_turns`; the cap requires usage in each response.
    Codex validates and sends the requested effort, which Codex can change when
    the model does not support it.
  - Filesystem paths in the config (`[skills]` entries, workdir local `repo`
    paths, `write.source`) resolve relative to `experiment.toml`'s directory.
    Command-style values (MCP `command`/`args`, gateway `credentials_helper`) are
    left untouched.

### 2.2 `gateway.toml` (optional, separate file)

Maps a provider name to gateway settings. Passed via `--gateway-config PATH`.
When omitted, the standard provider APIs and env-var API keys are used
(`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`).

```toml
[providers.anthropic]
base_url = "https://ai-gateway.example.com"
# A shell command whose stdout yields a bearer token (JWT or raw). Run on demand.
credentials_helper = "mytool auth token --datacenter us1"
# OR a static key from the environment instead of a helper:
# api_key_env = "ANTHROPIC_API_KEY"
headers = { source = "evals", "org-id" = "2", provider = "anthropic" }

[providers.openai]
base_url = "https://ai-gateway.example.com/v1"
credentials_helper = "mytool auth token --datacenter us1"
headers = { source = "evals" }

# Optional, pi harness only: extra pi model definitions (pi models.json
# `models` entries, passed as-is) for a model not in pi's built-in catalog.
# [[providers.openai.pi_models]]
# id = "gpt-next"
# contextWindow = 400000
```

Resolution rules (`gateway.py`):
- If a provider has a `credentials_helper`, run it once (cached for the process),
  trim output, and use it as the bearer token.
- Else if `api_key_env` is set, read that env var.
- Else fall back to the provider SDK default (env var).
- `headers` are static extra headers merged into every request to that provider.
- For Claude, the gateway is wired through Claude Code's env + `apiKeyHelper`
  settings (the SDK runs the helper itself with a TTL). For Codex, through config
  overrides (base URL + headers + bearer). For the judge (direct SDK clients), we
  run the helper ourselves and set `base_url` / `api_key` / `default_headers`.
- For pi, the generated `models.json` changes pi's **built-in** provider of the
  model (`baseUrl`, `headers`, `apiKey`; `authHeader = true` for a helper token
  so it is sent as `Authorization: Bearer`). Pi's built-in catalog supplies the
  model details (API, context window, output limit, cost), so no hardcoded model
  list is needed; `pi_models` covers models outside the catalog (an entry must be made of values that JSON can hold: a TOML date or time, `inf` or `nan` is a `ConfigError` at load). Values are
  escaped (`$$` / `$!`) because pi interpolates `$NAME` and runs `!command`. The
  token is written to that private file, not to the pi env, and the
  `api_key_env` variables of all gateway providers are removed from the pi env
  (the native key variable of the evaluated provider, `ANTHROPIC_API_KEY` or
  `OPENAI_API_KEY`, stays when there is no `base_url`: pi reads it to
  authenticate). The key variable of the other provider is always removed,
  and the one of the evaluated provider too when `models.json` has the
  token (`PiRunner._dropped_provider_key_envs`). The runner fails
  the run when pi reports a provider/model other than the requested one.

---

## 3. Module layout & responsibilities

```
src/airedale/
  __init__.py            __version__
  __main__.py            python -m airedale -> cli.main
  cli.py                 argparse CLI; parses flags, loads config, runs matrix

  types.py               ModelSpec, UsageMetrics, HarnessResult, slugify
  tool_names.py          canonical tool names and per-engine MCP resolution
  config/
    __init__.py          ConfigError; shared TOML helpers
    experiment.py        ExperimentConfig, ScenarioConfig, McpServerConfig, TaskConfig,
                         WorkdirConfig + RestoreStep/RemoveStep/WriteStep (+ load_experiment)
    gateway.py           GatewayConfig, ProviderGatewayConfig (+ load_gateway)

  gateway.py             credential-helper exec + per-provider header/base-url/key resolution (runtime)
  tracing.py             current_trace_headers() via LLMObs.inject_distributed_headers
  observability.py       enable_llmobs(project, *, agentless, integrations_enabled)

  mcp.py                 McpServerSpec (from McpServerConfig); HTTP/stdio rendering for both SDKs;
                         merged_headers (static + trace); managed-server start/health;
                         stops the whole managed-server process group, including after launcher exit,
                         startup failure or cancellation;
                         tools/list metadata catalog; discover_claude_project_mcp_servers (.mcp.json)
  js_json.py             JSON.parse rules for the files pi reads (huge integers are Infinity, NaN is an error)
  pi_mcp_config.py       translation of pi's MCP config loader/validator (MIT, Mario Zechner: pi's notice, no Datadog header)
  whatwg_url.py          reads URLs like JavaScript's URL (for the pi MCP guard; undecidable hosts count as accepted)
  pi_mcp.py              uses it: which scenario servers a repo .pi/mcp.json changes, which servers it adds
  pi_frontmatter.py      reads the YAML frontmatter of pi skills like pi does (core schema, unique keys, tabs exact or refused)
  skills.py              cross-provider skill staging (Claude + Codex) + collision guard;
                         discover_claude_skill_names (project skills allow-list)
  workspace_checks.py    command checks: process cleanup, filtered environment, output tails and private reports
  workdir.py             WorkspaceManager: clone-cache + git-worktree per-run workspaces;
                         restore/remove/write step application; cache-confined teardown

  harness/
    __init__.py          create_runner(model, *, scenario, gateway, cwd) -> AgentRunner;
                         merges scenario + project-discovered MCP servers (scenario wins)
    base.py              AgentRunner protocol; AgentRunResult; AgentToolCall;
                         DecoratorSpanAgentRunner (manual agent/llm/tool spans for Codex + pi)
    claude.py            claude-agent-sdk runner (native LLMObs; skills; MCP; gateway)
    codex.py             openai-codex runner (decorator spans; skills; MCP; gateway)
    pi.py                pi coding-agent runner (`pi --mode json` subprocess; decorator spans;
                         isolated agent dir; skills; MCP; gateway via built-in provider override)
    pi_spans.py          PiSpanRecorder: pi events -> llm/tool/task spans with real times
    pi_llmobs_extension.ts  pi extension (loaded with -e): request times, response
                         details and request messages as `entry_appended` records

  scoring/
    __init__.py
    rubric.py            RubricEvaluator(BaseAsyncEvaluator): per-criterion LLM-as-judge
    deterministic.py     deterministic evaluators: regex, JSON, tool calls, latency, command, Python

  dataset.py             build/sync an LLMObs Dataset from tasks; single-record views
  experiment.py          build & run the matrix; parallelism; ties harness+scoring+dataset together
  progress.py            console/rich progress display
  summary.py             post-run summary table: score, interval, pass, errors, latency, tokens
  score_gate.py          --min-score gate: same rows and rules as summary.py; mean per cell,
                         0 errors, all repetitions counted
```

### Source of truth for the proven implementation

This project is an extraction/generalization of an internal harness. When in
doubt about distributed-tracing, SDK wiring, or usage accounting, consult the
original (do NOT copy hardcoded project names / gateway URLs / credential tools):

- `../apm-libraries-devx-ai/app/evals/llm.py` — `AgentSdkRunner`, MCP specs,
  distributed-trace header injection, native-vs-decorator span strategy, Claude
  & Codex wiring, usage accounting. **This is the canonical reference.**
- `../apm-libraries-devx-ai/app/evals/types.py` — `ModelSpec`, `UsageMetrics`.
- `../apm-libraries-devx-ai/app/evals/harnesses.py` — harness abstraction & system prompt.
- `../apm-libraries-devx-ai/app/evals/judge.py` — `QEvalRubricEvaluator`.
- `../apm-libraries-devx-ai/app/evals/runner.py` — experiment loop, dataset sync,
  managed MCP server, `enable_llmobs`.
- Top-level `evals/` package (in git history of that repo) — `progress.py`,
  `summary.py` patterns worth reusing.

---

## 4. Key type contracts

```python
# types.py
ModelProvider = Literal["anthropic", "openai"]


@dataclass(frozen=True)
class ModelSpec:
    provider: ModelProvider
    name: str  # provider-native model id, e.g. "claude-sonnet-4-6"
    label: str  # original "<provider>/<name>"

    @classmethod
    def parse(cls, value: str) -> "ModelSpec": ...  # rejects non-provider-qualified / unknown providers


@dataclass
class UsageMetrics:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    cache_write_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    reasoning_output_tokens: int = 0
    estimated_cost_usd: float = 0.0

    def add(self, other) -> None: ...
    def to_llmobs_metrics(self) -> dict[str, int | float]: ...
    @classmethod
    def from_anthropic(cls, usage): ...
    @classmethod
    def from_openai(cls, usage): ...
    @classmethod
    def from_claude_sdk(cls, usage, *, total_cost_usd=None): ...
    @classmethod
    def from_codex(cls, usage): ...


@dataclass
class HarnessResult:
    answer: str
    usage: UsageMetrics
    tool_calls: list[dict]  # name, canonical_name, arguments, result, error, metadata
    harness: str  # scenario name
    workspace: dict | None = None  # optional bounded capture

    def to_output_data(self) -> dict: ...  # {"answer", "usage", "tool_calls", "harness"}, plus "workspace" if set


def slugify(value: str) -> str: ...
```

---

## 5. LLMObs reporting contract

- Enable once via `observability.enable_llmobs(project, agentless=..., integrations_enabled=True)`.
  Use `DD_API_KEY` / `DD_APP_KEY` / `DD_SITE` from env. `agentless` defaults to True.
- One `LLMObs.async_experiment(...)` per `(model, scenario, task)` cell, with:
  - `name` = stable, slugified `"<scenario>|<model.label>|<task.id>"` (≤180 chars)
  - `dataset` = a single-record view of the synced dataset
  - `evaluators` has a judge when the task has criteria: `"rubric"` selects
    `RubricEvaluator`; `"decisions"` selects `DecisionsRubricEvaluator` with
    the configured threshold or `0.5`. The task's deterministic evaluators follow the judge.
  - `project_name` = `project`
  - `config` carrying `model_name`, `scenario`, `task` id,
    `mcp_servers` (redacted via `to_safe_dict()`), `gateway_enabled`
  - When the task has criteria, `config` and `tags` include `judge_model`.
  - For Decisions with criteria, `config` and `tags` record `judge_type = "decisions"` and
    `judge_model = "gpt-6-luna"`; `config` also records `decisions_threshold`.
  - `config["evaluators"]` records task checks when configured; the dataset does not store them.
  - A criteria-free task has no judge. The task output has `checks.run_ms` only when a latency check is configured. `checks.commands` records command outcomes after workspace capture and before workspace removal.
  - `runs` = configured runs
- **Prefer native integrations** (`integrations_enabled=True`); only add manual
  spans where a provider has no native integration. Concretely: Claude runs emit
  no synthetic agent/LLM/tool spans (the SDK integration owns them); Codex runs
  are wrapped in `@agent` + `@llm` decorator spans (plus one `tool` span per tool
  call) and annotated with usage, tool definitions, and I/O. Pi runs get the
  `@agent` span, then one `llm` span per model call, one `tool` span per tool
  execution and one `task` span per compaction, sent after the run with the
  times recorded while it ran (`span.start_ns` + `finish(finish_time=...)`).
- The experiment `config` and tags also carry `harness` (`native` / `pi`).
- Always `LLMObs.annotate(metrics=usage.to_llmobs_metrics(), ...)` on the active
  experiment span so token totals are complete even when the harness sees usage
  the integration didn't.
- With workspace capture enabled, the successful output has a `workspace`
  object with its schema version, mode, status, reason, limits, counts and file
  entries. A failed run with entries writes `workspace-run-<time>-<id>.json`
  through the private report helper; it still raises the same runner error.
  Cancellation starts no capture. A capture failure never replaces the run
  outcome. While the task runs, `workspace_capture` span metadata holds only
  mode, status, reason, truncation, counts, `run_failed` and, on failure, the
  report status. It contains no paths or content. Annotation and cleanup errors
  are contained.
- Headers from `tracing.current_trace_headers()` are merged into MCP HTTP headers
  by `McpServerSpec.merged_headers(...)`. Never log bearer tokens; redact headers
  in any LLMObs metadata via `to_safe_dict()`.

---

## 6. Skills staging contract (`skills.py`)

`ScenarioConfig.skills` is a list of skill *directories* (each an Agent-Skills
SKILL.md package), already resolved from the top-level `skills` registry at
config-load time (scenarios reference skills by name). The harness stages them
into each engine's discoverable location:

- **Claude (`claude-agent-sdk`):** make dirs discoverable in the run `cwd`
  (e.g. `<cwd>/.claude/skills/<name>`), set `setting_sources` accordingly (or use
  `add_dirs`/`plugins`), and pass `ClaudeAgentOptions(skills=[names])` to
  allow-list them. The SDK injects the `Skill` tool.
- **Codex (`openai-codex`):** Codex has no per-thread skills argument. Stage dirs
  into a repo-scope location under the run `cwd` (e.g. `<cwd>/.codex/skills/<name>`)
  so Codex discovers them by scope, and enable/approve via the thread `config`
  (`skill_approval`) so the non-interactive run may invoke them.

- **Pi:** nothing is staged. `skills.pi_skill_dirs()` returns the scenario skill
  dirs plus the project skills in `<cwd>/.pi/skills` and `<cwd>/.agents/skills`;
  each is passed with `--skill` (pi runs with `--no-skills`). A scenario/project
  name collision raises, as for the other engines.

All engines consume the same SKILL.md package format, so a single configured
directory is staged for whichever engine the model uses. Keep staging idempotent
and confined to the per-run temp `cwd`.

---

## 7. CLI contract (`cli.py`)

```
airedale CONFIG [options]

  CONFIG                   experiment TOML (required positional argument)
  --gateway-config PATH    gateway TOML; omit to use provider default APIs
  --model M                run only these models (repeatable / comma-separated)
  --scenario S             run only these scenarios (repeatable / comma-separated)
  --task T                 run only these task ids (repeatable / comma-separated)
  --runs N                 override runs per cell
  --judge-model M          override rubric judge model; rejected for Decisions
  --jobs N                 total cells run concurrently across the matrix (default 1)
  --dry-run                print the matrix and exit
  --no-progress            disable the live progress display
  --agentless / --no-agentless   LLMObs submission mode (default agentless)
  --fail-fast              stop on the first task/evaluator error
  --run-timeout SECONDS    wall-clock limit for each agent run; overrides timeout_seconds
  --min-score X            fail when a cell mean is below X (0 to 1)
```

`--jobs` is the single concurrency knob: a global semaphore bounds how many
cells run at once, and each cell runs its `runs` repetitions sequentially, so
`--jobs` equals the maximum number of in-flight agent runs.

| Exit code | Meaning |
|---|---|
| `0` | Success; with `--min-score`, all cell means meet the threshold and no score is missing. |
| `1` | Runtime error, including the first error with `--fail-fast`. |
| `2` | Configuration error, Python evaluator import failure, or invalid flag value. |
| `3` | The score gate failed. |
| `130` | The run was interrupted, including during cleanup. |

The score gate uses the same rows and rules as the summary table. A run's score is the lowest scored evaluator value; a run passes when all scored evaluators pass. Report-only checks do not affect these results. The gate checks each
cell's mean over all repetitions. An error row, summary warning, fewer rows than
repetitions, or no cell fails the gate. A dry run skips the gate.

The Python-level SIGINT handler records the request on all platforms. It stops
new cells from starting. A recorded request gives exit `130`, including when a
cell finishes before cancellation, during cleanup, or when an error follows.
A force-quit stays a force-quit. Cell tasks are cancelled and awaited before
workspaces and managed servers close. A cell that ignores cancellation gets a
second cancel after 30 seconds; after another 30 seconds the cleanup continues
with a warning. This bounds the cell wait, not CLI exit: `asyncio.run()` waits
for a cell that ignores every cancellation. A second Ctrl+C can force-quit.

---

## 8. Development workflow

See [`CONTRIBUTING.md`](./CONTRIBUTING.md) for contribution details not repeated
here, including:

- the contribution process (open an issue before new features/behavior changes);
- **dependency management** (minimal-dependencies policy; `==`-pinning non-dev
  dependencies unless a commented exception applies);
- licensing of code copied from other repositories (origin-specific files with
  the source's header, `Apache-2.0`-compatible licenses only);
- PR conventions — conventional-commit PR titles, the why/what PR body, and
  issue-linking footers (`Fixes:`, `Depends-On:`);
- the CI jobs and how to run the same checks locally;
- regenerating [`LICENSE-3rdparty.csv`](./LICENSE-3rdparty.csv) when the
  dependency closure drifts;
- getting a PR reviewed.

- **Python:** ≥ 3.11, < 3.15. Use `uv` for envs (`uv sync`, `uv run ...`).
- **Lint/format:** `uv run ruff check .` and `uv run ruff format .` (line length 120).
- **Tests:** `uv run pytest`. Unit tests MUST run fully offline — no network, no
  real provider/LLMObs calls. Mock SDK clients and `LLMObs`. Cover: config TOML
  parsing & validation, gateway resolution, MCP spec rendering (Claude config &
  Codex overrides), `ModelSpec`/`UsageMetrics`, judge JSON parsing, skill staging.
  Tests that compare airedale with pi use the answers recorded in
  `tests/fixtures/pi_reference/` (live check when pi is installed; see `CONTRIBUTING.md`).
- **Type hints:** everywhere; `from __future__ import annotations` at the top of
  every module. Prefer dataclasses for value objects.
- **License headers:** every source file should begin with the Apache-2.0
  license line, and — when the author/submitter is a Datadog employee — the
  Datadog copyright line as well. When creating such a new file (`*.py`,
  `*.yml`/`*.yaml`, etc.), start it with the header block (after an optional
  `#!` shebang / encoding line) using a `#`-comment prefix:
  ```
  # Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
  #
  # This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright <year>-present Datadog, Inc.
  ```
  `<year>` is the 4-digit year the file was introduced. Files created or heavily
  modified by third-party (non-Datadog) authors need not carry the Datadog
  copyright line — the Apache-2.0 license line alone is sufficient. Files copied
  from another project (under an `Apache-2.0`-compatible license) must **retain**
  their original copyright/license header and a reference to their source, and
  must not have the Datadog copyright line prepended.
- **Tool records:** pi writes the name of a tool call in its start and its end record (same tool call object in `agent-loop.js` and `nested-tool-calls.js`, 1.4.0 and 1.5.0). An end record whose id is open but whose `toolName` is not the name of any open call with that id is malformed (the run fails; the span recorder does not give it the result). Names are compared **as pi wrote them** (an empty name is shown as `unknown`, but it is not the tool called `unknown`). Parallel calls that share an id keep failing with their own message. The same holds between a `toolCall` block of the assistant message and the execution with its id (`agent-loop.js` takes both from the same block): another name fails the run and the result is not given to that call.
- **Pi checks before managed servers:** `run_experiments` calls `check_scenario_for_pi` for each selected `pi` scenario before LLMObs, the dataset and `managed_servers(...)` start (scenario server names, how they are written for pi, possible tool name collisions, scenario skill directories). A refused scenario raises `ConfigError` (CLI exit code `2`); `PiRunner.check_scenario` keeps `ValueError`. The call is after the `--dry-run` return, because the check reads the scenario skill directories: a dry run does not check pi scenarios. The checks that need the repo of a run stay in the run (`_check_before_probe`).
- **Codex effort check before the matrix:** `run_experiments` calls `check_cell_for_codex` for each `(model, scenario)` pair of the matrix, before the `--dry-run` return, LLMObs, the dataset and `managed_servers(...)`. Only the pairs that `runner_engine` gives to Codex are checked. An unsupported `effort`, or a sandbox that `codex_sandbox_plan` refuses (for a `ScenarioConfig` built in code: the config loader already checks it), raises `ConfigError` (CLI exit code `2`). `create_runner` and the check select the engine only with `runner_engine`. `CodexRunner._check_before_probe` keeps the same check in each run, for code that builds a `CodexRunner` directly.
- **`allowed_builtin_tools` for pi:** the entries are joined into `--tools`, which pi splits at `,`, trims (JavaScript `trim()`: more whitespace than Python's `strip()`, for example U+FEFF), reads `*` as a pattern and a leading `+`/`-` as a change to its defaults. Instead of copying these rules, an entry must match `[A-Za-z0-9_][A-Za-z0-9_.-]*`; any other entry raises `ValueError` before any probe and before any managed server (`check_scenario`, `_check_before_probe`, `_run_agent`).
- **Boundary of a pi run:** project configuration (repo `.pi/extensions` and the tools they register, `.pi/mcp.json`, `.pi/skills`, `.agents/skills`, `.pi/settings.json`) is part of the experiment and is **not filtered** (no tool allow-list by source); isolation is only from **user** configuration: `PI_CODING_AGENT_DIR` is a private temp directory (settings `{}`, generated `models.json` and `mcp.json`, system prompt, a copy of `auth.json` when needed), and the command has `--no-session --no-skills --no-prompt-templates --no-themes --no-context-files`. `tests/test_pi_isolation.py` starts the installed pi in RPC mode in a fake home with user-level extensions, skills, prompts and an MCP server, and checks that no user extension command, skill name, prompt template name, extension marker file or MCP marker file shows up (and that the project ones do, and that a pi started without the isolation does load the user ones). It does **not** observe settings, themes, packages, `auth.json` or the content of context files; context-file exclusion is checked only through the `--no-context-files` flag. If a new pi release makes pi load a user-level extension, skill, prompt template or MCP server from outside the agent directory, that test must fail: fix it by failing closed, not by filtering project tools. A new kind of user-level source (settings, themes, packages, auth, context-file content) is not observed: add a fixture and an observation for it when pi gains one.
- **`autoEnableCodemode` in a repo `.pi/mcp.json`:** with scenario MCP servers, Airedale writes `autoEnableCodemode: false` to the global `mcp.json`; pi lets a project value replace it. When the repo file sets `true`, the run goes on (project configuration is part of the experiment), one warning is logged before pi starts (`repository .pi/mcp.json sets autoEnableCodemode=true: pi enables codemode for this run, so the agent can call other models; results may differ from runs without it`) and the `agent` span metadata has `project_auto_enable_codemode: true`. Without scenario servers nothing is set by Airedale, so there is no change and no warning.
- **Stderr of a probed stdio server:** `_StderrTail` (`mcp.py`) gives the server a pipe and keeps the last 16 KiB. One reader thread is the only code that closes the read end. It stops at the end of the file or 1 second after `finish()` (an awaitable that never blocks the event loop), because a child of the server can keep the write end open (POSIX: the SDK kills the process tree only when the server does not exit; Windows: no Job Object when it cannot be made). After that, a child that still writes to stderr gets `EPIPE`.
- **Log records of the MCP SDK:** the SDK logs data that an MCP server sent (a stdout line that is not JSON, with a traceback; the parameters of a request it does not support, on the *root* logger). `airedale.mcp` wraps the log record factory (`safe_log.ensure_mcp_log_guard`, called at import and before every use of the SDK: probe, managed server start and readiness, HTTP transport; it wraps again a factory that the application set later) so that every record made by the SDK is rewritten to `MCP SDK <level> at <module>:<line> (details hidden)` (no args, exception or stack; level and logger name kept). SDK records are recognized by the logger name (`mcp`, `mcp.*`) or by the code origin of the loaded `mcp` modules (directories of `__file__`, and the `co_filename` of the functions that they **define**: a function is defined by a module when its `__globals__` is the dictionary of the module, after `inspect.unwrap`; imported definitions of `contextlib`, `sse_starlette`, `pydantic` and so on are not SDK code; a bytecode-only copy keeps the build path in `record.pathname`). An ambiguous file name (`<string>`, `<stdin>` and other `<...>` names, or an empty one; also the name of the `dataclasses` methods of the SDK) is **never** decided by the name, whatever the `mcp` modules define (`classify` answers `unknown` for every one of them; SDK code can run `exec` at run time under a name that no module has used yet): the factory finds the frame that `Logger.findCaller` picks (same loop, the `stacklevel` of `Logger._log`) and takes the `__name__` of its globals (`mcp` or `mcp.*`: SDK); a frame with the same file, line and function name but another origin, or any step that fails, gives `unknown` and the record is hidden. The factory keeps this evidence by the **identity** of the record (`id` plus a weak reference, never the hash or `==` of a record); the filter (layer 2) keeps a record with an ambiguous name only when it finds that evidence, and never looks at the current stack (the thread that handles a record can run any code). **The origins are collected again from a snapshot, not a count:** `_mcp_snapshot()` has the identity and the import state (`spec._initializing`) of every `mcp` module. While a module is importing, the collection is incomplete: an unknown path is `unknown` (hidden unless the factory found app evidence) and is never cached. A cached "not the SDK" answer is trusted only while cheap triggers say that nothing changed: no `mcp` import has started (a finder at the start of `sys.meta_path` notes the name; the importer calls it **before** the module is in `sys.modules`, so the name stays *unresolved* until the module is in a snapshot or its import lock is gone, also when the snapshot is the same as the last one), `len(sys.modules)` is the same, and every module of the last snapshot is the same object. A full snapshot costs about 200 µs, so it is not made for each record. The guard never waits for an import or for its own lock (it answers `unknown`) and never logs while it holds the lock. The watcher names are copied, recorded in `_unresolved` and only then forgotten by the watcher (`pending()` then `commit()`), so an interrupted collection loses no import notice; a failed collection makes `_complete` false (`_decide` answers `unknown`), and no cached "not the SDK" answer is trusted until another collection ends. On a free-threaded build (`sys._is_gil_enabled()` is false) a cached negative answer is not trusted without the lock (a reader has no guarantee to see the writes of a collection): `classify` goes through `_decide`, which takes the lock without waiting and answers `unknown` when it is busy. A cached "not the SDK" answer is also tied to one generation: `_McpOrigins._sequence` is odd while a collection runs and grows when it ends; `classify` reads it first, reads the answer, checks staleness, and reads it again, so an answer read before or during a collection is never used (it answers `unknown` while the sequence is odd, or goes to `_decide`, which takes the lock without waiting). A filter on the `mcp` or root logger is not enough: it does not run for the records that child loggers pass up. So there are **two layers**: (1) the record factory is wrapped, and wrapped again when the current factory is not one of the guards made in `safe_log` (checked by object identity, not by an attribute: `functools.wraps` copies attributes); (2) a logger filter on the root logger and on every `mcp` / `mcp.*` logger rewrites the same records when they are handled, whatever factory made them (a factory set from another thread during a probe cannot remove it). **Accepted limit (threat model):** code in the Airedale process that copies the raw message into its own field inside its own record factory is not covered; in-process code is trusted, as it can read the data directly. The same goes for SDK loggers that in-process code replaces or creates during a probe: the SDK makes its loggers when its modules are imported, and the filter is put on every existing logger (some SDK loggers are not called `mcp.*`: `client`, `client.stdio.win32`, `server`) before each use of the SDK. `ensure_mcp_log_guard` imports every client-side SDK submodule once first (`mcp.client`, `mcp.shared`, `mcp.types`, and `mcp.os` for this platform; `__main__` modules and modules that fail to import are skipped), so that loggers of lazily imported modules (for example `mcp.client.auth.utils`) exist before the filters are put on them. SDK **server-side** modules (`mcp.server`, `mcp.cli`) that other code imports later are not covered; Airedale does not use them. The guard protects against MCP-server data in logs, not against other code of the process. `tests/test_mcp_log_guard.py` uses a real stdio server.
- **Gateway keys need a `base_url`:** `load_gateway` raises `ConfigError` when a provider sets `headers`, `credentials_helper` or an `api_key_env` other than the provider's own variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`) without `base_url`. They apply only to a gateway; ignored, pi would fall back to the operator's own credentials. All harnesses (it is config load).
- **Credentials helper output:** `_run_credentials_helper` (`gateway.py`) captures bytes, decodes `stdout` with strict `utf-8-sig` in the calling thread (one optional BOM), changes CRLF and then a lone CR to LF (what `text=True` did), and never reads `stderr`. Invalid UTF-8 gives the fixed `RuntimeError` `Credentials helper output is not valid UTF-8 (UnicodeDecodeError)...`, with no retry. Do not add `text=True`, `encoding` or `errors` to that `subprocess.run`: on Windows `communicate()` decodes in a reader thread, with the locale code page, and a decode error there becomes a thread traceback and `stdout=None`. `tests/test_gateway.py` (`TestCredentialsHelperDecode`) has real helpers for this.
- **`$` in `models.json`:** pi 1.4.0 and 1.5.0 expand `$NAME`, `${NAME}` and a leading `!` in the API key and the header values of `models.json` (and in `mcp.json` values), and the airedale writer escapes them (`pi_literal`: `$$`, `$!`). They do **not** expand `baseUrl` (checked with `ModelRuntime`, recorded as the `base_url` reference), so a gateway `base_url` is written raw: an escape there would change the URL. Re-check on a new pi release.
- **Cost totals:** each pi cost must be finite, and so must the **sum** of the costs of the run (two times the largest float is infinity): a record that makes the total non-finite is damaged usage, is not added, and fails the run.
- **Collector load failure:** `_run_process` decides if pi failed to load the collector extension from the raw stderr tail, and returns that raw tail only to the caller (`_run_agent`), which never shows it.
- **Raw values of a failed run (option S):** nothing that pi, a provider, a gateway, an extension or the model wrote about the run reaches an error message, a log line, a span tag, span metadata or a result. Errors are fixed texts (`pi exited with status N for <model>`, `provider error (stopReason=error)`, `pi retries failed (...)`, `compaction failed`, `pi ran another model than <model>`). Values pi reports about a response are reported only when they are known: `responseModel` only when it is the configured model, `api`, `thinkingLevel` and `stopReason` only from the enums of pi-ai (`PI_KNOWN_APIS`, `PI_KNOWN_THINKING_LEVELS`, `PI_KNOWN_STOP_REASONS` in `pi_spans.py`), the model and provider of a call only when they are the configured ones; anything else is `<other>`, and `responseId` is never reported. The raw values (the stderr tail; for **every** assistant message `stopReason`, `errorMessage`, `provider`, `model`, `responseModel`, `responseId`, `api`, `thinkingLevel`; `auto_retry_end.finalError`; a compaction `errorMessage`; the request id of the collector extension; the stderr of an attempt without the collector) go to **one file per failed run**, `pi-run-<time>-<id>.log`, mode `0600`, in the output directory (`$AIREDALE_OUTPUT_DIR`, else `airedale-<uid>` in the system temporary directory, which must be a private directory of the user). They are collected by the event collector when the records arrive (`_note_assistant_message`), with or without telemetry and whichever error the run ends with, each cut at 20,000 characters; the span recorder only adds the request ids, which never appear in span metadata. The file is not deleted after the run, is written only for a run that failed and has something raw to say, and the error names it. The directory (configured or default) is created 0700, then **opened** with `O_DIRECTORY|O_NOFOLLOW`; its owner and mode are checked with `fstat` on that descriptor (a directory of the user, closed to group and others; a link or a `0755`/`0777` directory is refused), and the file is created through the descriptor (`dir_fd`, `O_CREAT|O_EXCL|O_NOFOLLOW`, `0600`), so a swap of the directory for a link after the check changes nothing. Where `os.open` has no `dir_fd` (Windows) no file is written and a fixed warning is logged. Any `Exception` while writing (an unknown `~user` in the path, a refused directory) is logged as that fixed warning and the run error stays. The stderr redaction code (known-secret inventory, cut-window matching) does not exist any more: a new error text must not copy a raw value. Do not log `str(error)` of pi data or `stderr` anywhere.
- **Claude failed runs:** raw text of the Claude CLI and of the provider (CLI stderr, `api_retry` and `result_error` texts) is not in an Airedale log line. A failed run (an exception, or an error `ResultMessage` that `run` raises later) logs one fixed line, `Claude Agent SDK eval run failed (<type> at <file>:<line>); raw diagnostics in the private file <path>` (`exception_summary()`: no `str(exc)`, no `exc_info`), and writes the diagnostics (when there are some) and the error itself (type, message, traceback and cause chain: a connection or reader failure can come before any stderr or result) to `claude-run-<time>-<id>.log` through `airedale.private_report.open_private_report` (mode 0600, the same rules as the pi report; no file on Windows, where the line says that no file was written). The log guard (`safe_log`) also rewrites every record of a logger called `claude_agent_sdk` or `claude_agent_sdk.*` to `Claude Agent SDK <level> at <module>:<line> (details hidden)` (the SDK logs the error that stops its reader, and the first 200 characters of CLI stdout lines that are not JSON); `ClaudeRunner._run_claude` calls `ensure_mcp_log_guard()` before each run. **Safe progress text**: the progress and console line of an error `ResultMessage` is `<model>: Claude error result - subtype=<s>; api_error_status=<n>; stop_reason=<s>; turns=<n>; errors=<n>; permission_denials=<n>; deferred_tool_use=yes`, and the line of an `api_retry` message is `<model>: api_retry status=<n> error=<s> attempt=<n>/<n> retry_delay_ms=<n>` (`_claude_result_error_progress` and `_claude_api_retry_progress` in `harness/claude.py`; a field with no value is not in the line). The fields after the model label have only values from fixed lists, small integers and counts (never the text of `errors`, or the content of `permission_denials` and `deferred_tool_use`); any other value shows as `<other>`. So these generated fields are ASCII only and have no rich markup. This does not apply to the configured model label: Airedale does not change or check it. Other progress lines (the description and summary of a nested agent, tool inputs) can still show raw text. **Raw outputs**: the raised error in the process (`run_result.error`; the `ddtrace` experiment does not get it, see the next item), and the native ddtrace Claude spans (child spans, see the next item). `tests/test_harness_claude.py` asserts each of these outputs.
- **Codex failed runs:** raw text of Codex, of the provider and of a gateway (SDK error messages, the stderr tail in `TransportClosedError`, the error of a turn, the errors that `read_codex_turn` keeps after the cap, the MCP probe stderr tails) never goes to a raised error, a log line or a tag of the `llm` / `agent` span. One `try` in `CodexRunner._run_agent` covers the `AsyncCodex` block. A failed run with a raw value writes `codex-run-<time>-<id>.log` through `open_private_report`, logs one line `Codex eval run failed: <error>`, and raises (after the `try`, not in the handler) a `RuntimeError` with a fixed text: the step (`codex could not start`, `codex could not create the thread`, `codex could not start the turn`, `codex turn stream failed`, `codex turn failed with status failed`, `codex could not stop`), the `exception_summary()` text, and `; raw diagnostics in the private file <path>` or `; no private file was written`. A failed turn, an SDK stream error or a cleanup failure is returned with the partial transcript and `AgentRunResult.error`, so the spans keep the transcript. An unexpected stream-processing failure raises before transcript annotation. A cancellation leaves as the same object through `safe_error` (its raw chain is cut); when an SDK error and a cancellation meet, the report is written and the cancellation wins if `Task.cancelling()` increased during the Codex block. A failed interrupt logs `Codex interrupt failed (<type> at <file>:<line>)`. `tests/test_harness_codex.py`, `tests/test_harness_span_shape.py` and `tests/test_experiment_errors.py` assert each output.
- **Errors that reach ddtrace:** `ddtrace` copies `str(error)` of a failed task or judge to 6 places: the retry summary log line (only when retries are on; Airedale uses `max_retries=0`), the tags of the experiment span (`error.message`, `error.stack`, `error.type`), the row error, the evaluator error, the failed-status text, and the `--fail-fast` error that `cli.py` prints. So `experiment_task` (`experiment.py`) and `RubricEvaluator.evaluate` (`scoring/rubric.py`) catch `BaseException`. An ordinary `Exception` becomes `ExperimentTaskError` or `RubricJudgeError` with only the `exception_summary()` text (`<Type> at <file>:<line>`); the other cases are below. The new error is raised **outside** the `except` block (not `from None`), so it has no `__cause__` and no `__context__`, with the frames of the original error (`error.stack` keeps them). A cancellation is not swallowed or wrapped: `safe_error` (`safe_log.py`) keeps the same `CancelledError` (type and message, anyio reads it) and cuts its raw `__cause__`, `__notes__` and non-cancel `__context__`, and a mixed `BaseExceptionGroup` (an ordinary error and a cancellation) is rebuilt with the same shape and the safe text, so its cancellation leaves stay. The message text of a cancellation error is not covered (only code writes it). A group that is not an `Exception` stays so: a custom `BaseExceptionGroup` subclass with only `Exception` leaves is rebuilt as an internal `_SafeGroup` (`BaseExceptionGroup(...)` alone would make it an `ExceptionGroup`, which ddtrace retries). `safe_error` and `exception_summary` use loops, not recursion: the summary walks each group at most once, takes its first 8 leaf names, skips cycles, and treats a failed custom `exceptions` property as a leaf. The guards call `safe_error` outside the `except` block, so a failure of the helper cannot attach the raw error as `__context__`. The retry behavior and `--fail-fast` do not change. `RunTimeoutError` has fixed numeric text, is not wrapped, and has error type `airedale.experiment.RunTimeoutError`; runner child spans can still record a cleanup error. **What LLM Obs loses:** the text of the error (the safe fixed texts too) and the original type name (the `error.type` of a task with an ordinary `Exception` is now `airedale.experiment.ExperimentTaskError`, with the module, because ddtrace writes `<module>.<name>` for span errors; the evaluator error of a judge with an ordinary `Exception` has `RubricJudgeError`, with no module, because ddtrace writes `type(exc).__name__` there; the task span of a mixed group has `builtins.BaseExceptionGroup`, of a custom group of ordinary exceptions `airedale.safe_log._SafeGroup`, and of a plain cancellation `asyncio.exceptions.CancelledError`); it keeps the frames and the place. The raw text is in the private reports (`pi-run-*.log`, `claude-run-*.log`, `codex-run-*.log`) and, for Claude, in the error that the runner raises in the process. **Not covered:** child spans that are made by their own code before `experiment_task` sees the error (the native ddtrace Claude spans) still record the raw error. `DecisionsRubricEvaluator` is not guarded: it already raises a fixed text outside the handler. `tests/test_experiment_errors.py` and `tests/test_harness_claude.py` run the real ddtrace retry (`ddtrace_experiment` in `tests/conftest.py`); do not set `Experiment._retries` by hand.
- **Secrets:** never commit tokens; never log bearer tokens; redact headers in
  LLMObs metadata. A project `.pi/mcp.json` server is reported with `args` values as `<redacted>` and `env` values as `<set>` (variable names only; scenario servers too), the URL as scheme, host and port, and the `command` always as `<redacted>` (no rule that recognizes a safe executable path has held: URLs with other separators, backslashes and control characters all bypassed one; a scenario command is the user's own config and is reported as written). Never copy a raw URL, header, environment or config value, or a raw line of the output of pi, into an error, a log or a span: name the server, the field and the reason (a URL can hold a credential in its user info or query).

### Version control — jj (Jujutsu), never git

This repo uses **jj**. Never run `git` mutating commands. Commit each substantial
unit separately with a **conventional-commit** subject (`feat(scope): ...`,
`fix(...)`, `docs:`, `test:`, `chore:`), a blank line, then a body explaining the
*what* and *why* wrapped at 72 columns. Subject ≤ 72 chars, imperative mood, not
capitalized, no trailing period, code/paths in backticks. Use `jj commit -m` /
`jj describe -m` + `jj new`.

---

## 9. Conventions & invariants

- `<provider>/<model>` is the only accepted model format; reject others early.
- A scenario name, task id, and model label uniquely identify an experiment cell.
- Keep Datadog-specific defaults OUT of code: project name, gateway URLs, and
  credential commands all come from config. There are no hardcoded internal URLs.
- Distributed tracing only applies to HTTP MCP transports; stdio servers can't
  receive per-request trace headers (document this where relevant).
- Fail loudly when an SDK completes without reporting token usage (a silent zero
  means broken accounting).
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
