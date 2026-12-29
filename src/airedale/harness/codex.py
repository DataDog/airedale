# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""OpenAI Codex runner with decorator-based LLMObs instrumentation.

``openai`` models run through ``openai-codex``. Codex has **no native ddtrace
LLMObs integration**, so this runner manufactures the spans manually and shapes
them to match what the native ``claude_agent_sdk`` integration emits:

- an outer ``@agent`` span (the agentic loop) whose input/output are role/content
  message lists (a serialized transcript pairing ``tool_use`` and ``tool_result``
  messages) carrying an ``agent_manifest`` under ``metadata._dd.agent_manifest``;
- an inner ``@llm`` span (the model call) with structured ``input.messages`` /
  ``output.messages`` (each tool call its own assistant message, then the final
  answer) plus usage and tool definitions;
- one ``tool`` span per tool call, emitted as a child of the agent span so the
  trace topology mirrors the native ``agent -> llm + tool...`` tree.

The decorators are applied only when ``LLMObs.enabled`` so we never emit empty
spans. We only have aggregate Codex output (final answer + flat tool-call list),
not per-turn granularity, so the single ``llm`` span and the tool spans are
reconstructed from that aggregate rather than from per-model-call events.

Codex uses scenario effort, a model-request cap, and supported built-in tool
controls. The cap requires usage in each model response.

The scenario ``codex_sandbox`` selects the Codex sandbox (default
``read-only``); ``codex_network_access`` turns on network access for the
``workspace-write`` sandbox (see ``codex_sandbox_plan``).

The scenario ``codex_keep_session`` makes Codex write its session record under
``sessions/`` in the isolated ``CODEX_HOME`` of the run. By default the thread
is ephemeral and Codex writes no record.

MCP servers are wired through ``CodexConfig(config_overrides=...)`` rendered by
``McpServerSpec.to_codex_config_overrides``. Each scenario server is required:
Codex waits for it and refuses to create the thread if it does not start.
Distributed-tracing headers from
``current_trace_headers()`` are merged into the per-server ``http_headers``
override so MCP-side spans link back to the experiment span (HTTP transport
only; stdio servers cannot receive per-request headers).

Failed runs
-----------
Raw run-failure diagnostics from Codex, the provider and the gateway go to one
private report (``codex-run-<time>-<id>.log``), not to errors, logs or spans. A
fixed log line names the report. Failed turns, SDK stream errors and cleanup failures retain the
partial transcript in ``AgentRunResult`` alongside its ``error``. Cancellation
keeps its identity, without raw chains.

Skills limitation
-----------------
Codex has no per-thread skills allow-list. Skill packages are staged into
``<cwd>/.codex/skills/<name>`` (repo scope) so Codex discovers them, and the
thread ``config`` carries a ``skill_approval`` flag so the non-interactive run is
permitted to invoke them. Unlike Claude, individual skills cannot be selectively
allow-listed per run; all staged skills are discoverable.

Gateway limitation
------------------
When an ``openai`` gateway is resolved, Codex is pointed at it via
``OPENAI_BASE_URL`` / ``OPENAI_API_KEY`` in the runner env plus a custom
``model_providers`` config override. Static gateway headers are passed through
the config override where supported; per-request header injection beyond the MCP
boundary is not available through the Codex CLI, so gateways requiring custom
auth headers on the model API itself may not be fully supported.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import logging
import os
import shutil
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from codex_cli_bin import bundled_codex_path, bundled_path_dir
from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox
from openai_codex.errors import CodexError, InvalidRequestError
from openai_codex.types import ReasoningEffort

from airedale.agent_env import LAUNCH_VARIABLE, find_launcher, launch_spec, resolve, sdk_environment
from airedale.config.experiment import (
    CODEX_SANDBOX_DANGER_FULL_ACCESS,
    CODEX_SANDBOX_READ_ONLY,
    CODEX_SANDBOX_WORKSPACE_WRITE,
    EnvConfig,
)
from airedale.harness.base import (
    AgentOutputSegment,
    AgentRunResult,
    AgentThought,
    AgentToolCall,
    DecoratorSpanAgentRunner,
    ProgressCallback,
    _notify,
    json_dumps_compact,
    json_safe,
)
from airedale.private_report import open_private_report
from airedale.safe_log import exception_summary, safe_error
from airedale.skills import exclude_paths_from_git, stage_skills_for_codex
from airedale.tool_names import ToolNameResolver
from airedale.types import ModelSpec, UsageMetrics

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from openai_codex.types import JsonObject

    from airedale.mcp import McpServerSpec

logger = logging.getLogger(__name__)

