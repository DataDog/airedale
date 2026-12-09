# Design: make Codex wait for each scenario MCP server before the first model request

Size: Small. Base: `DataDog/airedale` `main` at `ae71a3e`, pinned `openai-codex` `0.172.0` (`pyproject.toml:26`).

## Problem statement

### Current behavior

Airedale gives each scenario MCP server to Codex as an optional server. `McpServerSpec.to_codex_config_overrides` (`src/airedale/mcp.py:135-152`) writes only `command`/`args`/`env` (stdio) or `url`/`http_headers` (http). It writes no `required` key (observed, code read).

Codex `0.172.0` waits at most 1,000 ms for optional servers when it builds the first tool catalog (`mcp_optional_startup_grace_ms`, [config_toml.rs:334-338](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/config/src/config_toml.rs)). If a server is not ready by then, Codex leaves it out of the catalog and continues ([tool_catalog.rs:342-377](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/codex-mcp/src/connection_manager/tool_catalog.rs)). Codex adds `tool_search` only when the catalog has a deferred tool that it can search ([spec_plan.rs:424-448](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/src/tools/spec_plan.rs)). The three MCP resource tools do not depend on the catalog, so they stay.

### Evidence

All observations below are from this design work on 2026-12-09, macOS, 18 CPUs, pinned binary, with scratch probes that are not in the repository.

- **Load loop on `main`:** 24 runs of the two MCP cases of `test_declared_tools_match_report` (`tests/test_codex_binary.py:220-230`) with 36 busy processes (2 for each CPU). 7 of 24 runs failed. Each failure was `[allowed4-True]` (`allowed=[]`, `mcp=True`): `tool_search` was missing. The `[None-True]` case never failed. Inferred: with all tools allowed, Codex has other deferred tools (the sub-agent tools), so `tool_search` does not depend on the MCP server there (`src/airedale/harness/codex.py:108-117`, `codex.py:201-202`).
- **Slow server on `main`:** a copy of `tests/support/codex_fake_mcp.py` that sleeps 2.5 s before it starts. `tool_search` was missing from the first request.
- **Broken server on `main`:** a stdio server that exits at once. The run completed as a success with 1 model request and no MCP tool in the catalog. Nothing told the operator that the server did not start.

### Impact

- The real-binary test fails at random in CI and under load (first seen in a full-suite run, then passed on retry).
- The same race affects real experiments: under load, or with a slow server, Codex can run the task without the scenario MCP tools. The score then measures a different runtime from the one that the scenario declares, and the run reports no error.

### Goals

- Make the first Codex model request always have the tools of every scenario MCP server that starts.
- Make a Codex run fail clearly when a scenario MCP server does not start. The goal covers startup only. A server that stops after startup is out of scope.
- Prove the fix with a test that is deterministic without CPU load, and with a repeated load loop.

### Exclusions

- Claude and pi harnesses: no change.
- A scenario setting for the Codex MCP startup timeout. This is a separate change.
- A scenario MCP server that disconnects or fails after Codex started it. Codex checks required servers when the session starts (`required.rs:17-63`). This design does not check or change what happens later.
- The reported tool inventory for other cases where Codex leaves out `tool_search` (a model without search support, a server with no tools). The README already says that the inventory can differ (`README.md:370`).

## Proposed solution

### Decision: mark each scenario MCP server `required = true` for Codex

`McpServerSpec.to_codex_config_overrides` (`src/airedale/mcp.py:135`, **change**) adds `mcp_servers.<name>.required=true` for each server, for stdio and for http.

Reasons:

