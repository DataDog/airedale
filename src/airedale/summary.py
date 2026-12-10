# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Post-run summary table for the evaluation matrix.

One :class:`ExperimentSummary` is accumulated per ``(model, scenario, task)``
cell from the experiment rows. :func:`print_summary` renders scores, intervals,
pass and error counts, mean latency, token usage, and tool calls for each cell
and for the aggregate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import fmean
from typing import TYPE_CHECKING, Any

from airedale.types import UsageMetrics, coerce_int

if TYPE_CHECKING:
    from collections.abc import Sequence

EVALUATOR_NAMES = ("rubric_score", "decisions_rubric_score")


@dataclass
class EvaluatorSummary:
    values: list[float | None] = field(default_factory=list)
    passes: int = 0
    errors: int = 0


@dataclass
class ExperimentSummary:
    """Aggregated stats for one ``(model, scenario, task)`` cell."""

    experiment_name: str
    model: str
    scenario: str
    task: str
    experiment_url: str = ""
    warning: str | None = None
    num_runs: int = 0
    usage: UsageMetrics = field(default_factory=UsageMetrics)
    total_latency_ms: float = 0.0
    tool_calls_total: int = 0
    scores: list[float] = field(default_factory=list)
    passes: int = 0
    errors: int = 0
    run_attempts: int = 0
    timeouts: int = 0
    timeout_seconds: float | None = None
    scored_labels: tuple[str, ...] | None = None
    report_only_labels: tuple[str, ...] = ()
    evaluator_summaries: dict[str, EvaluatorSummary] = field(default_factory=dict)

    def add_run(self, *, usage: UsageMetrics, tool_calls: int = 0, latency_ms: float = 0.0) -> None:
        """Incorporate one experiment run (one dataset row) into the cell."""
        self.num_runs += 1
        self.usage.add(usage)
        self.tool_calls_total += max(tool_calls, 0)
        self.total_latency_ms += max(latency_ms, 0.0)

    def add_row(self, row: dict[str, Any]) -> None:
        """Incorporate one LLMObs experiment result row.

        The output payload is located defensively (``output``/``output_data``)
        because the row shape varies across LLMObs versions.
        """
        output = _row_output(row)
        usage = _usage_from_metrics(output.get("usage") if isinstance(output, dict) else None)
        tool_calls = output.get("tool_calls") if isinstance(output, dict) else None
        tool_call_count = len(tool_calls) if isinstance(tool_calls, list) else 0
        self.add_run(usage=usage, tool_calls=tool_call_count, latency_ms=_row_latency_ms(row))
        task_error = row.get("error")
        evaluations = row.get("evaluations")
        if self.scored_labels is not None:
            self._add_evaluators(evaluations, bool(isinstance(task_error, dict) and task_error.get("message")))
            return
        if isinstance(task_error, dict) and task_error.get("message"):
            self.errors += 1
            return
        evaluation = (
            next((evaluations[name] for name in EVALUATOR_NAMES if name in evaluations), None)
            if isinstance(evaluations, dict)
            else None
        )
        if not isinstance(evaluation, dict) or evaluation.get("error"):
            self.errors += 1
            return
        value = evaluation.get("value")
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
            self.errors += 1
            return
        self.scores.append(float(value))
        if evaluation.get("assessment") == "pass":
            self.passes += 1

    def _add_evaluators(self, evaluations: Any, task_failed: bool) -> None:
        assert self.scored_labels is not None
        row_scores: list[float] = []
        row_passes = True
        row_error = task_failed
        for label in (*self.scored_labels, *self.report_only_labels):
            stats = self.evaluator_summaries.setdefault(label, EvaluatorSummary())
            evaluation = evaluations.get(label) if isinstance(evaluations, dict) else None
            value = evaluation.get("value") if isinstance(evaluation, dict) else None
            invalid = (
                not isinstance(evaluation, dict)
                or bool(evaluation.get("error"))
                or isinstance(value, bool)
                or not isinstance(value, int | float)
                or not 0 <= value <= 1
            )
            if invalid:
                stats.values.append(None)
                stats.errors += 1
                if label in self.scored_labels:
                    row_error = True
                continue
            assert isinstance(evaluation, dict) and isinstance(value, int | float)
            score = float(value)
            stats.values.append(score)
            passed = evaluation.get("assessment") == "pass"
            stats.passes += int(passed)
            if label in self.scored_labels:
                row_scores.append(score)
                row_passes = row_passes and passed
        if row_error or not row_scores:
            self.errors += 1
        else:
            self.scores.append(min(row_scores))
            self.passes += int(row_passes)