SDK_NAME = "openai-codex"
CODEX_EFFORTS: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
# Framework label surfaced in the agent-span manifest (mirrors the Claude path's
# "Claude Agent SDK").
CODEX_FRAMEWORK = "OpenAI Codex"
# Custom model-provider id registered through config overrides for gateway use.
CODEX_GATEWAY_PROVIDER_ID = "dd_ai_devx_gateway"
# Direct tools in the first request for a model in the pinned Codex catalog.
# Deferred tools are found through tool_search.
CODEX_BUILTIN_TOOLS: tuple[str, ...] = (
    "shell",
    "apply_patch",
    "web_search",
    "view_image",
    "list_agent_models",
    "tool_search",
)
CODEX_UNREMOVABLE_BUILTIN_TOOLS: tuple[str, ...] = ("apply_patch",)
CODEX_MCP_RESOURCE_TOOLS: tuple[str, ...] = ("list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource")
CODEX_TOOL_ALIASES: dict[str, str] = {
    **dict.fromkeys(
        ("shell", "Bash", "BashOutput", "KillShell", "Read", "NotebookRead", "Grep", "Glob", "LS"), "shell"
    ),
    **dict.fromkeys(("apply_patch", "Edit", "MultiEdit", "Write", "NotebookEdit"), "apply_patch"),
    **dict.fromkeys(("web_search", "WebSearch", "WebFetch"), "web_search"),
    **dict.fromkeys(("update_plan", "TodoWrite"), "update_plan"),
    "view_image": "view_image",
    **dict.fromkeys(("get_goal", "create_goal", "update_goal"), "goals"),
    **dict.fromkeys(("multi_agent", "Task"), "multi_agent"),
}
# Per-run isolated CODEX_HOME directory name (staged under the run cwd).
ISOLATED_CODEX_HOME_DIRNAME = ".dd-ai-devx-codex-home"
INTERRUPT_DRAIN_SECONDS = 30.0
CODEX_REPORT_VALUE_MAX_CHARS = 20_000


def codex_effort(effort: str | None) -> ReasoningEffort | None:
    if effort is None:
        return None
    if effort not in CODEX_EFFORTS:
        raise ValueError(f"unsupported Codex effort '{effort}' (expected one of: {', '.join(CODEX_EFFORTS)})")
    return ReasoningEffort(effort)


# Scenario ``codex_sandbox`` names (the Codex CLI's sandbox modes) to SDK presets.
CODEX_SANDBOX_PRESETS: dict[str, Sandbox] = {
    CODEX_SANDBOX_READ_ONLY: Sandbox.read_only,
    CODEX_SANDBOX_WORKSPACE_WRITE: Sandbox.workspace_write,
    CODEX_SANDBOX_DANGER_FULL_ACCESS: Sandbox.full_access,
}
# With network access the turn keeps the thread policy, which Codex builds from
# its config, and a workdir's `.codex/config.toml` is part of that config. The
# other values are pinned to what the SDK turn preset sends, so a repository
# cannot add writable roots.
CODEX_NETWORK_ACCESS_OVERRIDES: tuple[str, ...] = (
    "sandbox_workspace_write.network_access=true",
    "sandbox_workspace_write.writable_roots=[]",
    "sandbox_workspace_write.exclude_slash_tmp=false",
    "sandbox_workspace_write.exclude_tmpdir_env_var=false",
)


@dataclass(frozen=True)
class CodexSandboxPlan:
    thread_sandbox: Sandbox
    turn_sandbox: Sandbox | None
    config_overrides: tuple[str, ...]


def codex_sandbox_plan(sandbox: str, *, network_access: bool) -> CodexSandboxPlan:
    """Keep the network switch of the thread when the turn starts.

    The SDK turn preset always sends `networkAccess: false`, and a turn policy
    replaces the thread policy for this turn and the next ones. So without
    network access the turn repeats the preset (as before this setting existed),
    and with network access the thread gets the switch from the Codex config and
    the turn sends no sandbox.
    """
    preset = CODEX_SANDBOX_PRESETS.get(sandbox)
    if preset is None:
        raise ValueError(f"unsupported Codex sandbox '{sandbox}' (expected one of: {', '.join(CODEX_SANDBOX_PRESETS)})")
    if not network_access:
        return CodexSandboxPlan(thread_sandbox=preset, turn_sandbox=preset, config_overrides=())
    if sandbox != CODEX_SANDBOX_WORKSPACE_WRITE:
        raise ValueError(
            f"Codex network access requires the '{CODEX_SANDBOX_WORKSPACE_WRITE}' sandbox, not '{sandbox}'"
        )
    return CodexSandboxPlan(thread_sandbox=preset, turn_sandbox=None, config_overrides=CODEX_NETWORK_ACCESS_OVERRIDES)


@dataclass(frozen=True)
class CodexToolPlan:
    config_overrides: tuple[str, ...]
    approval_mode: ApprovalMode
    reported_tools: tuple[str, ...]
    unremovable: tuple[str, ...]
    ignored: tuple[str, ...]


