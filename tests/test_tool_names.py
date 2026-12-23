# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import pytest

from airedale.mcp import _pi_hashed_tool_name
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


def test_tool_call_records_adds_only_canonical_name():
    from airedale.harness.base import AgentToolCall, tool_call_records

    call = AgentToolCall(name="shell", mcp_identity=("server", "tool"))
    assert tool_call_records([call], ToolNameResolver("codex")) == [call.to_record() | {"canonical_name": "tool.shell"}]
    assert tool_call_records([], ToolNameResolver("codex")) == []


def test_pi_report_gives_the_exact_name():
    resolver = ToolNameResolver("pi")
    assert resolver.canonical("mcp__docs_api__get_page", ("docs-api", "get-page")) == "mcp.docs-api.get-page"


def test_pi_report_that_disagrees_is_ignored():
    resolver = ToolNameResolver("pi", {"docs-api": None})
    assert resolver.canonical("mcp__docs_api__get_page", ("docs-api", "other")) == "mcp.docs-api.*"


def test_pi_report_with_a_hash_name():
    name = _pi_hashed_tool_name("docs-api", "get-page")
    assert ToolNameResolver("pi").canonical(name, ("docs-api", "get-page")) == "mcp.docs-api.get-page"


def test_pi_reference_names_never_name_another_pair():
    fixture = json.loads((Path(__file__).parent / "fixtures/pi_reference/names.json").read_text())
    for request, versions in fixture["cases"].items():
        case = json.loads(request)
        resolver = ToolNameResolver("pi", dict(case["servers"]))
        for records in versions.values():
            for record in records:
                server, tool = record["server"], record["tool"]
                assert resolver.canonical(record["name"]) in {f"mcp.{server}.{tool}", f"mcp.{server}.*", "mcp.*"}


def test_pi_owners_on_two_servers():
    catalog = {"a": ["b__c", "b--c"], "a__b": ["c_01b8a75b"]}
    resolver = ToolNameResolver("pi", catalog)
    assert resolver.canonical("mcp__a__b__c_01b8a75b") == "mcp.*"
    assert resolver.canonical(_pi_hashed_tool_name("a", "b--c")) == "mcp.a.b--c"
    resolver = ToolNameResolver("pi", {"a": catalog["a"], "a__b": None})
    assert resolver.canonical("mcp__a__b__c_01b8a75b") == "mcp.*"


def test_pi_server_known_tool_not_known():
    from ddtrace.llmobs import EvaluatorContext, EvaluatorResult

    from airedale.config.experiment import ToolCallsEvaluatorConfig
    from airedale.scoring.deterministic import build_evaluator

    name = "mcp__docs_api__get_page"
    canonical = ToolNameResolver("pi", {"docs-api": None}).canonical(name)
    assert canonical == "mcp.docs-api.*"
    rules = ("mcp.docs-api.get-page", "mcp.docs-api.get_page", "mcp.docs-api.get*", "mcp.docs-api.*")
    config = ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", require=rules)
    result = build_evaluator(config).evaluate(
        EvaluatorContext(input_data={}, output_data={"tool_calls": [{"name": name, "canonical_name": canonical}]})
    )
    assert isinstance(result, EvaluatorResult)
    assert result.metadata is not None
    assert result.metadata["failed_require"] == list(rules[:3])


def test_pi_catalog_match():
    name = "mcp__docs_api__get_page"
    assert ToolNameResolver("pi", {"docs-api": ["get-page"]}).canonical(name) == "mcp.docs-api.get-page"
    assert ToolNameResolver("pi", {"docs-api": ["get-page", "get_page"]}).canonical(name) == "mcp.docs-api.*"


def test_pi_fallbacks():
    assert ToolNameResolver("pi").canonical("mcp__docs.x") == "mcp.*"
    assert ToolNameResolver("pi", {"a": None, "a__b": None}).canonical("mcp__a__b__c") == "mcp.*"
    server = "x" * 70
    assert ToolNameResolver("pi", {server: ["tool"]}).canonical(_pi_hashed_tool_name(server, "tool")) == (
        f"mcp.{server}.tool"
    )


@pytest.mark.parametrize(("rule", "valid"), [("", True), ("tool.shell", True), ("tool.*", True), ("tool.x*", False)])
def test_tool_rule_validation(rule, valid):
    assert is_valid_tool_rule(rule) is valid
