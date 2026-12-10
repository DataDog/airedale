# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import itertools
from typing import Any, cast

import pytest

from airedale.summary import ExperimentSummary, hoeffding_interval, print_summary, render_summary, total_score


def cell(name="model"):
    return ExperimentSummary(experiment_name=name, model=name, scenario="scenario", task="task")


def row(value=0.5, assessment: str | None = "fail", *, name="rubric_score", error=None, task_error=None, latency=1000):
    return {
        "error": {"message": task_error} if task_error else {},
        "evaluations": {name: {"value": value, "assessment": assessment, "error": error}},
        "duration_ms": latency,
        "output": {"usage": {"input_tokens": 100, "output_tokens": 10}, "tool_calls": [{}]},
    }


class TestRowClasses:
    def test_task_error_with_judge_score_is_an_error_not_a_score(self):
        summary = cell()
        summary.add_row(row(0.0, task_error="failed"))
        assert (summary.errors, summary.scores) == (1, [])
        assert summary.usage.input_tokens == 100

    @pytest.mark.parametrize(
        "kind", ["error", "missing", "none-value", "bool", "nan", "infinite", "negative", "above-one", "huge-int"]
    )
    def test_evaluator_failures_count_as_errors(self, kind):
        summary = cell()
        item = row(assessment="pass")
        if kind == "error":
            item["evaluations"]["rubric_score"]["error"] = {"message": "failed"}
        elif kind == "missing":
            item["evaluations"] = {}
        else:
            item["evaluations"]["rubric_score"]["value"] = {
                "none-value": None,
                "bool": True,
                "nan": float("nan"),
                "infinite": float("inf"),
                "negative": -0.1,
                "above-one": 1.1,
                "huge-int": 10**1000,
            }[kind]
        summary.add_row(item)
        assert (summary.errors, summary.scores, summary.passes) == (1, [], 0)
        values = table_row(render_summary([summary]), "model")
        assert (values["Errors"], values["Score"], values["Pass"]) == ("1", "-", "0/1")

    def test_row_with_both_errors_counts_once(self):
        summary = cell()
        summary.add_row(row(error={"message": "failed"}, task_error="failed"))
        assert summary.errors == 1


class TestEvaluators:
    def test_rubric_and_decisions_give_same_score_and_pass(self):
        summaries = [cell(), cell()]
        for summary, name in zip(summaries, ("rubric_score", "decisions_rubric_score")):
            summary.add_row(row(0.9, "pass", name=name))
        assert [(s.scores, s.passes) for s in summaries] == [([0.9], 1), ([0.9], 1)]


class TestMultipleEvaluators:
    def test_one_judge_has_identical_output(self):
        legacy = cell()
        current = cell()
        current.scored_labels = ("rubric_score",)
        for value in (0.9, 0.7):
            legacy.add_row(row(value, "pass"))
            current.add_row(row(value, "pass"))
        assert render_summary([legacy]) == render_summary([current])

    def test_minimum_and_all_pass(self):
        summary = cell()
        summary.scored_labels = ("rubric_score", "regex")
        summary.add_row(
            {
                "evaluations": {
                    "rubric_score": {"value": 0.9, "assessment": "pass"},
                    "regex": {"value": 1.0, "assessment": "pass"},
                }
            }
        )
        summary.add_row(
            {
                "evaluations": {
                    "rubric_score": {"value": 1.0, "assessment": "pass"},
                    "regex": {"value": 0.0, "assessment": "fail"},
                }
            }
        )
        assert summary.scores == [0.9, 0.0]
        assert summary.passes == 1 and summary.errors == 0
        assert "  EVALUATORS" in render_summary([summary])
        assert any("lowest scored evaluator score" in line for line in render_summary([summary]))
        assert any("all scored evaluators pass" in line for line in render_summary([summary]))

    def test_missing_scored_label_is_error(self):
        summary = cell()
        summary.scored_labels = ("rubric_score", "regex")
        summary.add_row(row(1.0, "pass"))
        assert summary.errors == 1 and not summary.scores

    def test_report_only_failure_or_error_does_not_change_score(self):
        summary = cell()
        summary.scored_labels = ("rubric_score",)
        summary.report_only_labels = ("observation",)
        summary.add_row(
            {
                "evaluations": {
                    "rubric_score": {"value": 1.0, "assessment": "pass"},
                    "observation": {"value": 0.0, "assessment": "fail"},
                }
            }
        )
        summary.add_row(
            {"evaluations": {"rubric_score": {"value": 1.0, "assessment": "pass"}, "observation": {"error": "broken"}}}
        )
        assert summary.scores == [1.0, 1.0] and summary.errors == 0 and summary.passes == 2
        assert summary.evaluator_summaries["observation"].errors == 1


