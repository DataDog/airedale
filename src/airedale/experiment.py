# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Run the ``model × scenario × task`` evaluation matrix through LLMObs.

Each cell becomes one :class:`LLMObs.async_experiment` over a single-record
dataset view: a provider-native :class:`AgentRunner` answers the prompt, the
:class:`RubricEvaluator` scores it, and the experiment span is annotated with the
run's token usage. A single global semaphore caps how many cells run
concurrently (``jobs``); each cell runs its ``runs`` repetitions sequentially, so
``jobs`` is the total number of in-flight agent runs at any time. Per-cell
results are collected into :class:`ExperimentRunSummary` objects and rendered by
:mod:`summary`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ddtrace.llmobs import LLMObs

from airedale import dataset as dataset_module
from airedale.agent_env import find_launcher
from airedale.config import ConfigError
from airedale.config.experiment import HARNESS_NATIVE, CommandEvaluatorConfig, LatencyEvaluatorConfig, WriteStep
from airedale.harness import (
    check_cell_for_codex,
    check_scenario_for_pi,
    create_runner,
    mcp_system_prompt,
    runner_engine,
)
from airedale.harness.codex import CodexRunner
from airedale.harness.pi import _operator_agent_dir
from airedale.mcp import McpServerSpec, managed_servers
from airedale.observability import enable_llmobs
from airedale.progress import ProgressReporter
from airedale.safe_log import exception_summary, safe_error
from airedale.scoring import RubricEvaluator, build_evaluator, load_python_functions
from airedale.scoring.decisions import DECISIONS_MODEL, DecisionsRubricEvaluator
from airedale.summary import ExperimentSummary, print_summary
from airedale.types import ModelSpec, slugify
from airedale.workdir import WorkspaceManager
from airedale.workspace_capture import (
    CaptureError,
    CopyGuard,
    FilesCapture,
    GitCapture,
    error_capture,
    excluded,
    exclusion_entries,
    match_form,
    metadata_summary,
    write_failed_run_report,
)
from airedale.workspace_checks import command_environment, internal_error_record, run_command_checks

if TYPE_CHECKING:
    from pathlib import Path
    from types import FrameType

    from airedale.config.experiment import ExperimentConfig, ScenarioConfig, TaskConfig, WorkdirConfig
    from airedale.config.gateway import GatewayConfig
    from airedale.scoring.deterministic import PythonFunction
    from airedale.workspace_reader import WorkspaceReader

logger = logging.getLogger(__name__)


class ExperimentTaskError(RuntimeError):
    """A task error with a safe message: the type names and the place, never the raw text.

    ``ddtrace`` copies ``str(error)`` of a failed task to the experiment span, to the row, to the status text, to the
    retry summary log line, and to the ``--fail-fast`` error. The raw text of a runner error can hold model output,
    tool output, or stderr, so ``experiment_task`` raises this error instead of the original one. A cancellation is not
    wrapped (see :func:`airedale.safe_log.safe_error`).
    """


class RunTimeoutError(ExperimentTaskError):
    """A run exceeded its configured wall-clock limit."""

    def __init__(self, limit: float, elapsed: float) -> None:
        self.limit = limit
        self.elapsed = elapsed
        super().__init__(f"run timed out: limit {limit:g}s, runner elapsed {elapsed:.1f}s")


@dataclass
class _CellStats:
    run_attempts: int = 0
    timeouts: int = 0


class EvaluationInterrupted(Exception):  # noqa: N818
    """An evaluation stopped before its results were complete."""


@dataclass
class ExperimentRunSummary:
    """Local summary for one ``(model, scenario, task)`` LLMObs experiment."""

    experiment_name: str
    experiment_url: str
    model: str
    scenario: str
    task: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    row_warning: str | None = None
    expected_rows: int = 0
    run_attempts: int = 0
    timeouts: int = 0
    timeout_seconds: float | None = None
    scored_labels: tuple[str, ...] | None = None
    report_only_labels: tuple[str, ...] = ()


CELL_CLEANUP_GRACE_SECONDS = 30.0