def codex_tool_plan(allowed: tuple[str, ...] | None, *, has_mcp_servers: bool) -> CodexToolPlan:
    overrides = ["tools.experimental_request_user_input.enabled=false"]
    resources = CODEX_MCP_RESOURCE_TOOLS if has_mcp_servers else ()
    if allowed is None:
        return CodexToolPlan(tuple(overrides), ApprovalMode.auto_review, CODEX_BUILTIN_TOOLS + resources, (), ())
    groups = {CODEX_TOOL_ALIASES[name] for name in allowed if name in CODEX_TOOL_ALIASES}
    ignored = tuple(name for name in allowed if name not in CODEX_TOOL_ALIASES)
    controls = {
        "shell": "features.shell_tool=false",
        "web_search": 'web_search="disabled"',
        "view_image": "features.view_image=false",
        "goals": "features.goals=false",
        "multi_agent": "features.multi_agent=false",
    }
    overrides.extend(value for group, value in controls.items() if group not in groups)
    overrides.append(f"tools.update_plan.enabled={'true' if 'update_plan' in groups else 'false'}")
    reported = [
        name
        for name in ("shell", "apply_patch", "web_search", "update_plan", "view_image")
        if name in groups or name == "apply_patch"
    ]
    if "multi_agent" in groups:
        reported.append("list_agent_models")
    if "goals" in groups or "multi_agent" in groups or has_mcp_servers:
        reported.append("tool_search")
    reported.extend(resources)
    unremovable = () if "apply_patch" in groups else CODEX_UNREMOVABLE_BUILTIN_TOOLS
    approval = ApprovalMode.deny_all if unremovable else ApprovalMode.auto_review
    return CodexToolPlan(tuple(overrides), approval, tuple(reported), unremovable, ignored)


@dataclass
class CodexTurnOutcome:
    items: list[Any] = field(default_factory=list)
    usage: Any = None
    status: str | None = None
    error_message: str | None = None
    model_requests: int = 0
    cap_exceeded: bool = False
    stream_error: CodexError | None = None
    close_error: BaseException | None = None
    kept_errors: list[CodexError] = field(default_factory=list)
    turn_error: Any = None


async def read_codex_turn(
    handle: Any, *, max_turns: int | None, drain_seconds: float, outcome: CodexTurnOutcome | None = None
) -> CodexTurnOutcome:
    if outcome is None:
        outcome = CodexTurnOutcome()
    stream = handle.stream()
    last_total = 0
    deadline = None
    try:
        while True:
            try:
                if deadline is None:
                    event = await anext(stream)
                else:
                    remaining = max(0.0, deadline - asyncio.get_running_loop().time())
                    event = await asyncio.wait_for(anext(stream), timeout=remaining)
            except (StopAsyncIteration, TimeoutError):
                break
            except CodexError as exc:
                if outcome.cap_exceeded:
                    outcome.kept_errors.append(exc)
                else:
                    outcome.stream_error = exc
                break
            payload = event.payload
            if event.method == "item/completed" and getattr(payload, "turn_id", None) == handle.id:
                outcome.items.append(payload.item)
            elif event.method == "thread/tokenUsage/updated" and getattr(payload, "turn_id", None) == handle.id:
                outcome.usage = payload.token_usage
                total = UsageMetrics.from_codex(outcome.usage).total_tokens
                if total > last_total:
                    outcome.model_requests += 1
                    last_total = total
                if max_turns is not None and outcome.model_requests > max_turns and not outcome.cap_exceeded:
                    outcome.cap_exceeded = True
                    deadline = asyncio.get_running_loop().time() + drain_seconds
                    try:
                        await asyncio.wait_for(
                            handle.interrupt(), timeout=max(0.0, deadline - asyncio.get_running_loop().time())
                        )
                    except InvalidRequestError:
                        pass
                    except TimeoutError:
                        break
                    except CodexError as exc:
                        logger.warning("Codex interrupt failed (%s)", exception_summary(exc))
                        outcome.kept_errors.append(exc)
                        break
            elif event.method == "turn/completed" and getattr(payload.turn, "id", None) == handle.id:
                outcome.status = _enum_value(payload.turn.status)
                error = getattr(payload.turn, "error", None)
                outcome.error_message = getattr(error, "message", None)
                outcome.turn_error = error
    finally:
        try:
            await stream.aclose()
        except BaseException as exc:
            outcome.close_error = exc
            raise
    return outcome


