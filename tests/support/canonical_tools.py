# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Use one rule set to compare harness results."""

from typing import Any

from ddtrace.llmobs import EvaluatorContext, EvaluatorResult

from airedale.config.experiment import ToolCallsEvaluatorConfig
from airedale.scoring.deterministic import build_evaluator

CROSS_ENGINE_RULES = ToolCallsEvaluatorConfig(
    type="tool_calls",
    name="tool_calls",
    forbid=("tool.file_change",),
    require=("tool.shell", "mcp.*", "mcp.docs-api.*", "mcp.docs-api.get-page"),
)


def score_output(output: dict[str, Any]) -> EvaluatorResult:
    result = build_evaluator(CROSS_ENGINE_RULES).evaluate(EvaluatorContext(input_data={}, output_data=output))
    assert isinstance(result, EvaluatorResult)
    return result


def assert_cross_engine_result(output: dict[str, Any]) -> None:
    result = score_output(output)
    assert result.value == 0.8, result.metadata
    assert result.metadata is not None
    assert result.metadata["failed_forbid"] == ["tool.file_change"], result.metadata
    assert result.metadata["failed_require"] == [], result.metadata