class TestPass:
    def test_pass_counts_all_runs_in_denominator(self):
        summary = cell()
        for item in (row(1, "pass"), row(0), row(task_error="failed")):
            summary.add_row(item)
        assert (summary.passes, summary.num_runs) == (1, 3)


class TestCellInterval:
    def test_unclipped_interval(self):
        assert hoeffding_interval([0.5] * 10) == pytest.approx((0.0705, 0.9295), abs=0.0001)

    def test_upper_end_is_limited(self):
        assert hoeffding_interval([0.6, 0.8, 0.7, 0.9]) == pytest.approx((0.0709, 1), abs=0.0001)

    def test_one_score_has_no_interval(self):
        assert hoeffding_interval([0.5]) is None
        assert hoeffding_interval([]) is None

    def test_coverage_for_three_binary_scores(self):
        for scores in itertools.product((0.0, 1.0), repeat=3):
            interval = hoeffding_interval(scores)
            assert interval is not None
            assert interval[0] <= 0.5 <= interval[1]


class TestTotal:
    def test_weights_each_cell_the_same(self):
        a, b = cell("a"), cell("b")
        a.scores = [0.2] * 2
        b.scores = [0.6] * 8
        score, interval, count = total_score([a, b])
        assert score == pytest.approx(0.4)
        assert score != pytest.approx(0.52)
        assert interval == pytest.approx((0, 0.9368), abs=0.0001)
        assert count == 2

    def test_cell_without_score_is_left_out(self):
        a, b = cell("a"), cell("b")
        a.scores = [1.0] * 100
        score, interval, count = total_score([a, b])
        assert score == 1.0
        assert interval == pytest.approx((0.8642, 1.0), abs=0.0001)
        assert count == 1


def table_row(lines, name):
    import re

    header = next(line for line in lines if line.startswith("Model"))
    starts = [match.start() for match in re.finditer(r"\S(?:.*?\S)?(?=  |$)", header)]
    names = [header[start : starts[i + 1] if i + 1 < len(starts) else None].strip() for i, start in enumerate(starts)]
    line = next(line for line in lines if line.startswith(name + "  "))
    values = [line[start : starts[i + 1] if i + 1 < len(starts) else None].strip() for i, start in enumerate(starts)]
    return dict(zip(names, values))


class TestFormat:
    def test_numbers_are_not_cut(self):
        s = cell()
        for _ in range(100):
            s.add_row(row(1, "pass"))
        assert table_row(render_summary([s]), "model")["Pass"] == "100/100"

    def test_long_model_name_is_cut_to_24(self):
        s = cell("x" * 30)
        assert table_row(render_summary([s]), "x" * 24)["Model"] == "x" * 24

    def test_latency_is_the_mean(self):
        s = cell()
        s.add_row(row(latency=1000))
        s.add_row(row(latency=3000))
        assert table_row(render_summary([s]), "model")["Latency"] == "2.0s"

    def test_legend_names_hoeffding_interval(self):
        assert any("Hoeffding" in line for line in render_summary([cell()]))

    def test_warning_line_after_legend(self):
        s = cell()
        s.warning = "one run was not counted"
        lines = render_summary([s])
        assert lines[-1] == "warning: model / scenario / task: one run was not counted"
        assert any("Hoeffding" in line for line in lines[:-1])

    def test_dashes_for_one_and_zero_scores(self):
        a, b = cell("a"), cell("b")
        a.add_row(row(0.5))
        lines = render_summary([a, b])
        assert table_row(lines, "a")["95% CI"] == "-"
        assert table_row(lines, "b")["Score"] == "-"
        assert table_row(lines, "b")["95% CI"] == "-"

    def test_printed_cell_intervals(self):
        a, b = cell("a"), cell("b")
        for v in [0.5] * 10:
            a.add_row(row(v))
        for v in [0.6, 0.8, 0.7, 0.9]:
            b.add_row(row(v))
        lines = render_summary([a, b])
        assert (table_row(lines, "a")["Score"], table_row(lines, "a")["95% CI"]) == ("0.50", "0.07-0.93")
        assert (table_row(lines, "b")["Score"], table_row(lines, "b")["95% CI"]) == ("0.75", "0.07-1.00")


