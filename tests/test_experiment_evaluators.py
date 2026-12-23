# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Deterministic evaluator integration with real ddtrace experiments."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from airedale import experiment as experiment_module
from airedale.config.experiment import (
    CommandEvaluatorConfig,
    LatencyEvaluatorConfig,
    PythonEvaluatorConfig,
    RegexEvaluatorConfig,
    ScenarioConfig,
    TaskConfig,
    ToolCallsEvaluatorConfig,
    WorkdirCaptureConfig,
    WorkdirConfig,
)
from airedale.scoring.deterministic import load_python_functions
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


def _command(name="command", script="from pathlib import Path; Path('command-marker').touch()"):
    return CommandEvaluatorConfig(
        type="command", name=name, run=(sys.executable, "-c", "'airedale-command-check-test'; " + script)
    )


def _task(*entries):
    return TaskConfig(id="t1", prompt="Q", evaluators=entries)


async def test_command_runs_in_live_workspace(run_cell, ddtrace_experiment):
    ddtrace_experiment.use_cell_evaluators = True
    paths = []

    def runner(cwd):
        paths.append(cwd)
        return SlowRunner()

    result = await run_cell(runner, task=_task(_command()))
    row = result.rows[0]
    record = row["output"]["checks"]["commands"]["command"]
    assert set(record) == {"exit_code", "timed_out", "duration_ms", "stdout_bytes", "stderr_bytes", "report"}
    assert row["evaluations"]["command"]["value"] == 1.0
    assert all(not path.exists() for path in paths)


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: workspace capture")
async def test_command_runs_after_capture_before_removal(run_cell, ddtrace_experiment):
    ddtrace_experiment.use_cell_evaluators = True
    scenario = ScenarioConfig(name="s1", workdir=WorkdirConfig(capture=WorkdirCaptureConfig()))
    result = await run_cell(lambda cwd: SlowRunner(), scenario=scenario, task=_task(_command()))
    output = result.rows[0]["output"]
    assert output["workspace"]["status"] == "ok"
    assert not any(item["path"] == "command-marker" for item in output["workspace"]["files"])
    assert result.rows[0]["evaluations"]["command"]["value"] == 1.0


async def test_checks_has_run_ms_and_commands(run_cell, ddtrace_experiment):
    ddtrace_experiment.use_cell_evaluators = True
    task = _task(_command(), LatencyEvaluatorConfig(type="latency", name="latency", max_ms=1000))
    result = await run_cell(lambda cwd: SlowRunner(), task=task)
    assert set(result.rows[0]["output"]["checks"]) == {"run_ms", "commands"}


async def test_environment_failure_gives_internal_error_for_each_command(run_cell, ddtrace_experiment, monkeypatch):
    ddtrace_experiment.use_cell_evaluators = True

    def fail(*args, **kwargs):
        raise ValueError("private")

    def no_run(*args, **kwargs):
        raise AssertionError("commands must not run")

    monkeypatch.setattr(experiment_module, "command_environment", fail)
    monkeypatch.setattr(experiment_module, "run_command_checks", no_run)
    result = await run_cell(lambda cwd: SlowRunner(), task=_task(_command("one"), _command("two")))
    row = result.rows[0]
    for name in ("one", "two"):
        assert row["output"]["checks"]["commands"][name]["error"] == "internal_error"
        assert "command check failed inside Airedale" in str(row["evaluations"][name]["error"])


async def test_no_command_after_failed_run(run_cell, ddtrace_experiment, monkeypatch):
    ddtrace_experiment.use_cell_evaluators = True
    ddtrace_experiment.max_retries = 0

    no_run = AsyncMock(side_effect=AssertionError("commands must not run"))
    monkeypatch.setattr(experiment_module, "run_command_checks", no_run)

    class FailedRunner:
        async def run(self, **kwargs):
            raise ValueError("failure")

    result = await run_cell(lambda cwd: FailedRunner(), task=_task(_command()))
    assert result.rows[0]["output"] is None
    no_run.assert_not_called()


async def test_no_command_after_run_timeout(run_cell, ddtrace_experiment, monkeypatch):
    ddtrace_experiment.use_cell_evaluators = True
    ddtrace_experiment.max_retries = 0

    no_run = AsyncMock(side_effect=AssertionError("commands must not run"))
    monkeypatch.setattr(experiment_module, "run_command_checks", no_run)
    result = await run_cell(lambda cwd: SlowRunner(), task=_task(_command()), timeout_seconds=0.01)
    assert result.rows[0]["output"] is None
    no_run.assert_not_called()