def _exception_contexts(error: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__context__
    return chain


def _codex_final_answer(items: list[Any]) -> str | None:
    unknown_phase = None
    for item in reversed(items):
        root = getattr(item, "root", item)
        if _enum_value(getattr(root, "type", None)) != "agentMessage":
            continue
        phase = getattr(root, "phase", None)
        if phase is not None and _enum_value(phase) == "final_answer":
            return root.text
        if phase is None and unknown_phase is None:
            unknown_phase = root.text
    return unknown_phase


class CodexRunner(DecoratorSpanAgentRunner):
    """Run eval prompts through ``openai-codex`` with manual decorator spans."""

    sdk_name = SDK_NAME
    framework = CODEX_FRAMEWORK

    def _tool_name_resolver(self, run_result: AgentRunResult) -> ToolNameResolver:
        return ToolNameResolver("codex")

    def __init__(
        self,
        *,
        cwd: str | Path,
        mcp_servers: list[McpServerSpec] | None = None,
        allowed_builtin_tools: Iterable[str] | None = None,
        skills: Iterable[str] = (),
        max_turns: int | None = None,
        effort: str | None = None,
        sandbox: str = CODEX_SANDBOX_READ_ONLY,
        network_access: bool = False,
        keep_session: bool = False,
        gateway_base_url: str | None = None,
        gateway_token: str | None = None,
        gateway_headers: Mapping[str, str] | None = None,
        gateway_api_key_envs: Iterable[str] = (),
        env_policy: EnvConfig | None = None,
        codex_factory: Callable[[CodexConfig], Any] | None = None,
    ) -> None:
        super().__init__(
            cwd=cwd,
            mcp_servers=mcp_servers,
            allowed_builtin_tools=allowed_builtin_tools,
            skills=skills,
            max_turns=max_turns,
            effort=effort,
        )
        self.sandbox = sandbox
        self.network_access = network_access
        self.keep_session = keep_session
        self.gateway_base_url = gateway_base_url
        self.gateway_token = gateway_token
        self.gateway_headers = dict(gateway_headers or {})
        self.gateway_api_key_envs = tuple(gateway_api_key_envs)
        self.env_policy = env_policy or EnvConfig()
        self.agent_env_report = None
        self._codex_factory = codex_factory or AsyncCodex

    def _check_before_probe(self, trace_headers: Mapping[str, str]) -> None:
        codex_effort(self.effort)
        codex_sandbox_plan(self.sandbox, network_access=self.network_access)

    def _run_metadata(self) -> dict[str, Any]:
        plan = codex_tool_plan(self.allowed_builtin_tools, has_mcp_servers=bool(self.mcp_servers))
        metadata: dict[str, Any] = {"effort": self.effort} if self.effort is not None else {}
        metadata["codex_sandbox"] = self.sandbox
        if self.network_access:
            metadata["codex_network_access"] = True
        if self.keep_session:
            metadata["codex_keep_session"] = True
        if plan.unremovable:
            metadata["codex_unremovable_builtin_tools"] = list(plan.unremovable)
        if plan.ignored:
            metadata["codex_ignored_builtin_tools"] = list(plan.ignored)
        return metadata

    def _effective_builtin_tools(self) -> tuple[str, ...]:
        """Report the direct tools of the first model request for the pinned catalog."""
        return codex_tool_plan(self.allowed_builtin_tools, has_mcp_servers=bool(self.mcp_servers)).reported_tools

    async def _run_agent(
        self,
        *,
        model: ModelSpec,
        system_prompt: str,
        user_prompt: str,
        trace_headers: Mapping[str, str],
        progress: ProgressCallback | None,
    ) -> AgentRunResult:
        skill_names = stage_skills_for_codex(self.skills, self.cwd)
        plan = codex_tool_plan(self.allowed_builtin_tools, has_mcp_servers=bool(self.mcp_servers))
        if plan.ignored:
            logger.warning("Codex ignores built-in tool names: %s", ", ".join(plan.ignored))
        sandbox = codex_sandbox_plan(self.sandbox, network_access=self.network_access)
        overrides = _codex_mcp_config_overrides(self.mcp_servers, trace_headers)
        overrides.extend(self._gateway_config_overrides())
        overrides.extend(plan.config_overrides)
        overrides.extend(sandbox.config_overrides)
        launcher = find_launcher()
        if launcher is None:
            raise RuntimeError("agent environment launcher not found")
        config = CodexConfig(
            config_overrides=tuple(overrides), cwd=self.cwd, codex_bin=str(launcher[0]), env=self._codex_env()
        )
        thread_config: JsonObject | None = {"skill_approval": True} if skill_names else None
        result = CodexTurnOutcome()
        caught: BaseException | None = None
        thread_id = None
        turn_id = None
        reader_failure: BaseException | None = None
        stream_completed = False
        task = asyncio.current_task()
        entry_cancelling = task.cancelling() if task is not None else 0
        step = "codex could not start"
        try:
            async with self._codex_factory(config) as codex:
                step = "codex could not create the thread"
                thread = await codex.thread_start(
                    approval_mode=plan.approval_mode,
                    config=thread_config,
                    cwd=self.cwd,
                    developer_instructions=system_prompt,
                    ephemeral=not self.keep_session,
                    model=model.name,
                    sandbox=sandbox.thread_sandbox,
                )
                thread_id = getattr(thread, "id", None)
                await _notify(progress, f"{SDK_NAME}/{model.label}: thread {getattr(thread, 'id', '<unknown>')}")
                effort = codex_effort(self.effort)
                turn_kwargs: dict[str, Any] = {"effort": effort} if effort is not None else {}
                if sandbox.turn_sandbox is not None:
                    turn_kwargs["sandbox"] = sandbox.turn_sandbox
                step = "codex could not start the turn"
                handle = await thread.turn(
                    user_prompt,
                    approval_mode=plan.approval_mode,
                    cwd=self.cwd,
                    model=model.name,
                    **turn_kwargs,
                )
                turn_id = getattr(handle, "id", None)
                step = "codex turn stream failed"
                try:
                    await read_codex_turn(
                        handle, max_turns=self.max_turns, drain_seconds=INTERRUPT_DRAIN_SECONDS, outcome=result
                    )
                except BaseException as exc:
                    reader_failure = exc
                    raise
                stream_completed = True
                step = "codex could not stop"
        except BaseException as exc:
            caught = exc

        error = None
        if caught is not None:
            chain = _exception_contexts(caught)
            failure = next((item for item in chain if isinstance(item, Exception)), None)
            text = f"{step} ({exception_summary(failure)})" if failure is not None else step
            clause = self._report_codex_failure(
                model, text, result, thread_id, turn_id, failure, include_probe_only=failure is not None
            )
            if not isinstance(caught, Exception):
                raise safe_error(caught, RuntimeError)
            if task is not None and task.cancelling() > entry_cancelling:
                cancellation = next((item for item in chain if isinstance(item, asyncio.CancelledError)), None)
                raise safe_error(cancellation or asyncio.CancelledError(), RuntimeError)
            error = RuntimeError(text + clause)
            cleanup_failed = (
                stream_completed
                or caught is result.close_error
                or (reader_failure is not None and caught is not reader_failure)
            )
            if not cleanup_failed:
                raise error
        else:
            text = None
            if result.cap_exceeded:
                text = f"codex exceeded max_turns={self.max_turns}"
            elif result.stream_error is not None:
                text = f"codex turn stream failed ({exception_summary(result.stream_error)})"
            elif result.status is None:
                text = "turn completed event not received"
            elif result.status == "failed":
                text = "codex turn failed with status failed"
            elif result.status == "interrupted":
                text = "codex turn interrupted"
            if text is not None:
                clause = self._report_codex_failure(model, text, result, thread_id, turn_id, None)
                error = RuntimeError(text + clause)
        answer = str(_codex_final_answer(result.items) or "Codex did not produce a final response.")
        usage = UsageMetrics.from_codex(result.usage)
        segments = _codex_output_segments(result.items)
        tool_calls = [segment for segment in segments if isinstance(segment, AgentToolCall)]
        return AgentRunResult(answer=answer, usage=usage, tool_calls=tool_calls, segments=segments, error=error)

    def _report_codex_failure(
        self,
        model: ModelSpec,
        text: str,
        outcome: CodexTurnOutcome,
        thread_id: str | None,
        turn_id: str | None,
        failure: Exception | None,
        *,
        include_probe_only: bool = True,
    ) -> str:
        turn_error = outcome.turn_error
        fields = [
            (label, getattr(turn_error, name, None))
            for label, name in (
                ("message", "message"),
                ("additional details", "additional_details"),
                ("codex error info", "codex_error_info"),
                ("misalignment", "misalignment"),
            )
        ]
        fields = [(label, value) for label, value in fields if value is not None and value != ""]
        if not (
            failure
            or outcome.stream_error
            or outcome.kept_errors
            or fields
            or (include_probe_only and self._mcp_probe_notes)
        ):
            return ""
        path = self._write_codex_private_report(model, text, outcome, thread_id, turn_id, failure, fields)
        clause = f"; raw diagnostics in the private file {path}" if path else "; no private file was written"
        logger.error("Codex eval run failed: %s", text + clause)
        return clause

    def _write_codex_private_report(
        self,
        model: ModelSpec,
        text: str,
        outcome: CodexTurnOutcome,
        thread_id: str | None,
        turn_id: str | None,
        failure: Exception | None,
        fields: list[tuple[str, Any]],
    ) -> Path | None:
        try:
            name = f"codex-run-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{uuid.uuid4().hex[:8]}.log"
            lines = [
                "Raw diagnostics of a failed Codex run. They can hold credentials: keep this file private.",
                f"model: {model.label}",
                f"failed step: {text}",
                f"thread: {thread_id or 'none'}",
                f"turn: {turn_id or 'none'}",
                f"turn status: {outcome.status or 'none'}",
                f"model requests: {outcome.model_requests}",
            ]
            primary = failure or outcome.stream_error
            if primary is not None:
                lines.extend(
                    [
                        "",
                        "== error (type, message, traceback and cause chain) ==",
                        "".join(traceback.format_exception(primary))[:CODEX_REPORT_VALUE_MAX_CHARS],
                    ]
                )
            if fields:
                lines.extend(["", "== provider message of the failed turn =="])
                for label, value in fields:
                    rendered = value if isinstance(value, str) else json_dumps_compact(json_safe(value))
                    lines.append(f"{label}: {rendered[:CODEX_REPORT_VALUE_MAX_CHARS]}")
            others = list(outcome.kept_errors)
            if outcome.stream_error is not None and outcome.stream_error is not primary:
                others.insert(0, outcome.stream_error)
            if others or self._mcp_probe_notes:
                lines.extend(["", "== other values kept out of the error, the logs and the spans =="])
                lines.extend(
                    "".join(traceback.format_exception(item))[:CODEX_REPORT_VALUE_MAX_CHARS] for item in others
                )
                lines.extend(note[:CODEX_REPORT_VALUE_MAX_CHARS] for note in self._mcp_probe_notes)
            fd, path = open_private_report(name)
            with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as handle:
                handle.write("\n".join(lines) + "\n")
            return path
        except Exception:  # noqa: BLE001 - report failures must not hide the run failure
            logger.warning("Unable to write the private report of the failed Codex run", exc_info=False)
            return None

    def _codex_env(self) -> dict[str, str]:
        """Build the Codex subprocess env (gateway wiring + CODEX_HOME isolation).

        Hermeticity: Codex reads MCP servers (and all other global config) from
        ``$CODEX_HOME/config.toml`` (default ``~/.codex``), so an operator's
        ambient servers would leak into runs — the Codex analog of the leak
        Claude's ``strict_mcp_config`` prevents. We therefore **always** isolate
        ``CODEX_HOME`` to a fresh, empty per-run dir under ``cwd`` so no global
        config ever loads.

        Auth is preserved across both paths:

        - **env auth** (a resolved gateway token or an ``OPENAI_API_KEY`` in the
          environment) is carried through and used directly.
        - otherwise we seed only ``auth.json`` into the isolated home, copied from
          the operator's real ``CODEX_HOME``, so ``codex login`` keeps working
          **without** inheriting the global ``config.toml``. We copy (not symlink)
          so token-refresh writes stay in the throwaway dir and never mutate the
          operator's auth state.

        Repo-scoped ``<cwd>/.codex/config.toml`` is **not** read by Codex for MCP
        servers (verified), so there is nothing to discover there.
        """
        codex_home = Path(self.cwd) / ISOLATED_CODEX_HOME_DIRNAME
        codex_home.mkdir(parents=True, exist_ok=True)
        runner_values = {"CODEX_HOME": str(codex_home)}
        if self.gateway_base_url:
            runner_values["OPENAI_BASE_URL"] = self.gateway_base_url
            if self.gateway_token:
                runner_values["OPENAI_API_KEY"] = self.gateway_token
        resolved = resolve(
            os.environ,
            provider="openai",
            gateway_credential=bool(self.gateway_base_url and self.gateway_token),
            gateway_names=self.gateway_api_key_envs,
            allow=self.env_policy.allow,
            deny=self.env_policy.deny,
            set_values=self.env_policy.set,
            runner_values=runner_values,
        )
        has_env_auth = bool(resolved.env.get("OPENAI_API_KEY"))
        if not has_env_auth:
            operator_auth = self._operator_codex_home() / "auth.json"
            if operator_auth.is_file():
                shutil.copyfile(operator_auth, codex_home / "auth.json")
        path_dir = bundled_path_dir()
        if path_dir is not None:
            path = resolved.env.get("PATH", "")
            bundled = str(path_dir)
            runner_values["PATH"] = os.pathsep.join(
                [bundled, *(part for part in path.split(os.pathsep) if part and part != bundled)]
            )
        resolved = resolve(
            os.environ,
            provider="openai",
            gateway_credential=bool(self.gateway_base_url and self.gateway_token),
            gateway_names=self.gateway_api_key_envs,
            allow=self.env_policy.allow,
            deny=self.env_policy.deny,
            set_values=self.env_policy.set,
            runner_values=runner_values,
        )
        self.agent_env_report = resolved.report
        env = sdk_environment(self.env_policy.set, runner_values, windows=os.name == "nt")
        env[LAUNCH_VARIABLE] = launch_spec(
            version=importlib.metadata.version("airedale"),
            target=[str(bundled_codex_path())],
            keep=resolved.keep,
            rules=resolved.rules,
        )
        # Keep the throwaway home out of the agent's untracked-changes view when
        # the workspace is a git worktree (no-op in a bare temp dir).
        exclude_paths_from_git(self.cwd, [ISOLATED_CODEX_HOME_DIRNAME])
        return env

    @staticmethod
    def _operator_codex_home() -> Path:
        """Resolve the operator's real CODEX_HOME (``$CODEX_HOME`` or ``~/.codex``)."""
        return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))

    def _gateway_config_overrides(self) -> list[str]:
        if not self.gateway_base_url:
            return []
        from airedale.mcp import _toml_key_path, _toml_value

        prefix = _toml_key_path("model_providers", CODEX_GATEWAY_PROVIDER_ID)
        overrides = [
            f"{prefix}.name={_toml_value(CODEX_GATEWAY_PROVIDER_ID)}",
            f"{prefix}.base_url={_toml_value(self.gateway_base_url)}",
            f"{prefix}.env_key={_toml_value('OPENAI_API_KEY')}",
            f"model_provider={_toml_value(CODEX_GATEWAY_PROVIDER_ID)}",
        ]
        if self.gateway_headers:
            overrides.append(f"{prefix}.http_headers={_toml_value(dict(self.gateway_headers))}")
        return overrides