class TestSameOutput:
    def test_same_rows_print_same_text(self, capsys):
        s = cell()
        s.add_row(row())
        print_summary([s])
        first = capsys.readouterr().out
        print_summary([s])
        assert capsys.readouterr().out == first


class TestTotalRow:
    def test_total_weighting_row(self):
        a, b = cell("a"), cell("b")
        for item in [row(0.2)] * 2 + [row(task_error="failed")] * 2:
            a.add_row(item)
        for _ in range(8):
            b.add_row(row(0.6, latency=3000))
        total = table_row(render_summary([a, b]), "TOTAL")
        assert (total["Runs"], total["Errors"], total["Score"], total["95% CI"], total["Latency"]) == (
            "12",
            "2",
            "0.40",
            "0.00-0.94",
            "2.3s",
        )

    def test_total_without_score_cell(self):
        a, b = cell("a"), cell("b")
        for _ in range(100):
            a.add_row(row(1))
        b.add_row(row(task_error="failed"))
        lines = render_summary([a, b])
        total = table_row(lines, "TOTAL")
        assert (total["Score"], total["95% CI"]) == ("1.00", "0.86-1.00")
        assert "TOTAL Score covers 1 of 2 cells." in lines

    def test_printed_pass_ratios(self):
        a, b = cell("a"), cell("b")
        for item in [row(1, "pass"), row(0), row(task_error="failed")]:
            a.add_row(item)
        for _ in range(2):
            b.add_row(row(1, "pass"))
        lines = render_summary([a, b])
        assert table_row(lines, "a")["Pass"] == "1/3"
        assert table_row(lines, "b")["Pass"] == "2/2"
        total = table_row(lines, "TOTAL")
        assert (total["Pass"], total["Errors"]) == ("3/5", "1")


class TestMultiRun:
    async def test_summary_counts_all_repetitions(self, ddtrace_experiment, run_cell, capsys):
        from ddtrace.llmobs import BaseAsyncEvaluator, EvaluatorResult

        from airedale.experiment import _to_experiment_summaries
        from airedale.types import HarnessResult, UsageMetrics

        class Evaluator(BaseAsyncEvaluator):
            def __init__(self):
                super().__init__(name="rubric_score")
                self.values = iter([1.0, 0.0, 0.5])

            async def evaluate(self, context):
                value = next(self.values)
                return EvaluatorResult(value=value, assessment="pass" if value >= 0.8 else "fail")

        class Runner:
            async def run(self, **kwargs):
                return HarnessResult(
                    answer="answer", usage=UsageMetrics(input_tokens=100, output_tokens=10), tool_calls=[{}]
                )

        ddtrace_experiment.max_retries = 0
        ddtrace_experiment.evaluators = (Evaluator(),)
        summary = await run_cell(lambda cwd: Runner(), runs=3)
        assert len(summary.rows) == 3
        assert [r["evaluations"]["rubric_score"]["assessment"] for r in summary.rows] == ["pass", "fail", "fail"]
        print_summary(_to_experiment_summaries([summary]))
        values = table_row(capsys.readouterr().out.splitlines(), summary.model[:24])
        assert [values[k] for k in ("Runs", "Input", "Tools", "Score", "95% CI", "Pass", "Errors")] == [
            "3",
            "300",
            "3",
            "0.50",
            "0.00-1.00",
            "1/3",
            "0",
        ]


class TestIssueReproduction:
    def test_issue_reproduction_counts_all_runs(self, capsys):
        from ddtrace.llmobs._experiment import Experiment, ExperimentRun, _ExperimentRunInfo

        from airedale.experiment import ExperimentRunSummary, _collect_rows, _to_experiment_summaries

        rows = [row(v, assessment=None, latency=2000) for v in [1.0, 0.0, 0.5]]
        result = Experiment._build_result(
            [ExperimentRun(_ExperimentRunInfo(i), {}, cast("Any", [r])) for i, r in enumerate(rows)]
        )
        collected, warning = _collect_rows(result)
        summary = ExperimentRunSummary("x", "", "model", "scenario", "task", rows=collected, row_warning=warning)
        print_summary(_to_experiment_summaries([summary]))
        values = table_row(capsys.readouterr().out.splitlines(), "model")
        assert [values[k] for k in ("Runs", "Input", "Tools", "Score", "95% CI", "Pass", "Latency")] == [
            "3",
            "300",
            "3",
            "0.50",
            "0.00-1.00",
            "0/3",
            "2.0s",
        ]