def _effective_timeout(scenario: ScenarioConfig, run_timeout: float | None) -> float | None:
    return run_timeout if run_timeout is not None else scenario.timeout_seconds


def _read_outcome(future: asyncio.Future[list[ExperimentRunSummary]]) -> None:
    if not future.cancelled():
        future.exception()


def _is_force_quit(error: BaseException) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return error.subgroup((KeyboardInterrupt, SystemExit)) is not None
    return isinstance(error, (KeyboardInterrupt, SystemExit))


async def _stop_cells(cell_tasks: list[asyncio.Task[ExperimentRunSummary]]) -> None:
    for task in cell_tasks:
        if not task.done() and task.cancelling() == 0:
            task.cancel()
    pending = {task for task in cell_tasks if not task.done()}
    if pending:
        _, pending = await asyncio.wait(pending, timeout=CELL_CLEANUP_GRACE_SECONDS)
    if pending:
        names = ", ".join(sorted(task.get_name() for task in pending))
        print(
            f"warning: {names} did not stop {CELL_CLEANUP_GRACE_SECONDS:g}s after the cancel; cancelling again",
            file=sys.stderr,
            flush=True,
        )
        for task in pending:
            task.cancel()
        _, pending = await asyncio.wait(pending, timeout=CELL_CLEANUP_GRACE_SECONDS)
    if pending:
        names = ", ".join(sorted(task.get_name() for task in pending))
        print(f"warning: {names} still run; the cleanup goes on without them", file=sys.stderr, flush=True)
    for task in cell_tasks:
        if task.done() and not task.cancelled():
            task.exception()


def _collect_rows(result: Any) -> tuple[list[dict[str, Any]], str | None]:
    if not isinstance(result, Mapping):
        return [], None
    runs = result.get("runs")
    if runs is None or runs == []:
        fallback = result.get("rows", [])
        if not isinstance(fallback, Sequence) or isinstance(fallback, (str, bytes, bytearray)):
            return [], "the top-level rows value is not a sequence, so no rows were counted"
        rows = [dict(row) for row in fallback if isinstance(row, Mapping)]
        unreadable = len(fallback) - len(rows)
        warning = None
        if unreadable:
            verb = "was" if unreadable == 1 else "were"
            warning = f"{unreadable} of {len(fallback)} top-level rows {verb} not counted"
        return rows, warning
    if not isinstance(runs, list):
        return [], "the runs value is not a list, so no runs were counted"

    rows: list[dict[str, Any]] = []
    unreadable = 0
    for run in runs:
        run_rows = run.get("rows") if isinstance(run, Mapping) else getattr(run, "rows", None)
        if not isinstance(run_rows, list) or not all(isinstance(row, Mapping) for row in run_rows):
            unreadable += 1
            continue
        rows.extend(dict(row) for row in run_rows)
    warning = None
    if unreadable:
        verb = "has an unsupported shape and was" if unreadable == 1 else "have an unsupported shape and were"
        warning = f"{unreadable} of {len(runs)} runs {verb} not counted"
    return rows, warning