def _codex_mcp_config_overrides(servers: Iterable[McpServerSpec], trace_headers: Mapping[str, str]) -> list[str]:
    overrides: list[str] = []
    for server in servers:
        overrides.extend(server.to_codex_config_overrides(trace_headers))
    return overrides


# --------------------------------------------------------------------------- #
# Output-segment extraction
# --------------------------------------------------------------------------- #
# Codex returns an ordered ``ThreadItem`` list covering every turn event: model
# reasoning, plan updates, built-in tool activity (shell command execution, file
# patches, web search), MCP/dynamic/collab tool calls, and the final assistant
# message. Only a subset was captured before, so runs that used only Codex's
# built-in tools (e.g. shelling into a checkout) reported no tool activity at
# all. We now walk the items **in order** and normalize each recognized type
# into either an ``AgentToolCall`` (tool spans + transcript) or an
# ``AgentThought`` (reasoning/plan, surfaced as assistant messages the way the
# native Claude integration surfaces ``ThinkingBlock`` content). Item types with
# no reporting analog (user message, hook prompt, agent message, image view,
# review-mode markers, compaction) are intentionally skipped: the final agent
# message is already carried as the run's ``answer``.
def _codex_output_segments(items: Iterable[Any]) -> list[AgentOutputSegment]:
    segments: list[AgentOutputSegment] = []
    for item in items:
        root = getattr(item, "root", item)
        builder = _CODEX_SEGMENT_BUILDERS.get(_enum_value(getattr(root, "type", None)))
        if builder is None:
            continue
        segment = builder(root)
        if segment is not None:
            segments.append(segment)
    return segments


