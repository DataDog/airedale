# Environment policy for agent subprocesses

## 1. Problem statement

### Current behavior

Airedale needs Datadog credentials for LLM Observability (`DD_API_KEY` and `DD_APP_KEY` are "required always", `README.md:137-138`). Under the Claude and Codex harnesses, the agent CLI gets these credentials too. The CLI also gets the credentials of the provider that the run does not use, and every other variable of the operator.

All line numbers are on `main` at `025265f`, read on 2026-12-07. The SDK versions are the pins in `pyproject.toml:25-27` (`claude-agent-sdk==0.2.189`, `openai-codex==0.172.0`, `mcp==1.30.0`).

- **Claude (observed).** `src/airedale/harness/claude.py:291` passes `env=self._gateway_env()`. That dict holds only gateway variables (`claude.py:316-326`). The SDK starts the CLI with `{**os.environ (without CLAUDECODE), **options.env, SDK values}` (`subprocess_cli.py:764-835` in the pinned [claude-agent-sdk transport](https://github.com/anthropics/claude-agent-sdk-python/blob/v0.2.189/src/claude_agent_sdk/_internal/transport/subprocess_cli.py)). There is no option to replace the environment.
- **Codex (observed).** `src/airedale/harness/codex.py:374` starts from `dict(os.environ)`, and `codex.py:313` passes it as `CodexConfig(env=...)`. The SDK copies `os.environ` again and updates it with that dict (`client.py:258-261` in the pinned [openai-codex client](https://github.com/openai/codex/blob/rust-v0.172.0/sdk/python/src/openai_codex/client.py)). So a name that Airedale removes from the dict still reaches the CLI. [DataDog/airedale#32](https://github.com/DataDog/airedale/issues/32) reproduces this for both SDKs.
- **Pi (observed, partly fixed by [DataDog/airedale#52](https://github.com/DataDog/airedale/pull/52)).** `src/airedale/harness/pi.py:778-793` builds a replacement environment. It removes names with the prefixes `DD_`, `DATADOG_` and `_DD_` (`pi.py:223`, case ignored, `pi.py:1108-1111`), the parent pi session names (`pi.py:207-219`), gateway `api_key_env` names, and the provider keys `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` that the run does not use (`pi.py:204`, `pi.py:743-770`). Other credential names, such as `ANTHROPIC_AUTH_TOKEN`, still reach pi. The exception list `PI_DATADOG_ENV_ALLOWLIST` is empty (`pi.py:227`). A scenario cannot change any of this.
- **Shell tools (observed for Codex, inferred for Claude and pi).** Codex shell commands inherit the Codex process environment: the default `shell_environment_policy` is `inherit = All` with no default excludes (`codex-rs/config/src/shell_environment_policy.rs:135-136` at `rust-v0.172.0`). The pi docstring states that pi's `bash` tool inherits the pi environment (`pi.py:64-66`). For Claude `Bash`, inheritance from the CLI is inferred (Claude Code is closed source).
- **MCP servers.** The tool-list probe of a scenario stdio server gets only the MCP SDK default names and the server `env` (`src/airedale/mcp.py:816`; `mcp/client/stdio/__init__.py:127` in `mcp` 1.30.0). The managed HTTP MCP server start copies the full `os.environ` (`mcp.py:947-953`). Stdio servers that the agent CLI starts get what the CLI gives them (see the boundary table in section 2).
- **Schema (observed).** The only `env` field is `McpServerConfig.env` (`src/airedale/config/experiment.py:55-60`). `_SCENARIO_KEYS` and `_DEFAULTS_KEYS` (`experiment.py:254-276`) have no scenario environment field.
- **Documentation mismatch (observed).** `README.md:452-453` and the `pi.py:63-64` docstring call the pi filter "an allowlist". The code is a prefix denylist with an empty list of exceptions.

### Impact

- **Security.** The evaluated agent, its tools and repo code that it runs hold the Datadog API and application keys and the other provider's credentials. A tool output that shows them goes to LLM Observability, because tool results are span data ([DataDog/airedale#32](https://github.com/DataDog/airedale/issues/32)).
- **Auth confusion.** An inherited credential can replace the credential that the run should use. Claude Code gives `ANTHROPIC_AUTH_TOKEN` precedence over other credentials ([Claude Code authentication](https://code.claude.com/docs/en/authentication), web evidence, 2026-12-07), so an operator token can replace the gateway credential of a Claude run.
- **Evaluation isolation.** Proxy, locale and tool settings of the operator change results. The same experiment can give different results on two machines or in CI.
- **False sense of control.** A user who removes a name from the dict of `_codex_env()` gets no filter and no error.

### Goals

1. All three harnesses (pi, Claude, Codex) remove Datadog variables, the credentials of the provider that the run does not use, and gateway key variables from the agent environment by default. The runner adds the provider, gateway and harness values that the run needs after the filter. Pi keeps its current protections, with the small differences in the Pi section.
2. A scenario controls the agent environment with `[defaults.env]` and `[scenarios.<name>.env]`.
3. Claude and Codex get a real replacement environment on POSIX and Windows, without a change to the `os.environ` of the Airedale process.
4. Tests prove each covered boundary with fake marker variables. Diagnostics and metadata record variable names only, never values.
5. The README documents the schema and describes the pi filter correctly.

### Exclusions

- An OS sandbox, container or tool guard. That is [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41). Without it, the model's commands can still read files of the same OS user (for example the copied `auth.json` or `models.json`), as `AGENTS.md` already states.
- Airedale's own subprocesses that need the operator environment: the gateway credentials helper (`src/airedale/gateway.py:62`), git (`src/airedale/workdir.py:234`, `:251`), skill and config helpers.
- The managed HTTP MCP server start and the MCP tool-list probe. Section 2 gives the reasons.
- Making Windows a supported platform. Windows stays "not supported yet" (`README.md:103`). The Windows code is tested by the non-required `test-windows (py3.13)` job, as the pi Windows code is today.

## 2. Proposed solution

### Overview

One pure resolver computes the agent environment for each run from the parent environment, the scenario policy and the values that the runner must set. Pi gets the result as its replacement environment, as today. Claude and Codex cannot get a replacement environment through their SDKs. So the runner gives the SDK a small Airedale launcher as the CLI executable. The SDK starts the launcher with its merged environment. The launcher removes the names that the resolver removed, then starts the real CLI. Shell tools and stdio MCP servers inherit from the CLI, so the same filter covers them.

```mermaid
flowchart LR
  subgraph airedale["Airedale process: full operator environment, never changed"]
    policy["scenario env policy"] --> resolver["resolver: one run, one engine"]
    parent[("os.environ")] --> resolver
    injected["runner values: gateway, CODEX_HOME, PI_*"] --> resolver
  end
  resolver -->|"replacement environment"| pi["pi process"]
  resolver -->|"values to set + launch spec"| sdk["Claude or Codex SDK: merges over os.environ"]
  sdk --> launcher["airedale-env-launcher"]
  launcher -->|"filtered environment"| cli["claude or codex CLI"]
  pi --> pitools["bash tool, stdio MCP servers, repo extensions"]
  cli --> clitools["shell tools, stdio MCP servers"]
  airedale -.->|"not filtered: full environment"| managed["managed HTTP MCP server"]
  airedale -.->|"not changed: MCP SDK default names"| probe["MCP tool-list probe"]
  airedale -.->|"not filtered"| own["credentials helper, git"]
```

### Scenario schema

`env` is a new table in `[defaults]` and in each `[scenarios.<name>]`.

```toml
[defaults.env]
inherit = "minimal"                   # "all" (default) | "minimal" | "none"
allow   = ["HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE"]
deny    = ["AWS_*"]
set     = { TZ = "UTC" }

[scenarios.strict.env]                # replaces [defaults.env] entirely
inherit = "none"
allow   = ["PATH", "HOME"]
```

| Key | Type | Meaning |
|-----|------|---------|
| `inherit` | string | Which parent variables the agent gets before `allow` and `deny`. `"all"`: every variable that the rules below do not remove. `"minimal"`: the names of the minimal list. `"none"`: no variable. Default `"all"`. |
| `allow` | list of strings | More names to inherit (useful with `minimal` and `none`, and to pass a protected name). An entry is an exact name or a prefix that ends with one `*` (for example `LC_*`). Only an exact name can pass a protected name. |
| `deny` | list of strings | Names never to inherit. Same entry form as `allow`. `deny` wins over `allow`. |
| `set` | table of strings | Literal values to add after the filter. A `set` value replaces a parent variable with the same name. Never expanded (`$NAME` stays as written). |

Each rule below has its reason next to it.

- **Default `inherit = "all"`.** The CLIs and their tools often need operator settings: proxies and CA bundles to reach the provider API, language toolchains on `PATH`. Removing them by default would break existing Claude and Codex experiments with network errors that are hard to explain. The protected names are removed in every mode, so the security goal holds without this breakage. Pi has the same default behavior today (`pi.py:778-793`). The isolation goal is met by an opt-in `inherit = "minimal"` and by the `passed` names of each run, which show what differs between two machines.
- **The scenario table replaces `[defaults.env]` entirely.** Every other defaultable field works this way (`AGENTS.md` section 2.1, "lists/tables are never merged"). A merge rule only for `env` would be a new rule to learn.
- **Entries match names without case on every platform.** One config file runs on POSIX and Windows. Windows names have no case. Codex compares its shell patterns without case, and pi ignores case for the Datadog prefixes (`pi.py:1108-1111`). On POSIX, `http_proxy` and `HTTP_PROXY` then match the same entry, which is what a user expects. This rule is for matching only. Which variables are "the same variable" follows the platform (see the next subsection).
- **Only exact names and one trailing `*`.** Prefixes cover the real cases (`DD_*`, `AWS_*`, `LC_*`). Full globs or regular expressions add rules that the README must explain, and the resolver and the launcher must apply the same way.
- **`deny` wins over `allow`.** The safe direction fails closed. A user who wants all of `AWS_*` except one name lists the names to deny, or uses `inherit = "minimal"` with an exact `allow`.
- **No expansion in `set`.** `allow` already passes an inherited value. MCP `env` values are not expanded either (`README.md:473-475`), so the two tables behave the same.

Validation raises `ConfigError` (CLI exit code `2`) at load time for:

- an unknown key in `env`, an `inherit` value that is not in the list, or a value of the wrong type;
- an entry that is empty, holds `=` or a NUL character, or holds `*` anywhere but at the end;
- an `allow` prefix that starts with a protected prefix (for example `DD_*`), because it can never match: patterns do not pass protected names;
- the same entry in `allow` and `deny` (compared without case);
- a `set` name that is not valid (rules above, and no `*`), two `set` names that differ only in case, or a NUL character in a `set` value;
- a `set` name (compared without case) that a runner or an SDK owns, or that is a provider credential: `AIREDALE_ENV_LAUNCH`, `CODEX_HOME`, `PWD`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS`, `OPENAI_BASE_URL`, `CLAUDE_CODE_API_KEY_HELPER_TTL_MS`, `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION`, `CLAUDE_CODE_SDK_READS_SESSION_STATE`, the provider credential names below, and the names of `PI_INHERITED_ENV_TO_DROP`. A `set` value for these would change the auth or the isolation of some engines and be replaced for others, and a credential must not be a literal in a committed TOML file. A scenario runs on several engines, so the list does not depend on the engine.

### Variable identity and matching

Two rules keep POSIX and Windows exact:

- **Identity follows the platform.** On POSIX, a variable is its exact name: `tz` and `TZ` are two variables. On Windows, a variable is its name in upper case, because Windows names have no case and CPython's `os.environ` stores them in upper case (`os._createenviron`). `set` values, runner values, the `drop` list, the `keep` list and the metadata use identity.
- **Matching ignores case.** `allow` and `deny` entries, the minimal list, the protected prefixes and names, the engine-owned names and the reserved `set` names match a variable name without case, on every platform.

Example on POSIX, with `inherit = "none"`, `set = { TZ = "UTC" }`, and a parent with `tz=x` and `TZ=y`: the agent gets `TZ=UTC` and no `tz`. On Windows the parent has only one of them, and the agent gets `TZ=UTC`.

On Windows, `set` names and runner values are written in upper case, so that the SDK merge never holds two spellings of one name (two spellings in a child environment have no defined winner).

### Name classes

- **Provider credential names.** For `anthropic`: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_OAUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`. For `openai`: `OPENAI_API_KEY`, `CODEX_API_KEY`. Sources: the README environment table (`README.md:140-141`); the [Claude Code environment variables](https://code.claude.com/docs/en/env-vars) and authentication references (web evidence, 2026-12-07); `CODEX_API_KEY` in `codex-rs/login/src/auth/manager.rs:1049-1061` at `rust-v0.172.0`; `ANTHROPIC_OAUTH_TOKEN` and `ANTHROPIC_AUTH_TOKEN` in pi 1.8.0 `docs/providers.md:71`. One list for all engines is simpler than a list per engine, and a name that an engine does not read does no harm when it is removed.
- **Auth names of a run.** The credential names of the evaluated provider, when the run has no gateway credential. A run has a gateway credential when it has a gateway `base_url` and the runner has a token or a key for it, or (Claude only) a `credentials_helper`. This is the rule that pi has today for `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` (`pi.py:760-770`), applied to every credential name. Reason: without a gateway credential, the engine authenticates with one of these names, as it does today. With a gateway credential, an inherited credential is unused, and for Claude it can replace the gateway credential (see Impact).
- **Protected names.** Names with the prefixes `DD_`, `DATADOG_` or `_DD_` (the existing pi prefixes). The provider credential names that are not auth names of the run. The `api_key_env` names of every provider in `gateway.toml`. A protected name is inherited only when `allow` lists its exact name. This replaces `PI_DATADOG_ENV_ALLOWLIST`, so there is one place to pass a protected name.
- **Engine-owned names.** For pi, the parent session names of `PI_INHERITED_ENV_TO_DROP` (`pi.py:207-219`). They are always removed, also when allowed, because they change the model or the session that pi uses.
- **Claude SDK runtime names.** `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION` and `PWD`. The pinned SDK writes them over any parent value before it starts the launcher: `CLAUDE_CODE_ENTRYPOINT` after the parent environment, `CLAUDE_AGENT_SDK_VERSION` after `options.env` (`subprocess_cli.py:764-772`), and `PWD` from the run directory, which Airedale always passes (`subprocess_cli.py:822-823`). So they are never in the `drop` list, and no parent value reaches the CLI. This matters when Airedale itself runs inside Claude Code or another Claude Agent SDK host, where the parent has these names.
- **Platform-required names.** On Windows only: `SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`, `COMSPEC` and `PATHEXT`. They are kept in every mode and `deny` does not remove them, because Windows programs (Python and Node included) fail to start without them.
- **Minimal list.** `PATH`, `SHELL`, `TMPDIR`, `TEMP`, `TMP`, `HOME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `LOGNAME`, `USER`, `TERM`, `TZ`, and the Windows names `PATHEXT`, `COMSPEC`, `SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`, `USERNAME`, `USERDOMAIN`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `PROGRAMFILES`, `PROGRAMFILES(X86)`, `PROGRAMW6432`, `PROGRAMDATA`, `LOCALAPPDATA`, `APPDATA`, `POWERSHELL`, `PWSH`. This is the union of the "core" lists that Codex uses for its own `inherit = "core"` shell mode (`codex-rs/protocol/src/shell_environment.rs:185-222` at `rust-v0.172.0`), plus `TERM` and `TZ` from the Codex MCP default list. A list that an engine already uses is a tested choice. One list for all platforms makes one config act the same way everywhere: absent names do not match. Proxies and CA bundles are not in the list, because a proxy URL can hold a password and changes results. Scenarios behind a proxy add them with `allow`.

### Resolution rules

For each parent variable, the first rule that applies decides:

```mermaid
flowchart TD
  start["parent variable"] --> owned{"engine-owned name?"}
  owned -->|yes| drop["removed"]
  owned -->|no| win{"Windows platform-required name?"}
  win -->|yes| keep["inherited"]
  win -->|no| deny{"matches deny?"}
  deny -->|yes| drop
  deny -->|no| auth{"auth name of this run?"}
  auth -->|yes| keep
  auth -->|no| prot{"protected name?"}
  prot -->|yes| exact{"exact name in allow?"}
  exact -->|yes| keep
  exact -->|no| drop
  prot -->|no| mode{"inherit mode"}
  mode -->|all| keep
  mode -->|minimal| minimal{"in minimal list or matches allow?"}
  mode -->|none| allowed{"matches allow?"}
  minimal -->|yes| keep
  minimal -->|no| drop
  allowed -->|yes| keep
  allowed -->|no| drop
```

Then the `set` values are added; each replaces an inherited variable with the same identity. Then the runner values are added; they replace both. The result is the environment that Airedale builds for the run.

- **Auth names are inherited in every mode, but `deny` removes them.** Reason: auth must work also under `inherit = "none"`. `deny` is the way to choose between two credentials that the operator has (for example to force a Claude subscription login while `ANTHROPIC_API_KEY` is set).
- **The `auth.json` copy follows the built environment.** Codex and pi copy the operator's `auth.json` only when the run has no env auth (`codex.py:380-385`, `pi.py:772-776`). That test reads the parent `os.environ` today. It reads the environment that Airedale builds instead, with the same variable names as today (`OPENAI_API_KEY` for Codex, the native key for pi). Reason: with `deny = ["OPENAI_API_KEY"]`, the agent does not get the key, so it needs the copied login.

### Values that the runner sets after the filter

| Engine | Names that the runner sets |
|--------|----------------------------|
| pi | `PI_CODING_AGENT_DIR`, `PI_OFFLINE`, `PI_SKIP_VERSION_CHECK`, `PI_TELEMETRY` (as today, `pi.py:787-792`). |
| Claude | `CLAUDE_CODE_SDK_READS_SESSION_STATE=1`, because the SDK keeps a value that is already present (`subprocess_cli.py:808-816`): a parent value from an outer SDK host would otherwise reach the CLI, and the SDK needs this variable to close a query. `1` is the value that the SDK sets when the name is absent. With a gateway: `ANTHROPIC_BASE_URL`, `ANTHROPIC_CUSTOM_HEADERS`, and `CLAUDE_CODE_API_KEY_HELPER_TTL_MS` or `ANTHROPIC_API_KEY` set to the gateway key (as today, `claude.py:316-326`). The launch spec. |
| Codex | `CODEX_HOME` (as today, `codex.py:387`). `PATH` (see below). With a gateway: `OPENAI_BASE_URL` and `OPENAI_API_KEY` set to the gateway token (as today, `codex.py:375-378`). The launch spec. |

**Codex `PATH`.** The SDK puts the bundled tools directory of the Codex runtime first in `PATH` only when it chooses the executable itself (`client.py:247-261`). With the launcher, the runner does it: it takes the `PATH` of the environment that Airedale builds (after the filter and `set`, never the parent `os.environ`), and puts `codex_cli_bin.bundled_path_dir()` first, once, as the SDK does (`client.py:136-152`). When that environment has no `PATH` (for example `inherit = "none"` without `PATH` in `allow` or `set`), `PATH` is only the bundled directory. When the runtime has no bundled directory, `PATH` does not change.

One change follows for Claude with a gateway `credentials_helper`: the operator's Anthropic credentials no longer reach the CLI, so the CLI uses the gateway helper as configured.

### Launch isolation for Claude and Codex

The launcher is a new console script, `airedale-env-launcher` (module `airedale.env_launcher`, standard library only). The runner passes it as `ClaudeAgentOptions(cli_path=...)` or `CodexConfig(codex_bin=...)`. The SDK still builds its own command line, flags and SDK variables, and starts the launcher with them.

```mermaid
sequenceDiagram
  participant Runner
  participant SDK as Claude or Codex SDK
  participant Launcher as airedale-env-launcher
  participant CLI as claude or codex CLI
  Runner->>Runner: resolve the environment, the drop list and the keep list
  Runner->>SDK: executable = launcher, env = set values + runner values + launch spec
  SDK->>Launcher: start with os.environ merged with env, SDK flags as arguments
  Launcher->>Launcher: remove the spec, the drop names, protected names not kept
  alt POSIX
    Launcher->>CLI: execve, same process, same pipes, same signals
  else Windows
    Launcher->>CLI: start with the launcher's own standard handles, put in a kill-on-close job, wait
    SDK-->>Launcher: terminate on close, then the job stops the CLI
  end
```

- **What the runner gives the SDK.** `env` holds the `set` values, the runner values and the launch spec. Inherited values are not in it: the SDK takes them from `os.environ`, and the launcher removes the ones that the resolver removed. A `set` value replaces the parent value in the SDK merge, because the merge puts `env` after `os.environ` (`subprocess_cli.py:764-772`, `client.py:258-260`).
- **Launch spec.** One variable, `AIREDALE_ENV_LAUNCH`, holds a JSON object with four fields. The spec holds names, a path and a version, never a value. Reason: the SDK passes `env` values to the launcher anyway, so only the removal needs a channel, and a variable needs no file and no clean-up.
  - `version`: the Airedale version. A launcher of another version refuses the spec, because the lookup below can find a launcher of another install.
  - `target`: the command prefix of the real CLI (one absolute path in production; tests use the Python executable and a fake CLI script).
  - `drop`: the identities of the parent variables that are not in the environment that Airedale builds, without the Claude SDK runtime names. A name that `set` or the runner gives a value is never in `drop`, because it is in that environment.
  - `keep`: the identities of the variables in that environment that match a protected prefix or a provider credential name (protected names allowed by exact name, auth names, runner values such as a gateway key, and `set` names with a Datadog prefix).
- **What the launcher removes.** The spec variable. Each variable whose identity is in `drop`. Each variable whose name matches a Datadog prefix or a provider credential name (without case) and whose identity is not in `keep`. The second check covers a Datadog variable that appears in `os.environ` between the resolver and the SDK copy: Airedale does not write `os.environ` (observed with `grep` over `src/`), but third-party code in the process can. Names that only the SDK adds (for example `CLAUDE_AGENT_SDK_VERSION`) pass, because they are not in `drop`. This keeps SDK behavior that later SDK releases add, without a list of all SDK names in Airedale.
- **All SDK starts go through the launcher.** The Codex SDK also starts the same command for its schema check (`_runtime_requirements.py:39-50`), with the same environment, so that start is filtered too.
- **POSIX.** `os.execve` replaces the launcher with the CLI. The process ID, the pipes, the process group and the signals are the same as today, so the SDK stop path does not change.
- **Windows.** There is no `exec`. The launcher does these things in this order:
  1. It opens a handle on its parent process (the console-script `.exe`). If that fails, the parent is already gone: it exits with code `2` and does not start the CLI.
  2. It starts the CLI with its own standard handles passed on explicitly.
  3. It puts the CLI in a Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (reuse of `windows_job.WindowsJob`). If `WindowsJob.attach` returns `None`, it stops the CLI at once (`taskkill /PID <pid> /T /F`, then `TerminateProcess`, the same stop as the pi fallback) and exits with code `2`. Reason: the `.exe` can kill the launcher with no chance to run code, and then only the job stops the CLI. Without a job, the CLI could outlive the run, so the run fails instead.
  4. It ignores Ctrl+C, so that the CLI and the SDK, not the launcher, decide when the run stops.
  5. It waits until the CLI or the parent ends, whichever is first. When the parent ends first, it stops the job. Then it exits with the CLI exit code.

  When the SDK terminates the `.exe`, the CLI stops by two paths: the job of the `.exe` that `uv` makes kills the launcher, which closes the launcher job ([uv-trampoline `bounce.rs`](https://raw.githubusercontent.com/astral-sh/uv/main/crates/uv-trampoline/src/bounce.rs), web evidence, 2026-12-07); and the parent watch, which does not depend on how an installer's `.exe` treats its child. The window between the start of the CLI and the job assignment is the same as for pi today: the CLI needs far longer to start its first child (`src/airedale/harness/windows_job.py:12-15`). The `.exe` passes the SDK check that refuses `.bat` and `.cmd` (`subprocess_cli.py:394-426`).
- **Target of Claude.** The runner resolves the real CLI with the pinned SDK resolver (`SubprocessCLITransport._find_cli`, `subprocess_cli.py:272-328`) and applies the SDK refusal of `.bat` and `.cmd` to that path (`_reject_windows_batch_cli`). Reason: the same search order as today (bundled CLI first, then `PATH`), and the same Windows protection, because the SDK now checks only the launcher. Both are internal SDK names. The exact pin and an integration test with the real resolver catch a rename.
- **Target of Codex.** `codex_cli_bin.bundled_codex_path()` and `bundled_path_dir()`, the public functions of the pinned runtime package that the SDK uses itself (`client.py:113-133`).
- **Launcher lookup.** The first existing file wins, in this order:
  1. the console script that the installed `airedale` distribution records in its file list (`importlib.metadata.distribution("airedale").files`), because that is the script of this install and no other;
  2. next to `sys.executable`, which is the scripts directory of a virtual environment, `uv tool` and `pipx`;
  3. `sysconfig.get_path("scripts")`;
  4. the user scripts directory of `pip install --user`.

  The active environment comes before the user directory, so a stale user-wide launcher is found only when nothing else exists. The `version` field refuses it if it belongs to another Airedale.
- **Fail closed.** When no launcher is found or the launch spec is longer than 32,000 characters (the Windows limit for one variable is 32,767), the run fails with a fixed error before any CLI starts. There is no fallback to an unfiltered launch, because a silent fallback opens the leak again. `run_experiments` looks for the launcher once before LLM Observability, the dataset and managed servers start, when a selected cell uses Claude or Codex (after the `--dry-run` return, like `check_scenario_for_pi`).
- **Launcher errors.** A missing or bad spec, a version mismatch, a parent that is gone, a failed job, or a target that does not start gives exit code `2` and one fixed stderr line with the error type. The launcher never prints a name list, a path from the environment or a value.

### Pi

`PiRunner._env` calls the same resolver with the scenario policy. Pi is still started directly with a replacement environment (`pi.py:906-912`), so it needs no launcher. The Windows program lookup of pi keeps using the child `PATH` (`pi.py:899-904`).

With no `env` table, the result is the environment that pi gets today, with two differences. Both remove more, never less:

- On POSIX, a lower-case spelling of a protected name or of a pi session name (for example `openai_api_key`) is now removed too, because matching ignores case.
- The credential names that pi did not list before (`ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_OAUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, `CODEX_API_KEY`) are now removed in a run of the other provider, and in a run whose `models.json` holds a gateway token.

The existing env tests of `tests/test_harness_pi.py:1498-1701` must pass with no change in what they assert, except the two tests of `PI_DATADOG_ENV_ALLOWLIST`, which move to exact `allow`.

### Covered and not covered boundaries

| Boundary | Covered | Why |
|----------|---------|-----|
| Agent CLI start (pi, Claude, Codex) | Yes | The direct target of the issue. |
| Shell tools (pi `bash`, Claude `Bash`, Codex shell) | Yes, by inheritance | They inherit the CLI environment. A second filter in Codex `shell_environment_policy` is not added (see alternatives). |
| Stdio MCP servers that the agent starts | Yes, by inheritance | Claude and pi give them the CLI environment plus the server `env` (Claude inferred). Codex gives them a subset of its own environment plus the server `env` (`codex-rs/rmcp-client/src/utils.rs:16-59` at `rust-v0.172.0`). |
| MCP tool-list probe | No change | It already gets only the MCP SDK default names and the server `env` (`mcp.py:816`). Applying the policy would widen it under `inherit = "all"`. |
| Managed HTTP MCP server start | Not filtered | It starts once per experiment for all selected scenarios (`src/airedale/experiment.py:516-530`, `:268`), so a per-scenario policy cannot apply. It is operator infrastructure that the agent reaches only over HTTP. An LLM Observability-instrumented server needs Datadog credentials to send the spans that distributed tracing links (inferred from `README.md:555-565`). |
| Gateway credentials helper, git, skills | Not filtered | Airedale's own trusted subprocesses that need the operator environment. |

### Names in metadata

- **Experiment config.** The `config` of each cell gets `agent_env`: `inherit`, `allow`, `deny` and the `set` names. It is static and comparable across experiments.
- **Per run.** Each run adds `agent_env` to the experiment span metadata with two sorted lists of identities:
  - `passed`: the variables of the environment that Airedale builds (inherited after the filter, `set` names, runner values).
  - `removed`: the parent variables that the agent does not get. For Claude and Codex this is the `drop` list.
  - A parent variable whose value `set` or the runner replaces is in `passed` only. The `set` names in the experiment config show that its value was replaced.
  - A Claude SDK runtime name is in neither list when the filter removed it, because the SDK writes it again. The README lists the names that the SDKs add.
- **When it is written.** The runner keeps the report when it resolves the environment, before any process starts. `_task_body` writes it in a `finally` block around `runner.run`, separately from `_annotate_experiment_usage`, which runs only after a successful run (`src/airedale/experiment.py:364-385`). So a run that raises or times out after the resolution still records the names. A run that fails before the resolution (for example in skill staging) has no report.
- **No values.** No value goes to a log, an error, a span, metadata, the experiment config or a progress line.

### Components

- `src/airedale/agent_env.py` (add): the name classes, the minimal list, identity and matching, the resolver, the launch spec format. Pure, standard library only.
- `src/airedale/env_launcher.py` (add): the launcher entry point. It imports only `agent_env` and `windows_job`, so it does not import ddtrace or the SDKs.
- `pyproject.toml` (change): `airedale-env-launcher` in `[project.scripts]`. This is packaging metadata, not a new dependency.
- `src/airedale/harness/windows_job.py` (change: move to `src/airedale/windows_job.py`): importing `airedale.harness` loads all runners and ddtrace (`src/airedale/harness/__init__.py`), which the launcher must not do. Log texts become generic ("the agent process").
- `src/airedale/config/experiment.py` (change): `EnvPolicyConfig`, the `env` key in `_SCENARIO_KEYS` and `_DEFAULTS_KEYS`, parse and validation in `_parse_scenario`.
- `src/airedale/harness/__init__.py` (change): `create_runner` passes the policy and the gateway `api_key_env` names to every runner.
- `src/airedale/harness/pi.py`, `claude.py`, `codex.py` (change): use the resolver; Claude and Codex use the launcher. `PI_DATADOG_ENV_ALLOWLIST` and `PI_PROVIDER_API_KEY_ENVS` move to the shared provider credential names.
- `src/airedale/experiment.py` (change): `agent_env` in the config, per-run metadata in a `finally` block, the launcher check before the matrix.
- `README.md`, `AGENTS.md`, `examples/experiment.toml` (change): the schema, the boundaries, the pi wording, the compatibility notes.

## 3. Edge cases and invariants

### Invariants

- Airedale never writes `os.environ`.
- No value of an inherited, `set` or runner variable reaches a log, an error, a span, metadata, the experiment config or a progress line. Only names do.
- A Claude or Codex CLI never starts without the launcher.
- A pattern never passes a protected name. Only an exact `allow` entry, or the auth-name rule, does.
- A name that `set` or the runner gives a value is never in `drop`.
- No parent value of a Claude SDK runtime name, or of `CLAUDE_CODE_SDK_READS_SESSION_STATE`, reaches the Claude CLI.
- With no `env` table, pi gets the same environment as before this change, minus the names listed in the Pi section.
- The SDKs still build their own command lines and SDK variables. Airedale does not copy them.

### Edge cases

- **`PATH` under `inherit = "none"`.** The agent gets no `PATH` unless `allow` or `set` names it (Codex then gets only its bundled directory). Pi is a Node script and is then not found (the existing "pi executable not found" error). Claude and Codex start, because the launcher uses absolute paths, but their tools cannot find programs. The README says to allow `PATH` and `HOME` in this mode.
- **Auth that is not a credential name.** Under `minimal` or `none`, a variable that the engine reads for auth and that is not a provider credential name (for example `ANTHROPIC_BASE_URL` without `gateway.toml`, `CLAUDE_CODE_USE_BEDROCK`, `AWS_*`) must be allowed. A Claude subscription login needs `HOME`.
- **Proxies and CA bundles under `minimal`.** `HTTPS_PROXY`, `NO_PROXY`, `SSL_CERT_FILE`, `NODE_EXTRA_CA_CERTS` and similar must be allowed, or the CLI cannot reach the provider behind a proxy.
- **Airedale inside Claude Code or another Claude Agent SDK host.** The parent has `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION`, `CLAUDE_CODE_SDK_READS_SESSION_STATE` and sometimes `CLAUDECODE`. The SDK runtime names are never dropped and the SDK writes them again; the runner sets the session-state name; the SDK removes `CLAUDECODE` itself (`subprocess_cli.py:764`). So the child SDK session works in every mode, and no outer session value reaches the CLI.
- **Trace context.** The Claude SDK writes `TRACEPARENT` and `TRACESTATE` only when an OpenTelemetry span is active (`subprocess_cli.py:782-806`). When the policy removes an inherited `TRACEPARENT`, the launcher also removes an SDK value with that name, because it sees only one value. Airedale does not use OpenTelemetry propagation to the CLI, so no run behavior changes.
- **Claude Code settings.** Managed (machine policy) settings and the project `.claude/settings.json` can add variables and hooks after the CLI starts. Airedale cannot control them. Observed on a developer machine on 2026-12-07: `/Library/Application Support/ClaudeCode/managed-settings.json` set `ANTHROPIC_BASE_URL` and an `apiKeyHelper`, and the CLI used them in place of a test endpoint from the process environment.
- **Shell startup files.** Claude Code can source the operator's shell configuration for its `Bash` tool (not verified). A variable that `~/.zshrc` exports can then reach the tool whatever the policy says. `set = { HOME = "..." }` is the control for that.
- **Derived client label.** The Claude SDK derives a client label only when `cli_path` is the bundled CLI (`subprocess_cli.py:1136-1144`). With the launcher it is not derived. The CLI sends it only for a subscription login (`_client_app.py:1-7`), and the `airedale` console script has no `__main__` spec, so it was not derived for that start before either (inferred from `_client_app.py:67-93`).
- **Empty values.** An inherited empty variable is still a variable and follows the same rules. A `set` value can be empty.
- **Huge environments.** A launch spec longer than 32,000 characters fails the run (see fail closed). A normal environment of 100 to 200 names gives a few thousand characters.
- **`PYTHONPATH` with a `sitecustomize`.** The launcher's own Python process starts with the merged environment, so a `ddtrace-run` style `sitecustomize` can load in it. It runs for a few milliseconds before `execve` on POSIX. This is Airedale's own trusted process.
- **Concurrent runs (`--jobs`).** Each run resolves its own environment and spec. There is no shared state.

## 4. Alternatives considered

### Isolation mechanism

- **Run each SDK in a separate Python worker started with a replacement environment.** Rejected. The ddtrace Claude integration patches the SDK in the Airedale process (`ddtrace/contrib/internal/claude_agent_sdk/patch.py:209-222` in ddtrace 4.17.2), and its spans are children of the experiment span in that process. A worker loses those spans, or must run LLM Observability with the Datadog keys in its own environment, which the SDK then merges into the CLI again. It also needs inter-process messages for progress, tool calls, usage, cancellation and the test doubles (`claude_client_factory`, `codex_factory`).
- **A custom Claude `transport`.** Rejected. `connect()` builds the environment inline and calls `anyio.open_process` (`subprocess_cli.py:746-835`). A subclass must copy most of `connect()`: internal SDK logic for the OpenTelemetry context, the client label, the session-state variable, checkpointing and `PWD`, which changes between SDK releases. ddtrace also treats a custom transport as the caller's own stream and does not force partial messages for it (`patch.py:51-80`). Codex has no transport hook.
- **Codex `launch_args_override`.** Rejected. It replaces the whole command, so Airedale must rebuild the `--config` flags, `app-server --listen stdio://` and the bundled `PATH` (`client.py:247-261`), and the SDK then skips its checkout capability check (`client.py:263-266`). `codex_bin` keeps the SDK command building.
- **Change `os.environ` around each launch.** Rejected. `os.environ` is shared by concurrent cells, the Codex SDK threads and ddtrace, which reads `DD_API_KEY` from it (`src/airedale/observability.py:34-42`). The issue also excludes it.
- **An `env -i` wrapper.** Rejected. It exists only on POSIX, Claude refuses `.bat` and `.cmd` on Windows, and kept values would be on the command line, where `ps` shows them.
- **Set every removed name to an empty string in `options.env`.** Rejected. The names stay visible, and an empty value is not the same as no variable for many programs (for example `HTTPS_PROXY=""`, `DD_TRACE_ENABLED=""`).
- **A keep list of names in the launcher, in place of a drop list.** Rejected. The launcher would also need every name that the SDK adds. A new SDK name would then be removed in silence and could break the run, as `CLAUDE_CODE_SDK_READS_SESSION_STATE` would (`subprocess_cli.py:808-816`).
- **Leave the Claude SDK runtime names to the policy, like other names.** Rejected. Under `minimal` or `none` inside a Claude host, the launcher would remove the values that the child SDK just wrote, and the child session could not close a query.
- **A launcher fallback without a Job Object on Windows (`taskkill` on parent exit only).** Rejected. The `.exe` of `uv` kills the launcher with no chance to run code, so a stop that needs launcher code does not run, and the CLI could outlive the run.
- **Wait for an SDK option.** Not available at the pins. [anthropics/claude-agent-sdk-python#944](https://github.com/anthropics/claude-agent-sdk-python/pull/944) is open, and no Codex equivalent is known. The launcher can be removed for Claude when that option ships.

### Schema semantics

- **Default `inherit = "minimal"`.** Rejected. It breaks existing Claude and Codex runs behind proxies or with toolchains on custom paths, and pi would change too. The security goal is met by the protected names in every mode.
- **Patterns in `allow` pass protected names.** Rejected. `allow = ["DD_*"]` or `allow = ["*"]` would undo the Datadog protection in silence.
- **`allow` wins, or the more specific entry wins.** Rejected. Both fail open, and "more specific" needs a ranking rule that the README must explain.
- **Merge `[defaults.env]` and the scenario `env` key by key.** Rejected. No other defaultable field merges.
- **`$NAME` expansion in `set`.** Rejected. `allow` passes inherited values, and MCP `env` values are not expanded.
- **Globs or regular expressions.** Rejected. Prefixes cover the cases. The resolver and the launcher must match names the same way, and fewer rules make that simpler.
- **Identity without case on POSIX too.** Rejected. `tz` and `TZ` are two variables on POSIX; treating them as one would let the launcher remove a `set` value when the parent has the other spelling.
- **Auth names as runner values (immune to `deny`).** Rejected. The operator then cannot choose between two credentials that are both set.
- **A credential list per engine.** Rejected. Each engine reads a different subset, and the subsets change between releases. Removing a name that an engine does not read does no harm.
- **Keep `PI_DATADOG_ENV_ALLOWLIST` next to `allow`.** Rejected. Two places to pass a Datadog name.

### Boundaries

- **Add a Codex `shell_environment_policy` made from the same policy** (proposed in [DataDog/airedale#32](https://github.com/DataDog/airedale/issues/32)). Rejected. The proposal assumed that the Codex process keeps the full environment. With the launcher, Codex's default `inherit = All` gives the shell the filtered environment. A second filter in Codex syntax can disagree with the first, and it does not stop a command that reads `auth.json`.
- **Set `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`.** Rejected here. It removes the run's own credential from `Bash`, hooks and MCP servers, but the English Claude Code reference does not document it (web evidence, 2026-12-07), and the credential stays reachable through the `apiKeyHelper` command and files. It belongs with the sandbox work of [DataDog/airedale#41](https://github.com/DataDog/airedale/issues/41).
- **Filter the managed HTTP MCP server start.** Rejected. See the boundary table.
- **Apply the policy to the MCP tool-list probe.** Rejected. The probe is already narrower than the policy.

## 5. Assumptions and risks

### Assumptions

- **Observed.** Both pinned SDKs start the executable that Airedale names, with the merged environment and their own arguments (`subprocess_cli.py:746-835`, `client.py:242-277`). The launcher therefore sees every value that the SDK would have given the CLI.
- **Observed.** The pinned Claude SDK writes `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION` and `PWD` over parent values, and keeps a present `CLAUDE_CODE_SDK_READS_SESSION_STATE` (`subprocess_cli.py:764-772`, `:808-823`). A new SDK release can change this; the nested-host integration test in section 6 checks it on each pin.
- **Observed.** Codex shell commands inherit the Codex process environment by default (`shell_environment_policy.rs:135-136`). Codex stdio MCP servers get a subset of it (`rmcp-client/src/utils.rs:16-59`).
- **Inferred.** Claude `Bash` and Claude stdio MCP servers inherit the CLI environment plus their own settings. Check: the Claude binary test in section 6. If false, the README states the Claude shell boundary as not covered and a follow-up is opened. The launch design does not change.
- **Unverified.** The bundled Claude CLI can finish a tool turn against a fake Messages endpoint on `127.0.0.1` in CI. A local check could not prove it: the machine policy settings described in section 3 sent the CLI to another endpoint. Check: the plan runs this test first, in the Linux CI job. If false, the Claude shell and Claude MCP boundary tests become live tests (they run only with real credentials), and the PR says that only the Claude CLI start is proved offline. The architecture does not change.
- **Unverified.** On Windows, the CLI stops within seconds when the SDK terminates the console-script `.exe`, and the standard handles reach the CLI through the `.exe` and the launcher. Evidence: the uv trampoline source (web evidence above) and the parent watch of the launcher. Check: the Windows integration tests in section 6. If false, the PR does not merge until the launcher is fixed and the Windows tests pass. The POSIX path does not depend on this premise.
- **Unverified.** The file list of the installed `airedale` distribution names the console script for `uv sync`, `uv tool install`, `pipx` and `pip`. Check: a unit test reads it in the CI environment (`uv sync`). If false for an installer, the next lookup places apply; if none has the launcher, the run fails closed with a fixed error and the README names the supported install paths.
- **Unverified.** The installed pi has the RPC `bash` command (documented in pi 1.8.0 `docs/rpc-commands.md`; not checked for pi 1.4.0 to 1.5.1). Check: the pi live test sends the `bash` command first. If pi answers that the command is unknown, that test is skipped with a reason; pi's start boundary is still proved by the fake-pi tests, as pi gets a replacement environment directly.

### Risks and mitigations

- **Behavior change for existing Claude and Codex experiments.** A tool or a stdio MCP server that used a Datadog variable or the other provider's credentials no longer gets them. Mitigation: the README compatibility note, the exact-name `allow`, and the `removed` names in the run metadata, which show what was removed.
- **A Claude gateway `credentials_helper` that reads a protected variable.** Claude runs the helper inside the CLI. Mitigation: exact-name `allow`. The Codex and pi helpers run in Airedale and are not affected.
- **Internal SDK names (`_find_cli`, `_reject_windows_batch_cli`) and SDK runtime behavior.** A rename breaks the Claude target lookup, and a change in how the SDK writes its runtime names breaks the nested-host rule. Mitigation: exact pins, pyright in CI, and integration tests that run the real resolver and the real SDK start.
- **Start time.** One more Python start per Claude or Codex run, plus the `.exe` on Windows. The plan measures the median extra start time on Linux CI and reports it in the PR next to the median duration of a Codex binary-test run. No limit is set before that data exists.
- **Other secrets stay under `inherit = "all"`.** `GITHUB_TOKEN`, `AWS_SECRET_ACCESS_KEY` and similar are not protected names. Mitigation: the README recommends `inherit = "minimal"` for evaluations that need isolation.
- **Escalations.** None. This changes a public schema and a security boundary, which the normal design review covers. It adds no dependency.

## 6. Success criteria

### Check types

- **Unit test:** offline `pytest`, no child process.
- **Integration test:** offline `pytest` with real child processes: the launcher, the pinned SDK start code, and a fake CLI that writes the names of its environment to a file.
- **Binary test:** offline `pytest` with the pinned engine binary and a fake model endpoint on `127.0.0.1`, like `tests/test_codex_binary.py`.
- **Live test:** runs only when the tool is installed, like `tests/test_pi_isolation.py`.
- **Windows CI:** the test runs in the `test-windows (py3.13)` job.
- **Docs review** and **code review:** a reader checks the text or the code.

Each marker test sets fake values for `DD_API_KEY`, `DD_APP_KEY`, `DATADOG_MARKER`, `_DD_MARKER`, `dd_lower_marker`, every provider credential name of the other provider, and a gateway `api_key_env` name. It asserts on names only, and also asserts that no marker value is in the recorded output.

### Criteria

1. **Schema.** `[defaults.env]` and `[scenarios.<name>.env]` load. Each validation rule of section 2 gives `ConfigError` and CLI exit code `2`, including each reserved `set` name in another case. A scenario table replaces the default table. Check type: unit test.
2. **Resolver.** A table of cases covers each mode, each name class, `deny` over `allow`, `deny` of an auth name, exact names against patterns, `set` and runner values, auth names with and without a gateway credential, the `auth.json` copy of Codex and pi when `deny` removes the key, and identity: on POSIX, a parent with `tz` and `TZ` under `inherit = "none"` with `set = { TZ = "UTC" }` gives only `TZ=UTC` and puts only `tz` in `drop`; with a platform flag, the Windows rules give one upper-case name. Check type: unit test.
3. **Pi compatibility.** With no `env` table, the `tests/test_harness_pi.py` env tests pass with the same assertions. The `PI_DATADOG_ENV_ALLOWLIST` tests move to exact `allow`. Check type: unit test.
4. **Launcher.** In the fake CLI: names in `drop` are absent; a `set` value whose name the parent also has survives with the `set` value; on POSIX, `drop` removes only the exact spelling; a protected name in any case that is not in `keep` is absent; a `keep` name and SDK-style names are present; the spec variable is absent. The exit code and a stdin to stdout round trip pass through. A missing or bad spec, or another version, gives exit code `2` and a stderr line with no name list and no value. Check type: integration test, Windows CI.
5. **Windows stop and failures.** Terminating the launcher `.exe` stops the fake CLI: its process ID is gone within 5 seconds. With a fake Windows API where `attach` fails, the fake CLI is stopped and the launcher exits with code `2`. With a parent handle that cannot be opened, the fake CLI does not start. Check type: integration test and unit test, Windows CI.
6. **Claude CLI start.** A real `ClaudeSDKClient` with the runner options (fake CLI as target) gives the fake CLI no marker, the runner values, and the SDK values. The test runs under `inherit = "all"`, `"minimal"` and `"none"`, with a parent that has outer-session values for `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION`, `CLAUDE_CODE_SDK_READS_SESSION_STATE` and `PWD`. In each mode the fake CLI gets `CLAUDE_CODE_ENTRYPOINT=sdk-py`, the pinned SDK version, `CLAUDE_CODE_SDK_READS_SESSION_STATE=1` and `PWD` equal to the run directory, and no outer-session value. Check type: integration test, Windows CI.
7. **Claude target checks.** The runner finds the real CLI with the SDK resolver, and refuses a `.bat` or `.cmd` target on Windows before any process starts (platform flag). Check type: unit test.
8. **Codex CLI start.** A real `CodexClient` with the runner config (fake CLI as target) gives the fake CLI no marker. `PATH` is the bundled tools directory followed by the `PATH` that Airedale builds; with `inherit = "none"` and no `PATH` in `allow` or `set`, `PATH` is only the bundled directory; with `set = { PATH = "..." }`, the bundled directory comes before the `set` value. Check type: integration test, Windows CI.
9. **Codex shell and MCP.** The pinned Codex binary runs a shell command from the fake model that lists environment names, and starts the fake stdio MCP server, which records its names. No marker is in either list. Check type: binary test (POSIX, as the current file).
10. **Claude shell and MCP.** The bundled Claude CLI runs a `Bash` call from a fake Messages endpoint that lists environment names, and starts a fake stdio MCP server that records its names. No marker is in either list. The test is skipped when Claude Code managed settings exist on the machine. Check type: binary test, or live test if the premise in section 5 is false.
11. **Pi shell and MCP.** Installed pi in RPC mode runs a `bash` command and starts a stdio MCP server; no marker reaches either. Check type: live test.
12. **Metadata.** The experiment `config` has `agent_env` with the policy names. A successful run, a run whose runner raises after the resolution, and a run that hits `RunTimeoutError` each add `passed` and `removed`. A parent name replaced by `set` is in `passed` and not in `removed`. With marker values in the parent environment and in `set`, no value is in the config, the span metadata, the captured logs or the progress lines. Check type: unit test.
13. **Launcher lookup and fail closed.** The lookup order of section 2 is followed (fake directories). With no launcher found, a Claude or Codex experiment stops with the fixed error before LLM Observability starts, and no CLI starts. Check type: unit test.
14. **Documentation.** The README has the `env` table, the minimal list, the name classes, the boundary table, the names that the SDKs add, and the compatibility notes. The pi text describes a prefix denylist with exact-name exceptions. `AGENTS.md` section 2.1 lists `env` as a defaultable field. Check type: docs review.
15. **Repository checks.** `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest` pass. Check type: CI.

### Review requirements

- Romain reviews the public schema (names, defaults, precedence, credential names), the default behavior change for Claude and Codex, and the boundary table, because they are public and security-relevant.
- The Reviewer confirms in the code that no path starts a Claude or Codex CLI without the launcher, that no name with a value from `set` or the runner can be in `drop`, and that the launcher and the resolver have no path that writes a value.
- The `test-windows (py3.13)` job must be green for this PR, although it is not a required check, because the Windows launcher path is new. A red Windows job blocks the merge.
- The PR reports the result of the Claude binary-test premise and the measured start time.
