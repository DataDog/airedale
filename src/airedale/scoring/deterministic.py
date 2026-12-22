# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json
import math
import re
from typing import Any

from ddtrace.llmobs import BaseEvaluator, EvaluatorContext, EvaluatorResult

from airedale.config.experiment import (
    CommandEvaluatorConfig,
    EvaluatorConfig,
    JsonMatchEvaluatorConfig,
    LatencyEvaluatorConfig,
    RegexEvaluatorConfig,
    ToolCallsEvaluatorConfig,
)


class DeterministicEvaluatorError(RuntimeError):
    """An output field required by a deterministic check is invalid."""


class _Evaluator(BaseEvaluator):
    def __init__(self, config: EvaluatorConfig) -> None:
        super().__init__(name=config.name)
        self.config = config

    def evaluate(self, context: EvaluatorContext) -> EvaluatorResult:
        if context.output_data is None:
            return EvaluatorResult(
                value=0.0,
                assessment="fail",
                reasoning="The run failed: there is no output to check.",
                tags={"evaluator_type": self.config.type},
            )
        if not isinstance(context.output_data, dict):
            raise DeterministicEvaluatorError("output is not an object")
        value, reasoning, metadata = self._score(context.output_data)
        return EvaluatorResult(
            value=float(value),
            assessment="pass" if value >= self.config.pass_threshold else "fail",
            reasoning=reasoning,
            metadata=metadata,
            tags={"evaluator_type": self.config.type},
        )

    def _score(self, output: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
        raise NotImplementedError


def _answer(output: dict[str, Any]) -> str:
    answer = output.get("answer")
    if not isinstance(answer, str):
        raise DeterministicEvaluatorError("answer is missing or not a string")
    return answer


class RegexEvaluator(_Evaluator):
    def __init__(self, config: RegexEvaluatorConfig) -> None:
        super().__init__(config)
        self.pattern = re.compile(config.pattern)

    def _score(self, output: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
        matched = self.pattern.search(_answer(output)) is not None
        return float(matched), "Pattern matched." if matched else "Pattern did not match.", {"matched": matched}


def _json_equal(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is right
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is bool and type(right) is bool and left == right
    if isinstance(left, int | float) and isinstance(right, int | float):
        return (
            (not isinstance(left, float) or math.isfinite(left))
            and (not isinstance(right, float) or math.isfinite(right))
            and left == right
        )
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    return False


def _leaves(value: Any, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    result: dict[tuple[str, ...], Any] = {}
    pending = [(path, value)]
    while pending:
        current_path, current = pending.pop()
        if isinstance(current, dict) and current:
            pending.extend(((*current_path, key), child) for key, child in reversed(list(current.items())))
        else:
            result[current_path] = current
    return result


def _parse_answer(answer: str) -> Any:
    try:
        return json.loads(answer.strip())
    except (ValueError, RecursionError):
        blocks = list(
            re.finditer(
                r"^[ \t]*(?P<fence>`{3,})[^\n`]*\n(?P<content>.*?)^[ \t]*(?P=fence)`*[ \t]*\r?$",
                answer,
                flags=re.DOTALL | re.MULTILINE,
            )
        )
        if len(blocks) == 1:
            try:
                return json.loads(blocks[0].group("content").strip())
            except (ValueError, RecursionError):
                pass
        return _INVALID


_INVALID = object()


class JsonMatchEvaluator(_Evaluator):
    def __init__(self, config: JsonMatchEvaluatorConfig) -> None:
        super().__init__(config)
        self.expected = config.expected
        self.mode = config.mode

    def _score(self, output: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
        answer = _parse_answer(_answer(output))
        expected = _leaves(self.expected)
        actual = {} if answer is _INVALID else _leaves(answer)
        matched = sum(path in actual and _json_equal(value, actual[path]) for path, value in expected.items())
        denominator = len(expected.keys() | actual.keys()) if self.mode == "exact" else len(expected)
        missing = [list(path) for path in expected if path not in actual]
        different = [
            list(path) for path in expected if path in actual and not _json_equal(expected[path], actual[path])
        ]
        return (
            matched / denominator,
            f"{matched} of {denominator} {'leaf paths' if self.mode == 'exact' else 'expected values'} match.",
            {
                "missing": missing,
                "different": different,
                "unexpected_count": len(actual.keys() - expected.keys()),
            },
        )


class ToolCallsEvaluator(_Evaluator):
    def __init__(self, config: ToolCallsEvaluatorConfig) -> None:
        super().__init__(config)
        self.forbid = config.forbid
        self.require = config.require

    def _score(self, output: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
        calls = output.get("tool_calls")
        if not isinstance(calls, list):
            raise DeterministicEvaluatorError("tool_calls is missing or not a list")
        names = {call["name"] for call in calls if isinstance(call, dict) and isinstance(call.get("name"), str)}

        def matches(rule: str) -> bool:
            return any(name.startswith(rule[:-1]) if rule.endswith("*") else name == rule for name in names)

        failed_forbid = [rule for rule in self.forbid if matches(rule)]
        failed_require = [rule for rule in self.require if not matches(rule)]
        total = len(self.forbid) + len(self.require)
        passed = total - len(failed_forbid) - len(failed_require)
        return (
            passed / total,
            f"{passed} of {total} tool rules hold.",
            {
                "failed_forbid": failed_forbid,
                "failed_require": failed_require,
                "tool_names": sorted(names)[:50],
            },
        )


class LatencyEvaluator(_Evaluator):
    def __init__(self, config: LatencyEvaluatorConfig) -> None:
        super().__init__(config)
        self.max_ms = config.max_ms

    def _score(self, output: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
        checks = output.get("checks")
        value = checks.get("run_ms") if isinstance(checks, dict) else None
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
            raise DeterministicEvaluatorError("checks.run_ms is missing or invalid")
        passed = value <= self.max_ms
        return (
            float(passed),
            "Latency met the limit." if passed else "Latency exceeded the limit.",
            {
                "run_ms": value,
                "max_ms": self.max_ms,
            },
        )


class CommandEvaluator(_Evaluator):
    def _score(self, output: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
        checks = output.get("checks")
        commands = checks.get("commands") if isinstance(checks, dict) else None
        record = commands.get(self.config.name) if isinstance(commands, dict) else None
        invalid = "checks.commands entry is missing or invalid"
        if not isinstance(record, dict):
            raise DeterministicEvaluatorError(invalid)
        if "error" in record:
            reason = record["error"]
            if reason in ("not_found", "permission_denied", "start_failed"):
                raise DeterministicEvaluatorError(f"command could not start ({reason})")
            if reason == "internal_error":
                raise DeterministicEvaluatorError("command check failed inside Airedale")
            raise DeterministicEvaluatorError(invalid)
        exit_code = record.get("exit_code")
        timed_out = record.get("timed_out")
        duration = record.get("duration_ms")
        stdout_bytes = record.get("stdout_bytes")
        stderr_bytes = record.get("stderr_bytes")
        report = record.get("report")
        if (
            isinstance(exit_code, bool)
            or not isinstance(exit_code, int)
            or not isinstance(timed_out, bool)
            or isinstance(duration, bool)
            or not isinstance(duration, int | float)
            or not math.isfinite(duration)
            or duration < 0
            or isinstance(stdout_bytes, bool)
            or not isinstance(stdout_bytes, int)
            or stdout_bytes < 0
            or isinstance(stderr_bytes, bool)
            or not isinstance(stderr_bytes, int)
            or stderr_bytes < 0
            or report not in ("none", "written", "not_written")
        ):
            raise DeterministicEvaluatorError(invalid)
        metadata = {
            key: record[key]
            for key in ("exit_code", "timed_out", "duration_ms", "stdout_bytes", "stderr_bytes", "report")
        }
        if timed_out:
            return 0.0, "The command timed out.", metadata
        return float(exit_code == 0), f"The command exited with code {exit_code}.", metadata


def build_evaluator(config: EvaluatorConfig) -> BaseEvaluator:
    if isinstance(config, CommandEvaluatorConfig):
        return CommandEvaluator(config)
    if isinstance(config, RegexEvaluatorConfig):
        return RegexEvaluator(config)
    if isinstance(config, JsonMatchEvaluatorConfig):
        return JsonMatchEvaluator(config)
    if isinstance(config, ToolCallsEvaluatorConfig):
        return ToolCallsEvaluator(config)
    if isinstance(config, LatencyEvaluatorConfig):
        return LatencyEvaluator(config)
    raise ValueError("unsupported evaluator configuration")