def _codex_command_tool_call(item: Any) -> AgentToolCall:
    """Normalize a built-in shell (``commandExecution``) item into a tool call."""
    exit_code = getattr(item, "exit_code", None)
    status = _enum_value(getattr(item, "status", None))
    if status in {"failed", "declined"}:
        error = status
    elif isinstance(exit_code, int) and exit_code != 0:
        error = f"exit_code={exit_code}"
    else:
        error = None
    return AgentToolCall(
        name="shell",
        arguments={"command": str(getattr(item, "command", "") or ""), "cwd": str(getattr(item, "cwd", "") or "")},
        result=getattr(item, "aggregated_output", None),
        error=error,
        metadata={
            "source": SDK_NAME,
            "tool_id": getattr(item, "id", None),
            "status": status,
            "exit_code": exit_code,
            "duration_ms": getattr(item, "duration_ms", None),
            "command_source": _enum_value(getattr(item, "source", None)),
        },
    )


def _codex_file_change_tool_call(item: Any) -> AgentToolCall:
    """Normalize a built-in file-patch (``fileChange``) item into a tool call."""
    changes = getattr(item, "changes", []) or []
    rendered = [
        {
            "path": getattr(change, "path", None),
            "kind": _codex_patch_change_kind(getattr(change, "kind", None)),
            "diff": getattr(change, "diff", None),
        }
        for change in changes
    ]
    status = _enum_value(getattr(item, "status", None))
    return AgentToolCall(
        name="apply_patch",
        arguments={"changes": [{"path": change["path"], "kind": change["kind"]} for change in rendered]},
        result=rendered,
        error=(status if status in {"failed", "declined"} else None),
        metadata={
            "source": SDK_NAME,
            "tool_id": getattr(item, "id", None),
            "status": status,
            "file_count": len(rendered),
        },
    )


