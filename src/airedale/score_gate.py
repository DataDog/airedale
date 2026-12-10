# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Check each cell against the requested minimum score."""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import fmean
from typing import TYPE_CHECKING

from airedale.experiment import _to_experiment_summaries

if TYPE_CHECKING:
    from collections.abc import Sequence

    from airedale.experiment import ExperimentRunSummary


@dataclass(frozen=True)
class CellScore:
    """Score and completeness of one evaluation cell."""

    model: str
    scenario: str
    task: str
    mean: float | None
    scored: int
    errors: int
    counted: int
    expected: int
    warning: str | None
    passed: bool
    evaluator_values: dict[str, list[float | None]] = field(default_factory=dict)


def check_scores(summaries: Sequence[ExperimentRunSummary], min_score: float) -> list[CellScore]:
    """Use the summary table's row rules to check every cell."""
    cells = _to_experiment_summaries(list(summaries))
    results = []
    for source, cell in zip(summaries, cells, strict=True):
        mean = fmean(cell.scores) if cell.scores else None
        passed = (
            cell.warning is None
            and cell.num_runs >= source.expected_rows
            and cell.errors == 0
            and mean is not None
            and mean >= min_score - 1e-9
        )
        results.append(
            CellScore(
                model=cell.model,
                scenario=cell.scenario,
                task=cell.task,
                mean=mean,
                scored=len(cell.scores),
                errors=cell.errors,
                counted=cell.num_runs,
                expected=source.expected_rows,
                warning=cell.warning,
                passed=passed,
                evaluator_values={
                    label: cell.evaluator_summaries[label].values
                    for label in (cell.scored_labels or ())
                    if label in cell.evaluator_summaries
                },
            )
        )
    return results


def format_report(results: Sequence[CellScore], min_score: float) -> list[str]:
    """Format the gate result and reasons for each failed cell."""
    if not results:
        return ["score gate: no cell ran; --min-score needs scores"]
    lines = []
    for cell in results:
        if cell.passed:
            continue
        reasons = []
        if cell.warning is not None:
            reasons.append(f"row warning: {cell.warning}")
        if cell.counted < cell.expected:
            reasons.append(f"{cell.counted} of {cell.expected} repetitions were counted")
        if cell.errors:
            reasons.append(f"{cell.errors} of {cell.counted} repetitions have no score")
        if cell.mean is None and not cell.errors:
            reasons.append("no scored repetitions")
        if cell.mean is not None and cell.mean < min_score - 1e-9:
            reasons.append(f"mean {cell.mean:.2f} < {min_score:.2f} ({cell.scored} scored)")
        if len(cell.evaluator_values) > 1:
            errors = [
                f"{label} in {sum(value is None for value in values)} of {len(values)} runs"
                for label, values in cell.evaluator_values.items()
                if any(value is None for value in values)
            ]
            below = [
                f"{label} in {sum(value is not None and value < min_score - 1e-9 for value in values)} of {len(values)} runs"
                for label, values in cell.evaluator_values.items()
                if any(value is not None and value < min_score - 1e-9 for value in values)
            ]
            if errors:
                reasons.append(f"evaluator errors: {', '.join(errors)}")
            if below:
                reasons.append(f"below {min_score:.2f}: {', '.join(below)}")
        lines.append(f"score gate: FAIL {cell.model} / {cell.scenario} / {cell.task}: {'; '.join(reasons)}")
    failed = sum(not cell.passed for cell in results)
    if failed:
        lines.append(f"score gate: {failed} of {len(results)} cells failed (min score {min_score:.2f})")
    else:
        lines.append(f"score gate: all {len(results)} cells passed (min score {min_score:.2f})")
    return lines
