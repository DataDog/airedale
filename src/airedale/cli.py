# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Command-line entry point for airedale."""

from __future__ import annotations

import argparse
import asyncio
import math
import sys


def _positive_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a finite number greater than 0") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than 0")
    return value


def _min_score(value: str) -> float:
    try:
        score = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a finite number between 0 and 1") from exc
    if not math.isfinite(score) or not 0 <= score <= 1:
        raise argparse.ArgumentTypeError("must be a finite number between 0 and 1")
    return score


def build_arg_parser() -> argparse.ArgumentParser:
    """Return the argument parser (exposed for testing)."""
    parser = argparse.ArgumentParser(
        prog="airedale",
        description="Run a config-driven evaluation matrix against Datadog LLM Observability Experiments.",
    )

    parser.add_argument(
        "config",
        metavar="CONFIG",
        help="experiment TOML file",
    )
    parser.add_argument(
        "--gateway-config",
        metavar="PATH",
        default=None,
        help="gateway TOML file; when omitted, provider default APIs and env-var keys are used",
    )

    parser.add_argument(
        "--model",
        metavar="M",
        action="append",
        default=None,
        help="run only these models (repeatable / comma-separated)",
    )
    parser.add_argument(
        "--scenario",
        metavar="S",
        action="append",
        default=None,
        help="run only these scenarios (repeatable / comma-separated)",
    )
    parser.add_argument(
        "--task",
        metavar="T",
        action="append",
        default=None,
        help="run only these task ids (repeatable / comma-separated)",
    )

    parser.add_argument(
        "--runs",
        metavar="N",
        type=int,
        default=None,
        help="override runs per cell",
    )
    parser.add_argument(
        "--judge-model",
        metavar="M",
        default=None,
        help='override the rubric judge model; rejected when judge_type = "decisions"',
    )
    parser.add_argument(
        "--jobs",
        metavar="N",
        type=int,
        default=1,
        help="total number of cells run concurrently across the whole matrix (default 1 = sequential)",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="print the resolved matrix and exit without running",
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        default=False,
        help="disable the live progress display",
    )
    parser.add_argument(
        "--agentless",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="LLMObs submission mode (default: agentless)",
    )
    parser.add_argument(
        "--min-score",
        metavar="X",
        type=_min_score,
        default=None,
        help="fail when any cell's mean score is below X (0 to 1)",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        default=False,
        help="stop on the first task/evaluator error",
    )

    parser.add_argument(
        "--run-timeout",
        type=_positive_seconds,
        default=None,
        metavar="SECONDS",
        help="wall-clock limit for each agent run, in seconds; overrides timeout_seconds in the config",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    from airedale.config import ConfigError
    from airedale.config.experiment import load_experiment
    from airedale.config.gateway import load_gateway
    from airedale.experiment import EvaluationInterrupted, run_experiments
    from airedale.score_gate import check_scores, format_report

    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # Load experiment config.
    try:
        config = load_experiment(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    # Resolve gateway config (only when a gateway file is supplied).
    gateway = None
    if args.gateway_config is not None:
        try:
            gateway = load_gateway(args.gateway_config)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        summaries = asyncio.run(
            run_experiments(
                config,
                gateway=gateway,
                models=args.model,
                scenarios=args.scenario,
                tasks=args.task,
                runs=args.runs,
                judge_model=args.judge_model,
                jobs=args.jobs,
                dry_run=args.dry_run,
                show_progress=not args.no_progress,
                fail_fast=args.fail_fast,
                run_timeout=args.run_timeout,
                agentless=args.agentless,
            )
        )
    except EvaluationInterrupted:
        return 130
    except KeyboardInterrupt:
        # Force-quit (a second Ctrl+C) or an interrupt outside the matrix run.
        # 130 is the conventional "terminated by SIGINT" exit status.
        print("interrupted", file=sys.stderr)
        return 130
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if not args.dry_run:
        for s in summaries:
            print(f"{s.experiment_name}: {s.model} / {s.scenario} / {s.task} -> {s.experiment_url}")

    if args.min_score is not None and not args.dry_run:
        results = check_scores(summaries, args.min_score)
        for line in format_report(results, args.min_score):
            print(line, file=sys.stderr)
        if not results or not all(result.passed for result in results):
            return 3

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