def _codex_web_search_tool_call(item: Any) -> AgentToolCall:
    """Normalize a built-in ``webSearch`` item into a tool call."""
    action = getattr(item, "action", None)
    return AgentToolCall(
        name="web_search",
        arguments={"query": str(getattr(item, "query", "") or "")},
        result=action if action is not None else None,
        error=None,
        metadata={"source": SDK_NAME, "tool_id": getattr(item, "id", None)},
    )


def _codex_reasoning_thought(item: Any) -> AgentThought | None:
    """Normalize a ``reasoning`` item into an ``AgentThought`` (or drop if empty).

    Codex exposes the human-readable reasoning ``summary``; the fuller ``content``
    is often omitted/encrypted, so we prefer ``summary`` and fall back to
    ``content``.
    """
    text = _codex_join_text(getattr(item, "summary", None) or getattr(item, "content", None))
    return AgentThought(text=text, kind="reasoning") if text else None


def _codex_plan_thought(item: Any) -> AgentThought | None:
    """Normalize a ``plan`` item into an ``AgentThought`` (or drop if empty)."""
    text = str(getattr(item, "text", "") or "").strip()
    return AgentThought(text=text, kind="plan") if text else None


def _codex_join_text(value: Any) -> str:
    """Join a Codex text field (``str`` or ``list[str]``) into a single string."""
    if value is None:
        return ""
    parts = [value] if isinstance(value, str) else list(value)
    return "\n\n".join(chunk for chunk in (str(part).strip() for part in parts) if chunk)


