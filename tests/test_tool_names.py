# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for canonical tool names."""

from __future__ import annotations

from typing import Literal

import pytest

from airedale.tool_names import ToolNameResolver, claude_recorded_mcp_name, is_valid_tool_rule


@pytest.mark.parametrize(
    ("engine", "canonical", "names"),
    [
        ("claude", "tool.shell", ("Bash", "BashOutput", "KillShell")),
        ("claude", "tool.file_read", ("Read", "NotebookRead")),
        ("claude", "tool.file_change", ("Write", "Edit", "MultiEdit", "NotebookEdit")),
        ("claude", "tool.file_search", ("Grep", "Glob", "LS")),
        ("claude", "tool.web", ("WebSearch", "WebFetch")),
        ("claude", "tool.subagent", ("Task", "Agent", "claude.nested_agent")),
        ("codex", "tool.shell", ("shell",)),
        ("codex", "tool.file_change", ("apply_patch",)),
        ("codex", "tool.web", ("web_search",)),
        ("pi", "tool.shell", ("bash", "powershell")),
        ("pi", "tool.file_read", ("read",)),
        ("pi", "tool.file_change", ("write", "edit")),
        ("pi", "tool.file_search", ("grep", "find", "ls")),
    ],
)
def test_builtin_names_per_engine(engine, canonical, names):
    resolver = ToolNameResolver(engine)
    for name in names:
        assert resolver.canonical(name) == canonical


@pytest.mark.parametrize(("engine", "name"), [("pi", "Write"), ("codex", "bash"), ("claude", "shell")])
def test_names_of_another_engine_are_not_mapped(engine, name):
    assert ToolNameResolver(engine).canonical(name) is None


def test_prefix_and_unmapped_names():
    assert ToolNameResolver("codex").canonical("codex.collab_agent.spawn_agent") == "tool.subagent"
    cases: tuple[tuple[Literal["claude", "codex", "pi"], str], ...] = (
        ("codex", "codex.dynamic_tool.x"),
        ("claude", "claude_tool"),
        ("pi", "unknown"),
        ("pi", "codemode"),
        ("pi", "list_mcp_resources"),
    )
    for engine, name in cases:
        assert ToolNameResolver(engine).canonical(name) is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [("", ""), ("Bash", "Bash"), ("mcp__a", "mcp__a"), ("mcp__a__b__c", "mcp.a.b__c")],
)
def test_claude_recorded_mcp_name_is_unchanged(name, expected):
    assert claude_recorded_mcp_name(name) == expected


@pytest.mark.parametrize(
    ("servers", "name", "expected"),
    [
        ({"a__b": None}, "mcp.a.b__c", "mcp.a__b.*"),
        ({"my.srv": None}, "mcp.my_srv.t", "mcp.my.srv.*"),
        ({"a": None, "a__b": None}, "mcp.a.b__c", "mcp.*"),
        ({}, "mcp.a.b", "mcp.*"),
    ],
)
def test_claude_mcp_names(servers, name, expected):
    assert ToolNameResolver("claude", servers).canonical(name) == expected


def test_codex_mcp_identity():
    assert ToolNameResolver("codex").canonical("mcp.docs-api.get-page", ("docs-api", "get-page")) == (
        "mcp.docs-api.get-page"
    )


@pytest.mark.parametrize(("rule", "valid"), [("", True), ("tool.shell", True), ("tool.*", True), ("tool.x*", False)])
def test_tool_rule_validation(rule, valid):
    assert is_valid_tool_rule(rule) is valid
