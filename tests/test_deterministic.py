# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json

import pytest
from ddtrace.llmobs import EvaluatorContext, EvaluatorResult

from airedale.config.experiment import (
    CommandEvaluatorConfig,
    JsonMatchEvaluatorConfig,
    LatencyEvaluatorConfig,
    RegexEvaluatorConfig,
    ToolCallsEvaluatorConfig,
)
from airedale.scoring.deterministic import DeterministicEvaluatorError, build_evaluator


def evaluate(config, output) -> EvaluatorResult:
    result = build_evaluator(config).evaluate(EvaluatorContext(input_data={}, output_data=output))
    assert isinstance(result, EvaluatorResult)
    return result


@pytest.mark.parametrize(
    "pattern,answer,score", [("x", "x", 1.0), ("x", "y", 0.0), ("^$", "", 1.0), ("(?i)x", "X", 1.0)]
)
def test_regex(pattern, answer, score):
    result = evaluate(RegexEvaluatorConfig(type="regex", name="regex", pattern=pattern), {"answer": answer})
    assert result.value == score
    assert result.assessment == ("pass" if score else "fail")
    assert result.tags == {"evaluator_type": "regex"}


@pytest.mark.parametrize(
    "expected,answer,mode,score",
    [
        ({"a": {}}, '{"a": {}}', "subset", 1.0),
        ({"a": {}}, '{"a": {"b": 1}}', "subset", 0.0),
        ({"a": 1}, '{"a": 1, "extra": {}}', "exact", 0.5),
        ([True], "[1]", "subset", 0.0),
        ([{"x": True}], '[{"x":1}]', "subset", 0.0),
        (12, "12.0", "subset", 1.0),
        (12, "NaN", "subset", 0.0),
        ({"a.b": 1}, '{"a": {"b":1}}', "subset", 0.0),
        ({"a": 1}, 'answer:\n```json\n{"a":1}\n```', "subset", 1.0),
        ({"text": "before ``` after"}, '```json\n{"text":"before ``` after"}\n```', "subset", 1.0),
        ({"text": "before ``` after"}, '````json\n{"text":"before ``` after"}\n````', "subset", 1.0),
        ({"a": 1}, '`````json\n{"a":1}\n`````', "subset", 1.0),
        ({"a": 1}, '````json\r\n{"a":1}\r\n`````', "subset", 1.0),
        ({"a": 1}, '````json\n{"a":1}\n```', "subset", 0.0),
        ({"a": 1}, '```json\n{"a":1}\n```\n```\n{}\n```', "subset", 0.0),
        ({"a": 1}, '````json\n{"a":1}\n````\n```\n{}\n```', "subset", 0.0),
    ],
)
def test_json_match(expected, answer, mode, score):
    config = JsonMatchEvaluatorConfig(type="json_match", name="json_match", expected=expected, mode=mode)
    assert evaluate(config, {"answer": answer}).value == score


def test_deep_json_does_not_raise(monkeypatch):
    from airedale.scoring import deterministic

    answer = '{"a":' * 1200 + "1" + "}" * 1200
    config = JsonMatchEvaluatorConfig(type="json_match", name="json_match", expected={"a": 1})
    assert evaluate(config, {"answer": answer}).value == 0.0
    value = 1
    for _ in range(1200):
        value = {"a": value}
    monkeypatch.setattr(deterministic, "_parse_answer", lambda answer: value)
    result = evaluate(config, {"answer": answer})
    assert result.value == 0.0
    assert result.metadata == {"missing": [["a"]], "different": [], "unexpected_count": 1}


def test_json_metadata_and_exact_reasoning():
    config = JsonMatchEvaluatorConfig(
        type="json_match", name="json_match", expected={"missing": 1, "different": {"child": 2}}, mode="exact"
    )
    result = evaluate(config, {"answer": '{"different":{"child":3},"extra":{}}'})
    assert result.value == 0.0
    assert result.metadata == {"missing": [["missing"]], "different": [["different", "child"]], "unexpected_count": 1}
    assert result.reasoning == "0 of 3 leaf paths match."


def test_tool_rules_and_metadata():
    config = ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", forbid=("Write",), require=("mcp.*",))
    result = evaluate(
        config,
        {"tool_calls": [{"name": "Write", "error": True}, {"name": "mcp.x", "parent_tool_id": "1"}, {"name": None}]},
    )
    assert result.value == 0.5
    assert result.metadata == {
        "failed_forbid": ["Write"],
        "failed_require": [],
        "tool_names": ["Write", "mcp.x"],
        "canonical_names": [],
    }
    result = evaluate(config, {"tool_calls": [{"name": str(i)} for i in range(60)]})
    assert result.metadata is not None
    names = result.metadata["tool_names"]
    assert isinstance(names, list)
    assert len(names) == 50


def test_tool_rules_match_canonical_names():
    config = ToolCallsEvaluatorConfig(
        type="tool_calls",
        name="tool_calls",
        require=("raw", "tool.*", "tool.file_*", "mcp.*", "mcp.docs-api.get*", "mcp.docs-api.get-page", "Tool.shell"),
    )
    result = evaluate(
        config,
        {
            "tool_calls": [
                {"name": "raw", "canonical_name": "tool.file_change"},
                {"name": "mcp__x", "canonical_name": "mcp.docs-api.get-page"},
            ]
        },
    )
    assert result.metadata is not None
    assert result.metadata["failed_require"] == ["Tool.shell"]
    assert result.metadata["canonical_names"] == ["mcp.docs-api.get-page", "tool.file_change"]
    partial = evaluate(config, {"tool_calls": [{"name": "other", "canonical_name": "mcp.docs-api.*"}]})
    assert partial.metadata is not None
    failed = partial.metadata["failed_require"]
    assert isinstance(failed, list)
    assert "mcp.docs-api.get*" in failed
    assert "mcp.docs-api.get-page" in failed
    assert partial.metadata["canonical_names"] == ["mcp.docs-api.*"]


