# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Deterministic evaluator integration with real ddtrace experiments."""

from __future__ import annotations

import asyncio

from airedale.config.experiment import (
    LatencyEvaluatorConfig,
    RegexEvaluatorConfig,
    TaskConfig,
    ToolCallsEvaluatorConfig,
)
from airedale.types import HarnessResult


class SlowRunner:
    async def run(self, **kwargs):
        await asyncio.sleep(0.05)
        return HarnessResult(answer="answer")


async def test_latency_is_recorded_in_output(run_cell):
    task = TaskConfig(
        id="t1",
        prompt="Q",
        criteria=("c",),
        evaluators=(LatencyEvaluatorConfig(type="latency", name="latency", max_ms=100),),
    )
    result = await run_cell(lambda cwd: SlowRunner(), task=task)
    value = result.rows[0]["output"]["checks"]["run_ms"]
    assert isinstance(value, float) and value >= 50


async def test_output_has_no_checks_without_latency(run_cell):
    result = await run_cell(lambda cwd: SlowRunner())
    assert "checks" not in result.rows[0]["output"]


async def test_judge_only_config_and_tags_keep_their_keys(run_cell, ddtrace_experiment):
    await run_cell(lambda cwd: SlowRunner())
    kwargs = ddtrace_experiment.experiment_kwargs
    assert set(kwargs["config"]) == {
        "model_name",
        "scenario",
        "harness",
        "prompt_version",
        "task",
        "judge_model",
        "mcp_servers",
        "agent_env",
        "gateway_enabled",
    }
    assert set(kwargs["tags"]) == {"scenario", "harness", "prompt_version", "model_name", "task_slug", "judge_model"}


async def test_real_ddtrace_runs_judge_and_checks(run_cell, ddtrace_experiment, monkeypatch):
    from ddtrace.llmobs import BaseEvaluator, EvaluatorResult

    from airedale import experiment as experiment_module

    class Judge(BaseEvaluator):
        def __init__(self, **kwargs):
            super().__init__(name="rubric_score")

        def evaluate(self, context):
            return EvaluatorResult(value=0.9, assessment="pass")

    monkeypatch.setattr(experiment_module, "RubricEvaluator", Judge)
    ddtrace_experiment.use_cell_evaluators = True
    task = TaskConfig(
        id="t1",
        prompt="Q",
        criteria=("c",),
        evaluators=(
            RegexEvaluatorConfig(type="regex", name="regex", pattern="answer"),
            ToolCallsEvaluatorConfig(type="tool_calls", name="tool_calls", forbid=("Write",)),
        ),
    )
    result = await run_cell(lambda cwd: SlowRunner(), task=task)
    assert set(result.rows[0]["evaluations"]) == {"rubric_score", "regex", "tool_calls"}
    assert result.scored_labels == ("rubric_score", "regex", "tool_calls")
    assert ddtrace_experiment.experiment_kwargs["config"]["evaluators"] == [e.to_safe_dict() for e in task.evaluators]


async def test_criteria_free_never_builds_judge_and_failed_run_scores_zero(run_cell, ddtrace_experiment, monkeypatch):
    from airedale import experiment as experiment_module

    def no_judge(**kwargs):
        raise AssertionError("judge must not be built")

    class FailedRunner:
        async def run(self, **kwargs):
            raise ValueError("failed")

    monkeypatch.setattr(experiment_module, "RubricEvaluator", no_judge)
    ddtrace_experiment.use_cell_evaluators = True
    ddtrace_experiment.max_retries = 0
    task = TaskConfig(id="t1", prompt="Q", evaluators=(RegexEvaluatorConfig(type="regex", name="regex", pattern="x"),))
    result = await run_cell(lambda cwd: FailedRunner(), task=task)
    evaluation = result.rows[0]["evaluations"]["regex"]
    assert evaluation["value"] == 0.0 and evaluation["assessment"] == "fail"
    assert result.scored_labels == ("regex",)
    assert "judge_model" not in ddtrace_experiment.experiment_kwargs["config"]
    assert "judge_model" not in ddtrace_experiment.experiment_kwargs["tags"]
    assert "judge_type" not in ddtrace_experiment.experiment_kwargs["config"]
    assert "judge_type" not in ddtrace_experiment.experiment_kwargs["tags"]
