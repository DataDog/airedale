# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Harness layer: provider-native agent SDK runners.

``create_runner`` selects the engine from the scenario ``harness`` and the model
provider: for ``harness = "native"`` (the default) the Claude Agent SDK runs
``anthropic`` models and OpenAI Codex runs ``openai`` models; for
``harness = "pi"`` the pi coding agent runs every model. It builds the MCP server specs and
gateway wiring from config, and returns a ready-to-run :class:`AgentRunner`.
``mcp_system_prompt`` returns a domain-neutral system prompt instructing the
model to prefer the available MCP tools/skills over answering from memory.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

from airedale.config import ConfigError
from airedale.config.experiment import HARNESS_PI
from airedale.gateway import resolve_provider_config
from airedale.harness.base import (
    AgentRunner,
    AgentRunResult,
    AgentToolCall,
    ProgressCallback,
)
from airedale.harness.claude import ClaudeRunner
from airedale.harness.codex import CodexRunner, codex_effort, codex_sandbox_plan
from airedale.harness.pi import PiRunner
from airedale.mcp import McpServerSpec, discover_claude_project_mcp_servers

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from airedale.config.experiment import ScenarioConfig
    from airedale.config.gateway import GatewayConfig
    from airedale.types import ModelSpec

__all__ = [
    "AgentRunner",
    "AgentRunResult",
    "AgentToolCall",
    "ClaudeRunner",
    "CodexRunner",
    "Engine",
    "PiRunner",
    "ProgressCallback",
    "check_cell_for_codex",
    "check_scenario_for_pi",
    "create_runner",
    "mcp_system_prompt",
    "runner_engine",
]


Engine = Literal["pi", "claude", "codex"]


def runner_engine(model: ModelSpec, scenario: ScenarioConfig) -> Engine:
    """Keep runner creation and pre-matrix validation on the same engine rule."""
    if scenario.harness == HARNESS_PI:
        return "pi"
    return "claude" if model.provider == "anthropic" else "codex"


def create_runner(
    model: ModelSpec,
    *,
    scenario: ScenarioConfig,
    gateway: GatewayConfig | None,
    cwd: str,
) -> AgentRunner:
    """Build the provider-appropriate :class:`AgentRunner` for one cell.

    MCP server specs are derived from ``scenario.mcp_servers`` merged with any
    project-level servers discovered in ``cwd`` (always-on, harness-specific;
    scenario-configured servers win on name collision). Gateway config is
    resolved per provider. ``cwd`` is the per-run working directory, owned by the
    caller (the ``WorkspaceManager``).
    """
    engine = runner_engine(model, scenario)
    scenario_specs = [McpServerSpec.from_config(server) for server in scenario.mcp_servers]
    skills = list(scenario.skills)
    allowed_builtin_tools = scenario.allowed_builtin_tools

    if engine == "pi":
        # Pi reads a repo's `.pi/mcp.json` itself (project trust is approved),
        # and does not read `.mcp.json`; so no project discovery here.
        resolved = resolve_provider_config(model.provider, gateway)
        provider_config = gateway.get(model.provider) if gateway is not None else None
        return PiRunner(
            mcp_servers=scenario_specs,
            allowed_builtin_tools=allowed_builtin_tools,
            skills=skills,
            max_turns=scenario.max_turns,
            effort=scenario.effort,
            cwd=cwd,
            gateway_base_url=resolved.base_url,
            gateway_headers=resolved.headers,
            gateway_bearer_token=resolved.bearer_token,
            gateway_api_key=resolved.api_key,
            gateway_api_key_env=provider_config.api_key_env if provider_config is not None else None,
            other_gateway_api_key_envs=[
                config.api_key_env
                for name, config in (gateway.providers.items() if gateway is not None else ())
                if name != model.provider and config.api_key_env
            ],
            pi_models=provider_config.pi_models if provider_config is not None else (),
            env_policy=scenario.env,
        )

    mcp_servers = _merge_project_mcp_servers(engine, scenario_specs, cwd=cwd)

    if engine == "claude":
        resolved = resolve_provider_config("anthropic", gateway)
        provider_config = gateway.get("anthropic") if gateway is not None else None
        credentials_helper = provider_config.credentials_helper if provider_config is not None else None
        return ClaudeRunner(
            mcp_servers=mcp_servers,
            allowed_builtin_tools=allowed_builtin_tools,
            skills=skills,
            max_turns=scenario.max_turns,
            effort=scenario.effort,
            cwd=cwd,
            gateway_base_url=resolved.base_url,
            gateway_headers=resolved.headers,
            gateway_credentials_helper=credentials_helper,
            gateway_api_key=resolved.api_key,
            gateway_api_key_envs=[
                config.api_key_env
                for config in (gateway.providers.values() if gateway is not None else ())
                if config.api_key_env
            ],
            env_policy=scenario.env,
        )

    resolved = resolve_provider_config("openai", gateway)
    return CodexRunner(
        mcp_servers=mcp_servers,
        allowed_builtin_tools=allowed_builtin_tools,
        skills=skills,
        max_turns=scenario.max_turns,
        effort=scenario.effort,
        sandbox=scenario.codex_sandbox,
        network_access=scenario.codex_network_access,
        keep_session=scenario.codex_keep_session,
        cwd=cwd,
        gateway_base_url=resolved.base_url,
        gateway_token=resolved.bearer_token or resolved.api_key,
        gateway_headers=resolved.headers,
        gateway_api_key_envs=[
            config.api_key_env
            for config in (gateway.providers.values() if gateway is not None else ())
            if config.api_key_env
        ],
        env_policy=scenario.env,
    )