async def run_experiments(
    config: ExperimentConfig,
    *,
    gateway: GatewayConfig | None,
    models: list[str] | None = None,
    scenarios: list[str] | None = None,
    tasks: list[str] | None = None,
    runs: int | None = None,
    judge_model: str | None = None,
    jobs: int = 1,
    dry_run: bool = False,
    show_progress: bool = True,
    fail_fast: bool = False,
    run_timeout: float | None = None,
    agentless: bool = True,
) -> list[ExperimentRunSummary]:
    """Run the filtered evaluation matrix and return per-cell summaries."""
    if config.judge_type == "decisions" and judge_model is not None:
        raise ConfigError(
            f'--judge-model cannot be used with judge_type = "decisions"; Decisions uses {DECISIONS_MODEL}'
        )

    selected_models = _select_models(config, models)
    selected_scenarios = _select_scenarios(config, scenarios)
    selected_tasks = _select_tasks(config, tasks)

    matrix = [
        (model, scenario, task)
        for model in selected_models
        for scenario in selected_scenarios
        for task in selected_tasks
    ]

    if gateway is not None:
        gateway_names = {
            provider.api_key_env.upper() for provider in gateway.providers.values() if provider.api_key_env
        }
        for scenario in selected_scenarios:
            for name in scenario.env.set:
                if name.upper() in gateway_names:
                    raise ConfigError(f"Scenario '{scenario.name}' env set name '{name}' conflicts with a gateway key")

    if selected_tasks:
        for model in selected_models:
            for scenario in selected_scenarios:
                check_cell_for_codex(model, scenario)

    if dry_run:
        _print_matrix(matrix, run_timeout, judge_type=config.judge_type)
        return []

    if not matrix:
        return []

    if (
        any(runner_engine(model, scenario) in ("claude", "codex") for model, scenario, _ in matrix)
        and find_launcher() is None
    ):
        raise RuntimeError("agent environment launcher not found")

    effective_runs = runs if runs is not None else config.runs
    effective_judge_model = judge_model or config.judge_model
    dataset_name = config.dataset_name or config.project

    # Before anything starts (LLMObs, the dataset, managed MCP servers): a pi scenario that cannot run is refused.
    for scenario in selected_scenarios:
        check_scenario_for_pi(scenario)

    python_functions = load_python_functions(selected_tasks)
    progress = ProgressReporter(enabled=show_progress)

    summaries: list[ExperimentRunSummary] = []
    managed_specs = _managed_server_specs(selected_scenarios)
    shutdown_requested = False
    matrix_cancelled = False
    stop_requested = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _stop_matrix() -> None:
        print(
            "\nInterrupt received - cancelling in-flight runs (press Ctrl+C again to force quit)...",
            file=sys.stderr,
            flush=True,
        )
        stop_requested.set()

    def _on_sigint(signum: int, frame: FrameType | None) -> None:
        nonlocal shutdown_requested
        shutdown_requested = True
        signal.signal(signal.SIGINT, signal.default_int_handler)
        loop.call_soon_threadsafe(_stop_matrix)

    signal_installed = False
    previous_handler: Any = None
    with contextlib.suppress(ValueError):
        previous_handler = signal.signal(signal.SIGINT, _on_sigint)
        signal_installed = True

    try:
        try:
            enable_llmobs(config.project, agentless=agentless)
            if shutdown_requested:
                raise EvaluationInterrupted
            dataset = dataset_module.get_or_create_dataset(
                config.tasks, dataset_name=dataset_name, project=config.project
            )
            if shutdown_requested:
                raise EvaluationInterrupted
            progress.start(len(matrix))
            async with (
                WorkspaceManager(config_dir=config.config_dir) as workspace_manager,
                managed_servers(managed_specs),
            ):
                semaphore = asyncio.Semaphore(max(1, jobs))

                async def _bounded(cell: tuple[ModelSpec, ScenarioConfig, TaskConfig]) -> ExperimentRunSummary:
                    async with semaphore:
                        if shutdown_requested:
                            raise asyncio.CancelledError
                        return await _run_cell(
                            cell,
                            config=config,
                            gateway=gateway,
                            dataset=dataset,
                            judge_model=effective_judge_model,
                            runs=effective_runs,
                            fail_fast=fail_fast,
                            progress=progress,
                            workspace_manager=workspace_manager,
                            timeout_seconds=_effective_timeout(cell[1], run_timeout),
                            python_functions=python_functions,
                        )

                if not shutdown_requested:
                    cell_tasks = [
                        asyncio.create_task(_bounded(cell), name=f"{cell[0].label} / {cell[1].name} / {cell[2].id}")
                        for cell in matrix
                    ]
                    matrix_task = asyncio.gather(*cell_tasks)
                    matrix_task.add_done_callback(_read_outcome)
                    stop_wait = asyncio.create_task(stop_requested.wait())
                    try:
                        await asyncio.wait({matrix_task, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
                        if matrix_task.done():
                            summaries = list(matrix_task.result())
                    except asyncio.CancelledError:
                        matrix_cancelled = True
                    finally:
                        stop_wait.cancel()
                        await _stop_cells(cell_tasks)
        except BaseException as error:
            if not shutdown_requested or _is_force_quit(error):
                raise
            if not isinstance(error, EvaluationInterrupted):
                print(f"Error after the interrupt: {exception_summary(error)}", file=sys.stderr, flush=True)
    finally:
        if signal_installed:
            signal.signal(signal.SIGINT, previous_handler)
        progress.stop()

    if shutdown_requested or matrix_cancelled:
        print("Evaluation interrupted; partial results discarded.", file=sys.stderr, flush=True)
        raise EvaluationInterrupted

    print_summary(_to_experiment_summaries(summaries))
    return summaries


def _prepare_capture_guard(
    reader: WorkspaceReader, cwd: Path, workdir: WorkdirConfig, exclusions: tuple[str, ...]
) -> CopyGuard:
    guard = CopyGuard.baseline(CodexRunner._operator_codex_home(), _operator_agent_dir())
    normalized_exclusions = tuple(match_form(path, platform=sys.platform, precompose=True) for path in exclusions)
    for step in workdir.steps:
        if not isinstance(step, WriteStep):
            continue
        try:
            target = (cwd / step.path).resolve().relative_to(cwd.resolve()).as_posix()
        except (OSError, ValueError) as exc:
            raise CaptureError("guard_incomplete") from exc
        normalized = match_form(target, platform=sys.platform, precompose=True)
        if excluded(target, exclusions, files_mode=workdir.repo is None) or excluded(
            normalized, normalized_exclusions, files_mode=workdir.repo is None
        ):
            guard.write_targets.add(target)
            continue
        guard.remember_write_target(reader, cwd, step.path)
    return guard


async def _run_cell(
    cell: tuple[ModelSpec, ScenarioConfig, TaskConfig],
    *,
    config: ExperimentConfig,
    gateway: GatewayConfig | None,
    dataset: Any,
    judge_model: str,
    runs: int,
    fail_fast: bool,
    progress: ProgressReporter,
    workspace_manager: WorkspaceManager,
    timeout_seconds: float | None = None,
    python_functions: Mapping[tuple[Path, str], PythonFunction] | None = None,
) -> ExperimentRunSummary:
    """Run one matrix cell as a single LLMObs experiment.

    The cell's ``runs`` repetitions execute sequentially (``jobs=1`` on the
    LLMObs experiment); cross-cell concurrency is governed by the caller's global
    semaphore so that the total number of in-flight agent runs stays within the
    configured ``jobs``. A fresh workspace (and runner) is created per repetition
    by ``experiment_task``, which LLMObs invokes once per (record × run).
    """
    model, scenario, task = cell
    stats = _CellStats()
    experiment_name = _experiment_name(scenario, model, task)

    system_prompt = mcp_system_prompt()
    if scenario.system_prompt:
        system_prompt = f"{system_prompt}\n\n{scenario.system_prompt}"

    cell_mcp_servers = [McpServerSpec.from_config(server) for server in scenario.mcp_servers]
    commands = [entry for entry in task.evaluators if isinstance(entry, CommandEvaluatorConfig)]

    async def _task_body(input_data: dict[str, Any]) -> dict[str, Any]:
        await progress.message(f"running {model.label} / {scenario.name} / {task.id}")
        workdir = scenario.workdir
        capture_config = workdir.capture if workdir is not None else None
        async with workspace_manager.workspace(workdir) as cwd:
            recorder: FilesCapture | GitCapture | None = None
            capture_result: dict[str, Any] | None = None
            mode = "git" if workdir is not None and workdir.repo is not None else "files"
            try:
                if capture_config is not None and workdir is not None:
                    try:
                        exclusions = exclusion_entries(
                            runner_engine(model, scenario), scenario.skills, capture_config.exclude
                        )
                        guard = CopyGuard(set(), set())

                        def prepare_guard(reader: WorkspaceReader) -> CopyGuard:
                            return _prepare_capture_guard(reader, cwd, workdir, exclusions)

                        if mode == "git":
                            assert workspace_manager._cache_root is not None
                            recorder = GitCapture(
                                cwd,
                                workspace_manager._cache_root,
                                capture_config,
                                guard,
                                exclusions,
                                prepare_guard=prepare_guard,
                            )
                        else:
                            recorder = FilesCapture(cwd, capture_config, guard, exclusions, prepare_guard=prepare_guard)
                        await recorder.baseline()
                    except Exception:
                        capture_result = error_capture(capture_config, mode, "baseline_failed")

                result = None
                run_error: Exception | None = None
                try:
                    runner = create_runner(model, scenario=scenario, gateway=gateway, cwd=str(cwd))
                    started = time.monotonic()
                    deadline = asyncio.timeout(timeout_seconds)
                    try:
                        async with deadline:
                            result = await runner.run(
                                model=model,
                                system_prompt=system_prompt,
                                user_prompt=str(input_data.get("prompt") or ""),
                                prompt_version=scenario.name,
                                harness=scenario.name,
                                progress=progress.message,
                            )
                            if any(isinstance(entry, LatencyEvaluatorConfig) for entry in task.evaluators):
                                result.checks = {"run_ms": (time.monotonic() - started) * 1000}
                    except Exception as error:
                        if not deadline.expired():
                            run_error = error
                    finally:
                        report = getattr(runner, "agent_env_report", None)
                        if report is not None and LLMObs.enabled:
                            if capture_config is None:
                                LLMObs.annotate(
                                    metadata={
                                        "agent_env": {"passed": list(report.passed), "removed": list(report.removed)}
                                    }
                                )
                            else:
                                try:
                                    LLMObs.annotate(
                                        metadata={
                                            "agent_env": {
                                                "passed": list(report.passed),
                                                "removed": list(report.removed),
                                            }
                                        }
                                    )
                                except Exception:
                                    logger.warning("Agent environment metadata could not be annotated")
                    if deadline.expired():
                        assert timeout_seconds is not None
                        elapsed = time.monotonic() - started
                        stats.timeouts += 1
                        await progress.message(
                            f"timed out after {timeout_seconds:g}s (runner elapsed {elapsed:.1f}s): "
                            f"{model.label} / {scenario.name} / {task.id}"
                        )
                        run_error = RunTimeoutError(timeout_seconds, elapsed)
                except Exception as error:
                    run_error = error

                if capture_config is not None:
                    if capture_result is None:
                        try:
                            assert recorder is not None
                            capture_result = await recorder.capture()
                        except Exception:
                            capture_result = error_capture(capture_config, mode, "internal_error")
                    report = None
                    if run_error is not None:
                        try:
                            report = write_failed_run_report(capture_result)
                        except Exception:
                            logger.warning("Workspace capture report could not be written")
                            report = "not_written" if capture_result.get("files") else "none"
                    if LLMObs.enabled:
                        try:
                            summary = metadata_summary(capture_result, run_failed=run_error is not None, report=report)
                            LLMObs.annotate(metadata={"workspace_capture": summary})
                        except Exception:
                            logger.warning("Workspace capture metadata could not be annotated")
                    if result is not None:
                        result.workspace = capture_result
                if run_error is not None:
                    raise run_error
                assert result is not None
            finally:
                if recorder is not None:
                    try:
                        recorder.close()
                    except Exception:
                        logger.warning("Workspace capture cleanup failed")
            if commands:
                cell_label = f"{model.label} / {scenario.name} / {task.id}"
                try:
                    command_env = command_environment(scenario.env, provider=model.provider, gateway=gateway)
                except Exception as error:
                    logger.warning("Command check environment failed inside Airedale (%s)", exception_summary(error))
                    records = {entry.name: internal_error_record(entry) for entry in commands}
                    for entry in commands:
                        await progress.message(f"command check {entry.name} failed inside Airedale: {cell_label}")
                else:
                    records = await run_command_checks(
                        commands, cwd=cwd, env=command_env, cell=cell_label, progress=progress.message
                    )
                result.checks = {**(result.checks or {}), "commands": records}
        if capture_config is None:
            _annotate_experiment_usage(result, scenario=scenario.name, model=model.label, task=task.id)
        else:
            try:
                _annotate_experiment_usage(result, scenario=scenario.name, model=model.label, task=task.id)
            except Exception:
                logger.warning("Run usage metadata could not be annotated")
        return result.to_output_data()

    async def experiment_task(input_data: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
        # ``ddtrace`` reads the parameters of this function, so the signature stays the same.
        stats.run_attempts += 1
        try:
            return await _task_body(input_data)
        except BaseException as error:  # A cancellation stays a cancellation: ``safe_error`` never swallows it.
            caught = error  # (Only keep it here: ``safe_error`` runs outside the handler, see below.)
        # Everything after this line runs outside the handler. If ``safe_error`` failed inside it, Python would
        # attach the raw error as ``__context__`` of the new error. The frames stay for ``error.stack``.
        safe = caught if isinstance(caught, RunTimeoutError) else safe_error(caught, ExperimentTaskError)
        del caught
        raise safe

    experiment_task.__name__ = "dd_ai_devx_eval_task"

    judge_label = "decisions_rubric_score" if config.judge_type == "decisions" else "rubric_score"
    evaluators = []
    if task.criteria:
        evaluators.append(
            DecisionsRubricEvaluator(
                threshold=0.5 if config.decisions_threshold is None else config.decisions_threshold, gateway=gateway
            )
            if config.judge_type == "decisions"
            else RubricEvaluator(judge_model=judge_model, gateway=gateway)
        )
    evaluators.extend(build_evaluator(entry, functions=python_functions) for entry in task.evaluators)
    scored_labels = ((judge_label,) if task.criteria else ()) + tuple(
        entry.name for entry in task.evaluators if not entry.report_only
    )
    report_only_labels = tuple(entry.name for entry in task.evaluators if entry.report_only)

    experiment = LLMObs.async_experiment(
        name=experiment_name,
        task=experiment_task,
        dataset=dataset_module.dataset_for_task(dataset, task),
        evaluators=evaluators,
        project_name=config.project,
        description=f"{scenario.name} / {model.label} / {task.id}",
        tags={
            "scenario": scenario.name,
            "harness": scenario.harness,
            "prompt_version": scenario.name,
            "model_name": model.label,
            "task_slug": task.id,
            **(
                {
                    "judge_model": "gpt-6-luna" if config.judge_type == "decisions" else judge_model,
                    **({"judge_type": "decisions"} if config.judge_type == "decisions" else {}),
                }
                if task.criteria
                else {}
            ),
        },
        config={
            "model_name": model.label,
            "scenario": scenario.name,
            "harness": scenario.harness,
            "prompt_version": scenario.name,
            "task": task.id,
            **(
                {
                    "judge_model": "gpt-6-luna" if config.judge_type == "decisions" else judge_model,
                    **(
                        {
                            "judge_type": "decisions",
                            "decisions_threshold": config.decisions_threshold
                            if config.decisions_threshold is not None
                            else 0.5,
                        }
                        if config.judge_type == "decisions"
                        else {}
                    ),
                }
                if task.criteria
                else {}
            ),
            **({"evaluators": [entry.to_safe_dict() for entry in task.evaluators]} if task.evaluators else {}),
            "mcp_servers": [server.to_safe_dict() for server in cell_mcp_servers],
            "agent_env": {
                "allow": list(scenario.env.allow),
                "deny": list(scenario.env.deny),
                "set": sorted(scenario.env.set),
            },
            "gateway_enabled": gateway is not None,
        },
        runs=runs,
    )
    await progress.message(f"starting {experiment_name}")
    result = await experiment.run(jobs=1, raise_errors=fail_fast)
    LLMObs.flush()
    progress.advance(f"finished {model.label} / {scenario.name} / {task.id}")

    rows, row_warning = _collect_rows(result)
    return ExperimentRunSummary(
        experiment_name=experiment_name,
        experiment_url=str(getattr(experiment, "url", "") or ""),
        model=model.label,
        scenario=scenario.name,
        task=task.id,
        rows=rows,
        row_warning=row_warning,
        expected_rows=runs,
        run_attempts=stats.run_attempts,
        timeouts=stats.timeouts,
        timeout_seconds=timeout_seconds,
        scored_labels=scored_labels,
        report_only_labels=report_only_labels,
    )


def _annotate_experiment_usage(result: Any, *, scenario: str, model: str, task: str) -> None:
    """Annotate the active experiment span with the run's token usage."""
    if not LLMObs.enabled:
        return
    LLMObs.annotate(
        metrics=result.usage.to_llmobs_metrics(),
        tags={
            "scenario": scenario,
            "prompt_version": scenario,
            "model_name": model,
            "task_slug": task,
        },
    )


def _select_models(config: ExperimentConfig, models: list[str] | None) -> list[ModelSpec]:
    requested = _normalize_filter(models)
    labels = list(config.models)
    if requested:
        labels = [label for label in labels if label in requested]
    return [ModelSpec.parse(label) for label in labels]


def _select_scenarios(config: ExperimentConfig, scenarios: list[str] | None) -> list[ScenarioConfig]:
    requested = _normalize_filter(scenarios)
    selected = list(config.scenarios)
    if requested:
        selected = [scenario for scenario in selected if scenario.name in requested]
    return selected


def _select_tasks(config: ExperimentConfig, tasks: list[str] | None) -> list[TaskConfig]:
    requested = _normalize_filter(tasks)
    selected = list(config.tasks)
    if requested:
        selected = [task for task in selected if task.id in requested]
    return selected


def _normalize_filter(values: list[str] | None) -> set[str]:
    if not values:
        return set()
    result: set[str] = set()
    for value in values:
        result.update(part.strip() for part in value.split(",") if part.strip())
    return result


def _managed_server_specs(scenarios: list[ScenarioConfig]) -> list[McpServerSpec]:
    """Return deduplicated auto-start MCP specs across the selected scenarios."""
    specs: list[McpServerSpec] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for scenario in scenarios:
        for server in scenario.mcp_servers:
            if not server.is_managed:
                continue
            spec = McpServerSpec.from_config(server)
            key = (spec.name, spec.url, spec.command)
            if key in seen:
                continue
            seen.add(key)
            specs.append(spec)
    return specs


def _to_experiment_summaries(summaries: list[ExperimentRunSummary]) -> list[ExperimentSummary]:
    """Fold per-cell run summaries into renderable :class:`ExperimentSummary`."""
    rendered: list[ExperimentSummary] = []
    for summary in summaries:
        cell = ExperimentSummary(
            experiment_name=summary.experiment_name,
            model=summary.model,
            scenario=summary.scenario,
            task=summary.task,
            experiment_url=summary.experiment_url,
            run_attempts=summary.run_attempts,
            timeouts=summary.timeouts,
            timeout_seconds=summary.timeout_seconds,
            warning=summary.row_warning,
            scored_labels=summary.scored_labels,
            report_only_labels=summary.report_only_labels,
        )
        for row in summary.rows:
            if isinstance(row, dict):
                cell.add_row(row)
        rendered.append(cell)
    return rendered


def _print_matrix(
    matrix: list[tuple[ModelSpec, ScenarioConfig, TaskConfig]],
    run_timeout: float | None = None,
    *,
    judge_type: str = "rubric",
) -> None:
    """Print the resolved matrix for a dry run."""
    print(f"Matrix: {len(matrix)} cell(s)")
    for model, scenario, task in matrix:
        harness = "" if scenario.harness == HARNESS_NATIVE else f" [harness={scenario.harness}]"
        limit = _effective_timeout(scenario, run_timeout)
        timeout = "" if limit is None else f" [timeout={limit:g}s]"
        labels = ["decisions_rubric_score" if judge_type == "decisions" else "rubric_score"] if task.criteria else []
        labels.extend(entry.name for entry in task.evaluators)
        checks = f" [evaluators={','.join(labels)}]" if task.evaluators or not task.criteria else ""
        print(f"  {model.label} | {scenario.name}{harness}{timeout} | {task.id}{checks}")


def _experiment_name(scenario: ScenarioConfig, model: ModelSpec, task: TaskConfig) -> str:
    """Return the stable, slugified ``<scenario>|<model.label>|<task.id>`` name."""
    parts = [_experiment_name_part(scenario.name), _experiment_name_part(model.label), _experiment_name_part(task.id)]
    return "|".join(parts)[:180]


def _experiment_name_part(value: str) -> str:
    return slugify(value).replace("|", "-") or "unknown"
