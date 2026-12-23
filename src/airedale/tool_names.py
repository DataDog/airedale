# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Keep raw names usable across engine-specific tool formats."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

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
    """Raw names stay open; only Airedale's namespace is validated."""
    if not rule.startswith("tool."):
        return True
    if rule.endswith("*"):
        prefix = rule[:-1]
        return any(name.startswith(prefix) for name in CANONICAL_TOOL_NAMES)
    return rule in CANONICAL_TOOL_NAMES


def claude_recorded_mcp_name(name: str) -> str:
    """Preserve Claude's existing raw-name format for rule matching."""
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3:
            return f"mcp.{parts[1]}.{parts[2]}"
    return name


class ToolNameResolver:
    """Avoid exact MCP names when ownership is ambiguous."""

    def __init__(
        self,
        engine: Literal["claude", "codex", "pi"],
        mcp_tools: Mapping[str, Sequence[str] | None] | None = None,
    ) -> None:
        if engine not in _BUILTINS:
            raise ValueError("unknown tool name engine")
        self._engine = engine
        self._claude_prefixes: dict[str, frozenset[str]] = {}
        self._pi_prefixes: dict[str, str] = {}
        self._pi_known: set[str] = set()
        self._pi_owners: dict[str, set[tuple[str, str]]] = {}
        if engine == "pi":
            from airedale.mcp import PI_MAX_TOOL_NAME_LENGTH, _pi_hashed_tool_name, _pi_plain_tool_name

            for server, tools in (mcp_tools or {}).items():
                self._pi_prefixes[server] = _pi_plain_tool_name(server, "")
                if tools:
                    self._pi_known.add(server)
                    for tool in tools:
                        plain = _pi_plain_tool_name(server, tool)
                        hashed = _pi_hashed_tool_name(server, tool)
                        regular = plain if len(plain) <= PI_MAX_TOOL_NAME_LENGTH else hashed
                        for candidate in (regular, hashed):
                            self._pi_owners.setdefault(candidate, set()).add((server, tool))
        if engine == "claude":
            for server in mcp_tools or {}:
                safe = re.sub(r"[^A-Za-z0-9_-]", "_", server)
                self._claude_prefixes[server] = frozenset(
                    claude_recorded_mcp_name(f"mcp__{form}__") for form in (server, safe)
                )

    def canonical(self, name: str, mcp_identity: tuple[str, str] | None = None) -> str | None:
        """Use broader MCP names when the available evidence is incomplete."""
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
        if self._engine == "pi" and name.startswith("mcp__"):
            from airedale.mcp import _pi_hashed_tool_name, pi_mcp_tool_name

            if mcp_identity is not None and all(mcp_identity):
                server, tool = mcp_identity
                if name in (pi_mcp_tool_name(server, tool), _pi_hashed_tool_name(server, tool)):
                    return f"mcp.{server}.{tool}"
            hash_prefix = name[:-9] if re.search(r"_[0-9a-f]{8}$", name) else None
            candidate_count = 0
            candidate_server = ""
            all_known = True
            for server, prefix in self._pi_prefixes.items():
                if name.startswith(prefix) or (hash_prefix is not None and prefix.startswith(hash_prefix)):
                    candidate_count += 1
                    candidate_server = server
                    all_known = all_known and server in self._pi_known
            owners = self._pi_owners.get(name)
            if owners is not None and len(owners) == 1 and candidate_count and all_known:
                server, tool = next(iter(owners))
                return f"mcp.{server}.{tool}"
            if candidate_count == 1:
                return f"mcp.{candidate_server}.*"
            return "mcp.*"
        if self._engine == "claude" and name.startswith("mcp."):
            matched_server = None
            for server, prefixes in self._claude_prefixes.items():
                if any(name.startswith(p) for p in prefixes):
                    if matched_server is not None:
                        return "mcp.*"
                    matched_server = server
            return f"mcp.{matched_server}.*" if matched_server is not None else "mcp.*"
        return None