def check_scenario_for_pi(scenario: ScenarioConfig) -> None:
    """Raise :class:`ConfigError` when a ``pi`` scenario cannot run, by what the scenario says alone.

    The experiment calls this for each selected scenario before it starts a managed MCP server (which a refused run
    would have started for nothing). The checks that need the repo of a run (its ``.pi/mcp.json``, its skills) are
    done by the run. Another harness: nothing to check.
    """
    if scenario.harness != HARNESS_PI:
        return
    specs = [McpServerSpec.from_config(server) for server in scenario.mcp_servers]
    runner = PiRunner(
        cwd=".",
        mcp_servers=specs,
        skills=list(scenario.skills),
        allowed_builtin_tools=scenario.allowed_builtin_tools,
        pi_command=["pi"],
    )
    try:
        runner.check_scenario()
    except ValueError as error:
        raise ConfigError(f"Scenario '{scenario.name}' cannot run with pi: {error}") from error


def check_cell_for_codex(model: ModelSpec, scenario: ScenarioConfig) -> None:
    """Raise ConfigError without I/O, so dry runs can check the configuration."""
    if runner_engine(model, scenario) != "codex":
        return
    try:
        codex_effort(scenario.effort)
        codex_sandbox_plan(scenario.codex_sandbox, network_access=scenario.codex_network_access)
    except ValueError as error:
        raise ConfigError(
            f"Scenario '{scenario.name}' cannot run with Codex for model '{model.label}': {error}"
        ) from error


def _merge_project_mcp_servers(engine: Engine, scenario_specs: list[McpServerSpec], *, cwd: str) -> list[McpServerSpec]:
    """Merge scenario MCP servers with project-discovered ones (scenario wins).

    Discovery is harness-specific: Claude reads ``<cwd>/.mcp.json``; Codex does
    not use ``.mcp.json`` (its servers come from ``$CODEX_HOME/config.toml``), so
    its discovery is empty pending verification of any repo-committed file.
    """
    discovered = discover_claude_project_mcp_servers(cwd) if engine == "claude" else []

    scenario_names = {spec.name for spec in scenario_specs}
    merged = list(scenario_specs)
    for spec in discovered:
        if spec.name in scenario_names:
            logger.warning("Project MCP server '%s' shadowed by scenario-configured server of the same name", spec.name)
            continue
        merged.append(spec)
    return merged


def mcp_system_prompt() -> str:
    """Return a domain-neutral system prompt for MCP/skill-aware runs.

    The prompt instructs the model to inspect the tools and skills exposed by its
    runtime and to use the available MCP server tools (and skills) to gather
    current, source-backed evidence rather than answering from memory whenever
    relevant tools exist.
    """
    return """
You are answering a question through an agentic runtime. Before answering,
inspect the capabilities exposed by your runtime and use the available skills,
MCP server tools, and other read-only tools to gather current, source-backed
evidence.

When the question concerns information that an available MCP server tool can
retrieve, you MUST call at least one relevant MCP server tool before producing a
final answer, even if you believe you already know the answer. Skills can help
you decide how to work, but they do not replace calling the relevant MCP server
tools when those tools cover the question. If no relevant MCP server tool is
available or all such tool calls fail, say so explicitly instead of answering
from memory.

Do not treat the local workspace as authoritative source material: the working
directory may be a blank temporary directory, so local Read, Grep, Glob, or LS
results are only runtime/workspace context. Prefer MCP-backed tools and relevant
skills over memory, generic web searches, or local workspace inspection. Choose
only tools or skills that are actually available in the current runtime; do not
call tools by names that are not exposed. Synthesize a concise final answer from
the gathered evidence.
""".strip()
