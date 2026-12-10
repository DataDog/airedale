# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

import pytest
from test_summary import table_row

from airedale.experiment import ExperimentRunSummary, _to_experiment_summaries
from airedale.score_gate import check_scores, format_report
from airedale.summary import render_summary


def row(value):
    return {"evaluations": {"rubric_score": {"value": value}}}


def summary(rows, *, expected=3, warning=None):
    return ExperimentRunSummary("exp", "url", "model", "scenario", "task", rows, warning, expected)


def test_cross_run_minimum_reports_each_failing_label():
    rows = [
        {"evaluations": {"a": {"value": 0.0 if i == 0 else 1.0}, "b": {"value": 0.0 if i == 1 else 1.0}}}
        for i in range(5)
    ]
    source = summary(rows, expected=5)
    source.scored_labels = ("a", "b")
    result = check_scores([source], 0.8)
    assert not result[0].passed
    assert "below 0.80: a in 1 of 5 runs, b in 1 of 5 runs" in format_report(result, 0.8)[0]


class TestCheckScores:
    def test_pass(self):
        result = check_scores([summary([row(0.9), row(0.8), row(0.7)])], 0.8)
        assert result[0].passed
        assert format_report(result, 0.8) == ["score gate: all 1 cells passed (min score 0.80)"]

    def test_mean_below(self):
        result = check_scores([summary([row(0.9), row(0.3)], expected=2)], 0.8)
        assert not result[0].passed
        assert "mean 0.60 < 0.80" in format_report(result, 0.8)[0]

    @pytest.mark.parametrize(
        "bad_row",
        [
            {"error": {"message": "failed"}, **row(1)},
            {},
            {"evaluations": {"rubric_score": {"error": "failed"}}},
            row(None),
            row(True),
            row(-0.1),
            row(1.1),
            row(float("nan")),
        ],
    )
    def test_error_rows(self, bad_row):
        result = check_scores([summary([row(0.9), bad_row, row(0.9)])], 0.8)
        assert not result[0].passed
        assert result[0].errors == 1
        assert "1 of 3 repetitions have no score" in format_report(result, 0.8)[0]

    def test_row_warning(self):
        result = check_scores([summary([row(1)] * 3, warning="unreadable")], 0.8)
        assert not result[0].passed
        assert "row warning: unreadable" in format_report(result, 0.8)[0]

    def test_fewer_rows_than_expected(self):
        result = check_scores([summary([row(1)])], 0.8)
        assert not result[0].passed
        assert "1 of 3 repetitions were counted" in format_report(result, 0.8)[0]

    def test_empty(self):
        assert check_scores([], 0.8) == []
        assert format_report([], 0.8) == ["score gate: no cell ran; --min-score needs scores"]


class TestGateAgreesWithSummary:
    @pytest.mark.parametrize("mode", ["scores", "evaluator_error", "task_error"])
    async def test_real_experiment(self, mode, ddtrace_experiment, run_cell):
        from ddtrace.llmobs import BaseAsyncEvaluator, EvaluatorResult

        from airedale.types import HarnessResult, UsageMetrics

        class Evaluator(BaseAsyncEvaluator):
            def __init__(self):
                super().__init__(name="rubric_score")
                self.values = iter([0.9, 0.8, 0.7] if mode == "scores" else [0.9, 0.9, 0.9])
                self.calls = 0

            async def evaluate(self, context):
                self.calls += 1
                value = next(self.values)
                if mode == "evaluator_error" and self.calls == 2:
                    raise ValueError("failure")
                return EvaluatorResult(value=value, assessment="pass")

        class Runner:
            calls = 0

            async def run(self, **kwargs):
                self.calls += 1
                if mode == "task_error" and self.calls == 2:
                    raise ValueError("failure")
                return HarnessResult(
                    answer="answer", usage=UsageMetrics(input_tokens=1, output_tokens=1), tool_calls=[]
                )

        runner = Runner()
        ddtrace_experiment.max_retries = 0
        ddtrace_experiment.evaluators = (Evaluator(),)
        result = await run_cell(lambda cwd: runner, runs=3)
        assert result.expected_rows == 3
        cell = _to_experiment_summaries([result])[0]
        gate = check_scores([result], 0.8)[0]
        assert gate.counted == cell.num_runs == 3
        assert gate.errors == cell.errors == (0 if mode == "scores" else 1)
        assert gate.passed == (mode == "scores")
        values = table_row(render_summary([cell]), result.model[:24])
        assert values["Score"] == ("0.80" if mode == "scores" else "0.90")
        assert values["Errors"] == ("0" if mode == "scores" else "1")
        assert values["Runs"] == "3"

    @pytest.mark.parametrize("mode", ["partial", "warning"])
    async def test_incomplete_results(self, mode, tmp_path, monkeypatch):
        from airedale import experiment as exp
        from airedale.config.experiment import ExperimentConfig, ScenarioConfig, TaskConfig
        from airedale.progress import ProgressReporter
        from airedale.types import ModelSpec
        from airedale.workdir import WorkspaceManager

        class FakeExperiment:
            url = ""

            async def run(self, **kwargs):
                if mode == "partial":
                    return {"rows": [row(0.9)]}
                return {"runs": [{"rows": [row(0.9)]}, {}, {"rows": [row(0.9)]}]}

        class FakeLLMObs:
            @staticmethod
            def async_experiment(**kwargs):
                return FakeExperiment()

            @staticmethod
            def flush():
                pass

        monkeypatch.setattr(exp, "LLMObs", FakeLLMObs)
        monkeypatch.setattr(exp.dataset_module, "dataset_for_task", lambda ds, task: None)
        model = ModelSpec.parse("openai/gpt-4o")
        scenario = ScenarioConfig(name="s")
        task = TaskConfig(id="t", prompt="Q", criteria=("c",))
        config = ExperimentConfig(project="p", models=(model.label,), scenarios=(scenario,), tasks=(task,))
        async with WorkspaceManager(config_dir=tmp_path) as wm:
            source = await exp._run_cell(
                (model, scenario, task),
                config=config,
                gateway=None,
                dataset=None,
                judge_model=model.label,
                runs=3,
                fail_fast=False,
                progress=ProgressReporter(enabled=False),
                workspace_manager=wm,
            )
        cell = _to_experiment_summaries([source])[0]
        gate = check_scores([source], 0.8)[0]
        assert not gate.passed
        lines = render_summary([cell])
        report = format_report([gate], 0.8)[0]
        if mode == "warning":
            assert source.row_warning is not None
            assert source.row_warning in "\n".join(lines)
            assert source.row_warning in report
        else:
            assert table_row(lines, source.model[:24])["Runs"] == "1"
            assert "1 of 3 repetitions were counted" in report