- A required server always waits for startup and skips the 1,000 ms grace (`must_wait_for_startup`, [tool_catalog.rs:324-338](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/codex-mcp/src/connection_manager/tool_catalog.rs)). Observed: with `required=true`, the slow server (2.5 s delay) was in the first request with `tool_search`. The load loop with the same 36 busy processes had 0 failures in 24 runs, compared with 7 of 24 on `main`. With the same probe change, `tests/test_codex_binary.py`, `tests/test_mcp.py` and `tests/test_harness_codex.py` had 133 passes and 1 failure, `test_agent_turn_network_access[True]`, which also fails on `main` in this environment.
- A required server that does not start makes Codex refuse to create the thread, so no model request is sent ([required.rs:17-63](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/codex-mcp/src/connection_manager/required.rs); upstream test `thread_start_fails_when_required_mcp_server_fails_to_initialize` in `codex-rs/app-server/tests/suite/v2/thread_start.rs`). This is the fail-closed behavior that an evaluation needs.
- Airedale already has this rule for Claude: `_wait_for_claude_mcp_servers` (`src/airedale/harness/claude.py:495-522`, **reuse**, no change) waits up to 15 s before the prompt and raises `RuntimeError` when a server fails. With this change, both native engines refuse to start a task when a scenario MCP server does not start.

The key goes in `to_codex_config_overrides`, not in `_codex_mcp_config_overrides` (`src/airedale/harness/codex.py:528-532`, **reuse**, no change). Reason: `to_codex_config_overrides` is the only code that builds the quoted `mcp_servers.<name>` key prefix (`_toml_key_path`, `src/airedale/mcp.py:137`), and only the Codex harness calls it (`src/airedale/harness/codex.py:531`). Adding the key in `codex.py` would copy the quoting logic.

### Decision: startup failure fails the run before the first model request

When Codex finds that a scenario server did not start, `codex.thread_start` raises `openai_codex.errors.InternalRpcError` (a `CodexError`). Airedale does not catch it, so it goes out of `CodexRunner.run`, and the experiment records it as the cell error (`src/airedale/experiment.py:469-471`). The `--min-score` gate counts an error row as a failure (`README.md:771`).

Observed messages (2026-12-09):

- Server exits at once, after 0.6 s: `required MCP servers failed to initialize: echo: handshaking with MCP server failed: connection closed: initialize response`.
- Server never answers `initialize`, after 30.6 s: `required MCP servers failed to initialize: echo: timed out handshaking with MCP server after 29.999999875s: deadline has elapsed`.

The experiment gets this error only when the startup failure comes before the per-run `timeout_seconds`. If the run timeout comes first, the experiment records `RunTimeoutError`, which does not name the server (`src/airedale/experiment.py:458-471`, `experiment.py:493-501`).

Airedale does not wrap this error. Reason: the Codex message already names the server and the cause, and a wrapper adds a code path with no new information.

### Decision: keep the Codex default startup timeout

Airedale sets no `startup_timeout_sec`. The Codex default startup timeout is 30 s (`DEFAULT_STARTUP_TIMEOUT`, [rmcp_client.rs:124](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/codex-mcp/src/rmcp_client.rs)). Reason: no data supports a shorter limit, and a shorter limit can fail a server with a slow cold start (for example a package download).

The 30 s is not a limit on the total wait. Observed in the pinned source: Codex applies it to each startup step separately, the client start (`rmcp_client.rs:357-377`), `initialize` (`rmcp_client.rs:1198-1200`) and `tools/list` (`rmcp_client.rs:1275-1284`). So a server that is slow in more than one step can make the wait longer than 30 s.

Airedale can also contact the server before Codex starts it. When LLMObs is on, the metadata probe starts a separate copy of each stdio server (or calls each http server) and asks for `tools/list` before `_run_agent` (`src/airedale/harness/base.py:767-779`, `base.py:804-805`), with a limit of 10 s for each server (`MCP_TOOL_METADATA_TIMEOUT_SECONDS`, `src/airedale/mcp.py:51`). A probe failure is only logged, so Codex still makes the decision. This probe adds to the time before the first model request.

The per-run `timeout_seconds` applies over all of this wait.

### Decision: do not set `mcp_optional_startup_grace_ms`

Reason: with each scenario server required, the grace does not apply to them. The grace setting is global, so it would also change how Codex waits for servers that Airedale does not configure.