def hoeffding_interval(scores: Sequence[float]) -> tuple[float, float] | None:
    if len(scores) < 2:
        return None
    mean = fmean(scores)
    half_width = math.sqrt(math.log(40) / (2 * len(scores)))
    return max(0.0, mean - half_width), min(1.0, mean + half_width)


def total_score(cells: Sequence[ExperimentSummary]) -> tuple[float | None, tuple[float, float] | None, int]:
    """Return the equally weighted cell mean, its interval, and the cell count."""
    scored = [cell for cell in cells if cell.scores]
    count = len(scored)
    if not count:
        return None, None, 0
    mean = fmean(fmean(cell.scores) for cell in scored)
    if sum(len(cell.scores) for cell in scored) < 2:
        return mean, None, count
    half_width = math.sqrt(math.log(40) / 2 * sum(1 / len(cell.scores) for cell in scored) / count**2)
    return mean, (max(0.0, mean - half_width), min(1.0, mean + half_width)), count


def _row_output(row: dict[str, Any]) -> dict[str, Any]:
    """Return the task output payload from an experiment row, if any."""
    if not isinstance(row, dict):
        return {}
    for key in ("output", "output_data"):
        value = row.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _row_latency_ms(row: dict[str, Any]) -> float:
    """Return the latency of a row in milliseconds, best-effort."""
    if not isinstance(row, dict):
        return 0.0
    for key in ("latency_ms", "duration_ms"):
        value = row.get(key)
        if isinstance(value, int | float):
            return float(value)
    duration = row.get("duration")
    if isinstance(duration, int | float):
        # ``duration`` is conventionally nanoseconds on LLMObs spans.
        return float(duration) / 1e6
    return 0.0


def _usage_from_metrics(metrics: Any) -> UsageMetrics:
    """Rebuild a :class:`UsageMetrics` from a ``to_llmobs_metrics`` dict."""
    if not isinstance(metrics, dict):
        return UsageMetrics()
    return UsageMetrics(
        input_tokens=coerce_int(metrics.get("input_tokens")),
        output_tokens=coerce_int(metrics.get("output_tokens")),
        total_tokens=coerce_int(metrics.get("total_tokens")),
        cache_write_input_tokens=coerce_int(metrics.get("cache_write_input_tokens")),
        cache_read_input_tokens=coerce_int(metrics.get("cache_read_input_tokens")),
        reasoning_output_tokens=coerce_int(metrics.get("reasoning_output_tokens")),
        estimated_cost_usd=float(metrics.get("estimated_cost_usd") or 0.0),
    )


