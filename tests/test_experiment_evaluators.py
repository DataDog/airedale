# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Deterministic evaluator integration with real ddtrace experiments."""

from __future__ import annotations

import asyncio

from airedale.config.experiment import LatencyEvaluatorConfig, TaskConfig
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
