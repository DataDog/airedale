# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Canonical names for tools recorded by each harness."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Literal

CANONICAL_TOOL_NAMES = frozenset(
    {"tool.shell", "tool.file_read", "tool.file_change", "tool.file_search", "tool.web", "tool.subagent"}
)

_BUILTINS = {
    "claude": {
        **dict.fromkeys(("Bash", "BashOutput", "KillShell"), "tool.shell"),
        **dict.fromkeys(("Read", "NotebookRead"), "tool.file_read"),
        **dict.fromkeys(("Write", "Edit", "MultiEdit", "NotebookEdit"), "tool.file_change"),
        **dict.fromkeys(("Grep", "Glob", "LS"), "tool.file_search"),
        **dict.fromkeys(("WebSearch", "WebFetch"), "tool.web"),
        **dict.fromkeys(("Task", "Agent", "claude.nested_agent"), "tool.subagent"),
    },
    "codex": {"shell": "tool.shell", "apply_patch": "tool.file_change", "web_search": "tool.web"},
    "pi": {
        **dict.fromkeys(("bash", "powershell"), "tool.shell"),
        "read": "tool.file_read",
        **dict.fromkeys(("write", "edit"), "tool.file_change"),
        **dict.fromkeys(("grep", "find", "ls"), "tool.file_search"),
    },
}


def is_valid_tool_rule(rule: str) -> bool:
    """Check rules in the canonical built-in namespace."""
    if not rule.startswith("tool."):
        return True
    if rule.endswith("*"):
        prefix = rule[:-1]
        return any(name.startswith(prefix) for name in CANONICAL_TOOL_NAMES)
    return rule in CANONICAL_TOOL_NAMES


def claude_recorded_mcp_name(name: str) -> str:
    """Convert Claude's MCP name to its recorded form."""
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3:
            return f"mcp.{parts[1]}.{parts[2]}"
    return name


class ToolNameResolver:
    """Resolve recorded names using the engine and known MCP servers."""

    def __init__(
        self,
        engine: Literal["claude", "codex", "pi"],
        mcp_tools: Mapping[str, Sequence[str] | None] | None = None,
    ) -> None:
        if engine not in _BUILTINS:
            raise ValueError("unknown tool name engine")
        self._engine = engine
        self._claude_prefixes: dict[str, frozenset[str]] = {}
        if engine == "claude":
            for server in mcp_tools or {}:
                safe = re.sub(r"[^A-Za-z0-9_-]", "_", server)
                self._claude_prefixes[server] = frozenset(
                    claude_recorded_mcp_name(f"mcp__{form}__") for form in (server, safe)
                )

    def canonical(self, name: str, mcp_identity: tuple[str, str] | None = None) -> str | None:
        """Return the canonical name supported by the recorded information."""
        builtin = _BUILTINS[self._engine].get(name)
        if builtin is not None:
            return builtin
        if self._engine == "codex":
            if name.startswith("codex.collab_agent."):
                return "tool.subagent"
            if name.startswith("mcp."):
                if mcp_identity is not None and all(mcp_identity):
                    return f"mcp.{mcp_identity[0]}.{mcp_identity[1]}"
                return "mcp.*"
        if self._engine == "claude" and name.startswith("mcp."):
            servers = [
                server for server, prefixes in self._claude_prefixes.items() if any(name.startswith(p) for p in prefixes)
            ]
            return f"mcp.{servers[0]}.*" if len(servers) == 1 else "mcp.*"
        return None