def _fmt_tokens(n: int) -> str:
    """Format a token count with a compact thousands/millions suffix."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _fmt_duration(ms: float) -> str:
    """Format a duration in human-readable form."""
    if ms >= 60_000:
        return f"{ms / 60_000:.1f}m"
    if ms >= 1_000:
        return f"{ms / 1_000:.1f}s"
    return f"{ms:.0f}ms"


def render_summary(summaries: list[ExperimentSummary]) -> list[str]:
    """Return the table, legend, and warnings for the experiment cells."""
    if not summaries:
        return []
    headers = (
        "Model",
        "Scenario",
        "Task",
        "Runs",
        "Score",
        "95% CI",
        "Pass",
        "Errors",
        "Latency",
        "Input",
        "Output",
        "Total",
        "CacheR",
        "CacheW",
        "Tools",
    )
    aggregate = UsageMetrics()
    for summary in summaries:
        aggregate.add(summary.usage)
    total = ExperimentSummary(
        experiment_name="TOTAL",
        model="TOTAL",
        scenario="",
        task="",
        num_runs=sum(s.num_runs for s in summaries),
        usage=aggregate,
        total_latency_ms=sum(s.total_latency_ms for s in summaries),
        tool_calls_total=sum(s.tool_calls_total for s in summaries),
        passes=sum(s.passes for s in summaries),
        errors=sum(s.errors for s in summaries),
    )
    score, interval, count = total_score(summaries)
    rows = [_summary_values(s, fmean(s.scores) if s.scores else None, hoeffding_interval(s.scores)) for s in summaries]
    rows.append(_summary_values(total, score, interval))
    widths = [max(len(value) for value in values) for values in zip(headers, *rows)]

    def format_row(values: Sequence[str]) -> str:
        return "  ".join(f"{value:<{width}}" for value, width in zip(values, widths)).rstrip()

    header = format_row(headers)
    sep = "=" * len(header)
    thin = "-" * len(header)
    lines = ["", sep, "  EXPERIMENT SUMMARY", sep, header, thin]
    lines.extend(format_row(values) for values in rows[:-1])
    lines.extend([thin, format_row(rows[-1])])
    timeouts = sum(summary.timeouts for summary in summaries)
    if timeouts:
        lines.append("  TIMEOUTS - runs stopped by the run timeout (all repetitions)")
        for summary in summaries:
            if summary.timeouts:
                assert summary.timeout_seconds is not None
                lines.append(
                    f"  {summary.model} | {summary.scenario} | {summary.task}: "
                    f"{summary.timeouts} of {summary.run_attempts} runs (limit {summary.timeout_seconds:g}s)"
                )
        lines.append(f"  TOTAL: {timeouts} of {sum(summary.run_attempts for summary in summaries)} runs")
    multiple = [summary for summary in summaries if len((summary.scored_labels or ()) + summary.report_only_labels) > 1]
    if multiple:
        lines.append("  EVALUATORS")
        for summary in multiple:
            entries = []
            for label in (*(summary.scored_labels or ()), *summary.report_only_labels):
                stats = summary.evaluator_summaries.get(label, EvaluatorSummary())
                values = [value for value in stats.values if value is not None]
                mean = f"{fmean(values):.2f}" if values else "-"
                details = f"{stats.passes}/{len(stats.values)} pass"
                if stats.errors:
                    details += f", {stats.errors} errors"
                if label in summary.report_only_labels:
                    details += ", report only"
                entries.append(f"{label} {mean} ({details})")
            lines.append(f"  {summary.model} | {summary.scenario} | {summary.task}: {', '.join(entries)}")
    lines.append(sep)
    lines.append("Score: mean of runs without errors. 95% CI: Hoeffding interval, assumes independent runs.")
    lines.append("Pass: passed runs / all runs. Latency: mean per run. TOTAL: same weight for each cell with a score.")
    if multiple:
        lines.append(
            "With several evaluators, the score of a run is its lowest scored evaluator score, and a run passes when all scored evaluators pass."
        )
    if count < len(summaries):
        lines.append(f"TOTAL Score covers {count} of {len(summaries)} cells.")
    lines.extend(f"warning: {s.model} / {s.scenario} / {s.task}: {s.warning}" for s in summaries if s.warning)
    return lines


def _summary_values(
    summary: ExperimentSummary, score: float | None, interval: tuple[float, float] | None
) -> tuple[str, ...]:
    usage = summary.usage
    total = usage.total_tokens or usage.input_tokens + usage.output_tokens
    return (
        summary.model[:24],
        summary.scenario[:16],
        summary.task[:18],
        str(summary.num_runs),
        f"{score:.2f}" if score is not None else "-",
        f"{interval[0]:.2f}-{interval[1]:.2f}" if interval is not None else "-",
        f"{summary.passes}/{summary.num_runs}",
        str(summary.errors),
        _fmt_duration(summary.total_latency_ms / summary.num_runs) if summary.num_runs else "-",
        _fmt_tokens(usage.input_tokens),
        _fmt_tokens(usage.output_tokens),
        _fmt_tokens(total),
        _fmt_tokens(usage.cache_read_input_tokens),
        _fmt_tokens(usage.cache_write_input_tokens),
        str(summary.tool_calls_total),
    )


def print_summary(summaries: list[ExperimentSummary]) -> None:
    lines = render_summary(summaries)
    if lines:
        print("\n".join(lines))
