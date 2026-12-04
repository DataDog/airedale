# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Run deadlines and timeout reporting."""

from __future__ import annotations

import asyncio
import re

import pytest

from airedale.config.experiment import ScenarioConfig
from airedale.experiment import _effective_timeout
from airedale.score_gate import check_scores
from airedale.summary import ExperimentSummary, print_summary
from airedale.types import HarnessResult, UsageMetrics


class PassingRunner:
    async def run(self, **kwargs):
        return HarnessResult(answer="answer", usage=UsageMetrics(input_tokens=1, output_tokens=1, total_tokens=2))


class StuckRunner:
    def __init__(self):
        self.cancelled = False

    async def run(self, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            self.cancelled = True


@pytest.fixture(autouse=True)
def no_retries(ddtrace_experiment):
    ddtrace_experiment.max_retries = 0


def test_effective_timeout_precedence():
    assert _effective_timeout(ScenarioConfig(name="s", timeout_seconds=600), 30) == 30
    assert _effective_timeout(ScenarioConfig(name="s", timeout_seconds=600), None) == 600
    assert _effective_timeout(ScenarioConfig(name="s"), None) is None


async def test_deadline_cancels_a_stuck_run(run_cell):
    runner = StuckRunner()
    summary = await asyncio.wait_for(run_cell(lambda cwd: runner, timeout_seconds=0.2), timeout=20)
    [row] = summary.rows
    assert row["output"] is None
    assert row["error"]["type"] == "airedale.experiment.RunTimeoutError"
    assert re.fullmatch(r"run timed out: limit 0\.2s, runner elapsed \d+\.\ds", row["error"]["message"])
    assert runner.cancelled
    assert summary.timeouts == 1
    assert summary.run_attempts == 1


async def test_fast_run_is_not_stopped(run_cell):
    summary = await asyncio.wait_for(run_cell(lambda cwd: PassingRunner(), timeout_seconds=5), timeout=20)
    assert not summary.rows[0]["error"]["message"]
    assert summary.timeouts == 0


async def test_no_limit_runs_normally(run_cell):
    summary = await asyncio.wait_for(run_cell(lambda cwd: PassingRunner()), timeout=20)
    assert not summary.rows[0]["error"]["message"]
    assert summary.timeouts == 0


async def test_timeout_in_a_later_repetition_is_counted(run_cell, ddtrace_experiment):
    attempts = 0

    def make_runner(cwd):
        nonlocal attempts
        attempts += 1
        return StuckRunner() if attempts == 2 else PassingRunner()

    summary = await asyncio.wait_for(run_cell(make_runner, runs=3, timeout_seconds=0.2), timeout=20)
    assert len(ddtrace_experiment.spans) == 3
    assert ddtrace_experiment.spans[1].get_tag("error.type") == "airedale.experiment.RunTimeoutError"
    assert ddtrace_experiment.spans[0].get_tag("error.type") is None
    assert ddtrace_experiment.spans[2].get_tag("error.type") is None
    assert len(summary.rows) == 3
    assert summary.rows[1]["error"]["type"] == "airedale.experiment.RunTimeoutError"
    assert summary.timeouts == 1
    assert summary.run_attempts == 3
    [gate] = check_scores([summary], 0)
    assert gate.counted == 3
    assert gate.errors >= 1
    assert not gate.passed


async def test_run_continues_after_timeout_without_fail_fast(run_cell):
    summary = await asyncio.wait_for(run_cell(lambda cwd: StuckRunner(), timeout_seconds=0.2), timeout=20)
    assert summary.timeouts == 1


async def test_fail_fast_stops_on_timeout(run_cell):
    with pytest.raises(Exception, match="run timed out: limit 0.2s"):
        await asyncio.wait_for(run_cell(lambda cwd: StuckRunner(), fail_fast=True, timeout_seconds=0.2), timeout=20)


async def test_inner_timeout_error_is_not_a_run_timeout(run_cell):
    class Runner:
        async def run(self, **kwargs):
            raise TimeoutError()

    summary = await asyncio.wait_for(run_cell(lambda cwd: Runner(), timeout_seconds=5), timeout=20)
    error = summary.rows[0]["error"]
    assert error["type"].endswith("ExperimentTaskError")
    assert re.match(r"TimeoutError at \S+:\d+", error["message"])
    assert summary.timeouts == 0


async def test_outside_cancel_stays_a_cancel(run_cell, ddtrace_experiment):
    async def scenario():
        task = asyncio.create_task(run_cell(lambda cwd: StuckRunner(), timeout_seconds=5))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    await asyncio.wait_for(scenario(), timeout=20)
    assert all(span.get_tag("error.type") != "airedale.experiment.RunTimeoutError" for span in ddtrace_experiment.spans)


async def test_swallowed_cancel_is_still_a_timeout(run_cell):
    class Runner:
        async def run(self, **kwargs):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return await PassingRunner().run()

    summary = await asyncio.wait_for(run_cell(lambda cwd: Runner(), timeout_seconds=0.2), timeout=20)
    assert summary.rows[0]["error"]["type"] == "airedale.experiment.RunTimeoutError"


class TestTimeoutSummary:
    def test_block_printed_only_with_timeouts(self, capsys):
        print_summary([ExperimentSummary(experiment_name="a", model="m", scenario="s", task="t")])
        assert "TIMEOUTS" not in capsys.readouterr().out

    def test_block_lines(self, capsys):
        print_summary(
            [
                ExperimentSummary(
                    experiment_name="a",
                    model="m",
                    scenario="s",
                    task="t",
                    run_attempts=3,
                    timeouts=1,
                    timeout_seconds=600,
                ),
                ExperimentSummary(experiment_name="b", model="m2", scenario="s", task="t", run_attempts=3),
            ]
        )
        output = capsys.readouterr().out
        assert "TIMEOUTS - runs stopped by the run timeout (all repetitions)" in output
        assert "m | s | t: 1 of 3 runs (limit 600s)" in output
        assert "m2 | s | t:" not in output
        assert "TOTAL: 1 of 6 runs" in output


async def test_progress_line_on_timeout(run_cell, monkeypatch):
    messages = []

    async def message(self, text):
        messages.append(text)

    monkeypatch.setattr("airedale.progress.ProgressReporter.message", message)
    await asyncio.wait_for(run_cell(lambda cwd: StuckRunner(), timeout_seconds=0.2), timeout=20)
    assert any("timed out after 0.2s" in text for text in messages)
    assert all("TASK-MARKER" not in text for text in messages)