def test_non_string_canonical_name_is_ignored():
    config = ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", require=("raw",))
    result = evaluate(
        config, {"tool_calls": [{"name": "raw", "canonical_name": 12}, {"name": None, "canonical_name": "bad"}]}
    )
    assert result.value == 1.0
    assert result.metadata is not None
    assert result.metadata["canonical_names"] == []


def test_canonical_names_detail_has_at_most_50():
    config = ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", require=("*",))
    result = evaluate(config, {"tool_calls": [{"name": "raw", "canonical_name": f"tool-{i:02}"} for i in range(60)]})
    assert result.metadata is not None
    assert result.metadata["canonical_names"] == [f"tool-{i:02}" for i in range(50)]


def test_latency_and_missing_data():
    config = LatencyEvaluatorConfig(type="latency", name="latency", max_ms=10)
    result = evaluate(config, {"checks": {"run_ms": 10}})
    assert result.value == 1.0
    assert result.metadata == {"run_ms": 10, "max_ms": 10}
    assert evaluate(config, {"checks": {"run_ms": 11}}).value == 0.0
    with pytest.raises(DeterministicEvaluatorError, match="checks.run_ms"):
        evaluate(config, {})
    result = evaluate(config, None)
    assert result.value == 0.0 and result.assessment == "fail"


@pytest.mark.parametrize(
    "config,output,message",
    [
        (RegexEvaluatorConfig(type="regex", name="regex", pattern="x"), {}, "answer"),
        (JsonMatchEvaluatorConfig(type="json_match", name="json_match", expected=1), {}, "answer"),
        (ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", require=("x",)), {}, "tool_calls"),
        (LatencyEvaluatorConfig(type="latency", name="latency", max_ms=1), {"checks": {"run_ms": True}}, "run_ms"),
    ],
)
def test_broken_output_is_error(config, output, message):
    with pytest.raises(DeterministicEvaluatorError, match=message):
        evaluate(config, output)
    result = evaluate(config, None)
    assert result.value == 0.0 and result.assessment == "fail"


def test_threshold_applies_to_fractional_score():
    config = ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", require=("A", "B"), pass_threshold=0.5)
    result = evaluate(config, {"tool_calls": [{"name": "A"}]})
    assert result.value == 0.5 and result.assessment == "pass"


def test_no_marker_in_reasoning_metadata_or_error():
    marker = "MARKER-7f3a"
    regex = RegexEvaluatorConfig(type="regex", name="regex", pattern="hello")
    tools = ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", forbid=("Write",))
    match = JsonMatchEvaluatorConfig(type="json_match", name="json_match", expected={"safe": 1})
    output = {"answer": json.dumps({marker: marker}), "tool_calls": [{"name": "Read", "arguments": {"x": marker}}]}
    for config in (regex, tools, match):
        result = evaluate(config, output)
        assert marker not in str(result.reasoning)
        assert marker not in str(result.metadata)
    with pytest.raises(DeterministicEvaluatorError) as exc:
        evaluate(regex, {"answer": {"value": marker}})
    assert marker not in str(exc.value)


@pytest.mark.parametrize("code,timed_out,score", [(0, False, 1.0), (1, False, 0.0), (0, True, 0.0)])
def test_command_evaluator(code, timed_out, score):
    config = CommandEvaluatorConfig(type="command", name="cmd", run=("check",))
    record = {
        "exit_code": code,
        "timed_out": timed_out,
        "duration_ms": 1.0,
        "stdout_bytes": 2,
        "stderr_bytes": 3,
        "report": "none",
        "stdout_tail": "secret",
    }
    result = evaluate(config, {"checks": {"commands": {"cmd": record}}})
    assert result.value == score and result.assessment == ("pass" if score else "fail")
    assert "secret" not in str(result.metadata) and "secret" not in str(result.reasoning)
    assert evaluate(config, None).value == 0.0


@pytest.mark.parametrize(
    "error,message",
    [
        ("not_found", "command could not start"),
        ("permission_denied", "command could not start"),
        ("start_failed", "command could not start"),
        ("internal_error", "command check failed inside Airedale"),
        ("unknown", "checks.commands entry is missing or invalid"),
    ],
)
def test_command_evaluator_reads_error_first(error, message):
    config = CommandEvaluatorConfig(type="command", name="cmd", run=("check",))
    with pytest.raises(DeterministicEvaluatorError, match=message):
        evaluate(config, {"checks": {"commands": {"cmd": {"error": error, "timed_out": True, "exit_code": 0}}}})


def test_command_evaluator_invalid_record():
    config = CommandEvaluatorConfig(type="command", name="cmd", run=("check",))
    for output in ({}, {"checks": {"commands": {"cmd": []}}}, {"checks": {"commands": {"cmd": {"exit_code": True}}}}):
        with pytest.raises(DeterministicEvaluatorError, match="checks.commands entry is missing or invalid"):
            evaluate(config, output)