@pytest.mark.skipif(os.name == "nt", reason="POSIX only: workspace capture")
async def test_commands_run_after_capture_error(run_cell, ddtrace_experiment, monkeypatch):
    ddtrace_experiment.use_cell_evaluators = True

    async def fail(*args, **kwargs):
        raise ValueError("capture error")

    monkeypatch.setattr(experiment_module.FilesCapture, "capture", fail)
    scenario = ScenarioConfig(name="s1", workdir=WorkdirConfig(capture=WorkdirCaptureConfig()))
    result = await run_cell(lambda cwd: SlowRunner(), scenario=scenario, task=_task(_command()))
    assert result.rows[0]["output"]["workspace"]["status"] == "error"
    assert result.rows[0]["evaluations"]["command"]["value"] == 1.0


@pytest.mark.parametrize("tail", [0, 16384])
async def test_command_output_stays_private(run_cell, ddtrace_experiment, caplog, monkeypatch, tail):
    ddtrace_experiment.use_cell_evaluators = True
    messages = []

    async def record_message(self, message):
        messages.append(message)

    monkeypatch.setattr(experiment_module.ProgressReporter, "message", record_message)
    marker = "private-output-marker"
    command = _command(script=f"import sys; print({marker!r}); print({marker!r}, file=sys.stderr)")
    task = _task(replace(command, output_tail_bytes=tail))
    result = await run_cell(lambda cwd: SlowRunner(), task=task)
    row = result.rows[0]
    record = row["output"]["checks"]["commands"]["command"]
    if tail:
        assert marker in record["stdout_tail"] and marker in record["stderr_tail"]
    else:
        assert marker not in str(row)
        assert "stdout_tail" not in record and "stderr_tail" not in record
    assert marker not in str(row["evaluations"])
    assert marker not in caplog.text
    assert any("command check command exited with 0" in message for message in messages)
    assert marker not in str(messages)


async def test_python_check_gets_the_fixed_tool_error_marker(run_cell, ddtrace_experiment, tmp_path):
    from airedale.harness.base import AgentRunResult, AgentToolCall, DecoratorSpanAgentRunner
    from airedale.types import UsageMetrics

    class Runner(DecoratorSpanAgentRunner):
        def _tool_name_resolver(self, run_result):
            from airedale.tool_names import ToolNameResolver

            return ToolNameResolver("codex")

        async def _run_agent(self, **kwargs):
            call = AgentToolCall(name="test", result="OUT", error="RAW-ERROR-SECRET")
            return AgentRunResult(
                answer="answer", usage=UsageMetrics(total_tokens=1), tool_calls=[call], segments=[call]
            )

    ddtrace_experiment.use_cell_evaluators = True
    path = tmp_path / "check.py"
    path.write_text('def score(ctx): return ctx.output_data["tool_calls"][0]["error"] == "tool_error"\n')
    entry = PythonEvaluatorConfig(type="python", name="python", file="check.py", path=path, function="score")
    task = _task(entry)
    result = await run_cell(lambda cwd: Runner(cwd=cwd), task=task, python_functions=load_python_functions([task]))
    row = result.rows[0]
    assert row["evaluations"]["python"]["value"] == 1.0
    assert row["output"]["tool_calls"][0]["error"] == "tool_error"
    assert row["output"]["tool_calls"][0]["result"] == "OUT"
    assert "RAW-ERROR-SECRET" not in json.dumps(row)


async def test_python_evaluator_real_ddtrace(run_cell, ddtrace_experiment, tmp_path):
    ddtrace_experiment.use_cell_evaluators = True
    path = tmp_path / "check.py"
    path.write_text("def score(ctx): return 0.8\n")
    entry = PythonEvaluatorConfig(type="python", name="python", file="check.py", path=path, function="score")
    task = _task(entry)
    functions = load_python_functions([task])
    result = await run_cell(lambda cwd: SlowRunner(), task=task, python_functions=functions)
    assert result.rows[0]["evaluations"]["python"]["value"] == 0.8
    assert ddtrace_experiment.experiment_kwargs["config"]["evaluators"][0]["file"] == "check.py"
    ddtrace_experiment.max_retries = 0

    class FailedRunner:
        async def run(self, **kwargs):
            raise ValueError("failed")

    result = await run_cell(lambda cwd: FailedRunner(), task=task, python_functions=functions)
    assert result.rows[0]["evaluations"]["python"]["value"] == 0.0
    assert result.rows[0]["evaluations"]["python"]["assessment"] == "fail"


async def test_python_mutation_does_not_reach_row(run_cell, ddtrace_experiment, tmp_path):
    ddtrace_experiment.use_cell_evaluators = True
    path = tmp_path / "check.py"
    path.write_text("def score(ctx):\n    ctx.output_data['answer'] = 'changed'\n    return True\n")
    entry = PythonEvaluatorConfig(type="python", name="python", file="check.py", path=path, function="score")
    regex = RegexEvaluatorConfig(type="regex", name="regex", pattern="^answer$")
    task = _task(entry, regex)
    result = await run_cell(lambda cwd: SlowRunner(), task=task, python_functions=load_python_functions([task]))
    assert result.rows[0]["output"]["answer"] == "answer"
    assert result.rows[0]["evaluations"]["regex"]["value"] == 1.0