### Decision: test files

- `tests/support/codex_fake_mcp.py` (**change**): add an optional startup delay argument, default no delay. Reason: one fake server with one setting keeps the same tool list in the normal case and the slow case. Making the server faster is not part of the fix (see Alternatives).
- `tests/test_codex_binary.py` (**change**): let `run_binary` take the server arguments, and add a slow-server test and a broken-server test (see Success criteria). The assertion of `test_declared_tools_match_report` stays the same. Reason: with the fix, its expectation is correct; a weaker assertion would hide the defect.
- `tests/test_mcp.py` (**change**): rendering test for the `required` key. Reason: the other per-key rendering tests are in this file (`tests/test_mcp.py:178-209`).
- `tests/test_harness_codex.py` (**change**): runner test that the key reaches `CodexConfig.config_overrides`.

### Decision: documentation

- `README.md`, section "MCP server fields" (`README.md:406-433`, **change**): a short paragraph. Codex waits for each scenario MCP server to start, with the Codex default startup timeout of 30 s for each startup step, and the run fails if a server does not start. A shorter `timeout_seconds` ends the run with a run-timeout error that does not name the server. Claude also waits (15 s).
- `src/airedale/harness/codex.py` module docstring (`codex.py:31-36`, **change**): say that each scenario server is required.

### Flow after the change

```mermaid
sequenceDiagram
    participant R as CodexRunner
    participant C as Codex app-server
    participant M as Scenario MCP server
    participant L as Model API
    R->>C: start with mcp_servers.echo.required=true
    R->>C: thread_start
    C->>M: start, initialize, tools/list (default timeout 30 s for each step)
    alt server ready
        M-->>C: tools/list
        C-->>R: thread created
        R->>C: turn
        C->>L: first request with MCP tools and tool_search
    else server exits or times out
        C-->>R: InternalRpcError "required MCP servers failed to initialize: echo: ..."
        Note over R,L: no model request, the cell records the error
    end
```

## Edge cases and invariants

- **No MCP server:** no new override. `test_run_uses_plan` still sees 7 overrides (`tests/test_harness_codex.py:597-601`).
- **More than one server:** each server is required. Codex checks all of them and names each failed server in one error (`required.rs:17-63`).
- **HTTP server that is down or needs OAuth:** the run fails. Before, Codex left the server out with no error. Inferred: Codex reads `required` for each enabled server, whatever the transport ([connection_manager.rs:467-471](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/codex-mcp/src/connection_manager.rs)). Not probed with the binary.
- **Slow server (each startup step shorter than 30 s):** the run waits, and the first request has its tools.
- **Run timeout shorter than the startup wait:** the experiment records `RunTimeoutError`, not the Codex error that names the server (`src/airedale/experiment.py:493-501`).
- **Server that stops after startup:** out of scope (see Exclusions).
- **Invariant:** the first Codex model request never starts while a scenario MCP server is still starting.
- **Invariant:** when Codex finds that a scenario MCP server did not start, Codex sends no model request, and the run reports an error, not a score.
- **Invariant:** Claude and pi behavior does not change.

## Alternatives considered

- **Set `mcp_optional_startup_grace_ms = 0` only.** Rejected. It fixes the race (observed: slow server included). But a broken server is still left out with no error (observed: the run completed with 1 request and no MCP tool), so an experiment still scores the wrong runtime. It also changes the wait for servers that Airedale does not configure.
- **Set both `required = true` and grace 0.** Rejected: the grace does not apply to required servers, so the second setting does nothing for scenario servers.
- **Increase the grace (for example to 10,000 ms).** Rejected: it is still a race under more load, and a broken server is still left out with no error.
- **Make the fake MCP server start faster.** Rejected: it only makes the race less frequent in the test. Real servers stay exposed.
- **Accept a missing `tool_search` in the test, or retry the test.** Rejected: it hides a defect that affects real experiment results.
- **Wait in Airedale, as the Claude harness does.** Rejected: Codex has a native control for this. An Airedale wait would add polling code.