def _codex_patch_change_kind(kind: Any) -> str:
    """Extract the change kind (``add`` / ``delete`` / ``update``) from a ``FileUpdateChange``.

    ``FileUpdateChange.kind`` is a ``PatchChangeKind`` — a pydantic ``RootModel``
    whose ``root`` carries the discriminating ``type`` literal — not a plain enum,
    so ``_enum_value`` alone would stringify the whole model.
    """
    root = getattr(kind, "root", kind)
    return _enum_value(getattr(root, "type", root))


def _codex_mcp_tool_call(item: Any) -> AgentToolCall:
    server = str(getattr(item, "server", "unknown"))
    tool = str(getattr(item, "tool", "unknown"))
    failed = getattr(item, "error", None) is not None or _enum_value(getattr(item, "status", None)) == "failed"
    return AgentToolCall(
        name=f"mcp.{server}.{tool}",
        mcp_identity=(server, tool) if server and tool else None,
        arguments=getattr(item, "arguments", {}) or {},
        result=getattr(item, "result", None),
        error="mcp_tool_failed" if failed else None,
        metadata={
            "source": SDK_NAME,
            "tool_id": getattr(item, "id", None),
            "server": server,
            "tool": tool,
            "status": _enum_value(getattr(item, "status", None)),
            "duration_ms": getattr(item, "duration_ms", None),
        },
    )


def _codex_collab_agent_tool_call(item: Any) -> AgentToolCall:
    status = _enum_value(getattr(item, "status", None))
    return AgentToolCall(
        name=f"codex.collab_agent.{_enum_value(getattr(item, 'tool', 'unknown'))}",
        arguments={"prompt": getattr(item, "prompt", None)},
        result={"receiver_thread_ids": getattr(item, "receiver_thread_ids", [])},
        error=("collab_agent_failed" if status == "failed" else None),
        metadata={
            "source": SDK_NAME,
            "tool_id": getattr(item, "id", None),
            "status": _enum_value(getattr(item, "status", None)),
            "model": getattr(item, "model", None),
            "sender_thread_id": getattr(item, "sender_thread_id", None),
        },
    )


def _codex_dynamic_tool_call(item: Any) -> AgentToolCall:
    status = _enum_value(getattr(item, "status", None))
    failed = getattr(item, "success", None) is False or status == "failed"
    return AgentToolCall(
        name=f"codex.dynamic_tool.{getattr(item, 'tool', 'unknown')}",
        arguments=getattr(item, "arguments", {}) or {},
        result=getattr(item, "content_items", None),
        error=("dynamic_tool_failed" if failed else None),
        metadata={
            "source": SDK_NAME,
            "tool_id": getattr(item, "id", None),
            "namespace": getattr(item, "namespace", None),
            "status": _enum_value(getattr(item, "status", None)),
            "duration_ms": getattr(item, "duration_ms", None),
        },
    )


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


# Dispatch table mapping a ``ThreadItem`` ``type`` to its segment builder. Each
# builder returns an ``AgentOutputSegment`` (or ``None`` to skip an empty item).
_CODEX_SEGMENT_BUILDERS: dict[str, Callable[[Any], AgentOutputSegment | None]] = {
    "mcpToolCall": _codex_mcp_tool_call,
    "collabAgentToolCall": _codex_collab_agent_tool_call,
    "dynamicToolCall": _codex_dynamic_tool_call,
    "commandExecution": _codex_command_tool_call,
    "fileChange": _codex_file_change_tool_call,
    "webSearch": _codex_web_search_tool_call,
    "reasoning": _codex_reasoning_thought,
    "plan": _codex_plan_thought,
}