## Assumptions and risks

- **Assumption:** the pin stays at `openai-codex` `0.172.0`. Check: the new real-binary tests run against the pinned binary. If a later Codex changes `required`, the slow-server test or the broken-server test fails, and the upgrade must re-check this design.
- **Risk: experiments that ran before can now fail.** A scenario with a flaky or broken server used to run without its tools and report a score. It now reports an error. Mitigation: this is the purpose of the change. The README paragraph says it, and Claude already behaves this way.
- **Risk: a hanging server costs time for each run.** It costs at least 30 s (observed: 30.6 s when the server did not answer `initialize`), more when more than one startup step is slow, and up to 10 s more for the metadata probe when LLMObs is on. Before, the run continued after 1 s with the wrong runtime. Mitigation: the per-run `timeout_seconds`. With a short run timeout, the error is `RunTimeoutError` and does not name the server; the README paragraph says this. A scenario startup timeout setting is a separate change.
- **Risk: the load loop is not sensitive enough on another machine.** Mitigation: the loop on `main` must fail at least 3 times in 24 runs before the loop on the change counts (see Success criteria). The slow-server test is the main proof, because it does not depend on load.
- **Risk: full-suite noise.** Observed on `main` in this agent runtime: `test_agent_turn_network_access[True]` fails without this change. Mitigation: the suite check compares with `main` in the same environment.
- **Escalation:** none. The change stays inside the Codex harness, its tests and its documentation. It changes no public API, no dependency and no security boundary.

## Success criteria

Check types: `[unit]` runs with the fake Codex client and no binary; `[real-binary]` runs the pinned Codex binary offline; `[load]` repeats real-binary tests under CPU load; `[suite]` runs the CI commands; `[docs]` is a read of the changed text.

- `[unit]` `to_codex_config_overrides` returns `mcp_servers.<name>.required=true` for a stdio server and for an http server. A name with a space gives `mcp_servers."my server".required=true`.
- `[unit]` A `CodexRunner` with one MCP server named `echo` sends `mcp_servers.echo.required=true` in `CodexConfig.config_overrides`. A `CodexRunner` with no MCP server sends no `required` key, and the override count stays 7.
- `[real-binary]` Slow server: `codex_fake_mcp.py` with a 2.5 s startup delay and `allowed=[]`. Expect the tool names of the first request to equal `_effective_builtin_tools()`, with `tool_search`. Proves: Codex waits past the 1,000 ms grace without CPU load (the same probe on `main` had no `tool_search`).
- `[real-binary]` Broken server: a stdio server that exits at once. Expect `run_binary` to raise `CodexError` with a message that contains `required MCP servers failed to initialize` and `echo`, and expect 0 requests to the fake model API. Proves: a server that does not start fails the run before the model gets the task.
- `[real-binary]` `test_declared_tools_match_report` passes for all 6 cases with its assertion unchanged.
- `[load]` Run the two MCP cases of `test_declared_tools_match_report` 24 times with 2 busy processes for each CPU, first on `main`, then on the change. Expect at least 3 failures on `main` (observed: 7 of 24). Reason for 3: at a failure rate of 3 in 24, a change that does not fix the race passes 24 runs with a chance of about 4 %. If `main` fails fewer than 3 times, double the busy processes and run both loops again. Expect 0 failures on the change (observed with the probe: 0 of 24). Proves: the race is gone under the load that reproduces it.
- `[suite]` `uv run ruff format --check .`, `uv run ruff check --no-fix .`, `uv run pyright` and `uv run pytest -rs` show no new failure compared with `main` in the same environment.
- `[docs]` The README "MCP server fields" section and the `codex.py` module docstring say that Codex waits for each scenario MCP server and fails the run when a server does not start. The README calls 30 s the Codex default startup timeout for each startup step, not a limit on the total wait, and says that a shorter `timeout_seconds` gives a run-timeout error without the server name.
