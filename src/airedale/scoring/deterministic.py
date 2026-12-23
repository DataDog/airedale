# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib.machinery
import importlib.util
import inspect
import json
import math
import re
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ddtrace.llmobs import BaseAsyncEvaluator, BaseEvaluator, EvaluatorContext, EvaluatorResult

from airedale.config import ConfigError
from airedale.config.experiment import (
    CommandEvaluatorConfig,
    EvaluatorConfig,
    JsonMatchEvaluatorConfig,
    LatencyEvaluatorConfig,
    PythonEvaluatorConfig,
    RegexEvaluatorConfig,
    ToolCallsEvaluatorConfig,
)
from airedale.safe_log import exception_summary, safe_error

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path
    from types import CodeType, ModuleType

    from airedale.config.experiment import TaskConfig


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
        canonical_names = {
            call["canonical_name"]
            for call in calls
            if isinstance(call, dict)
            and isinstance(call.get("name"), str)
            and isinstance(call.get("canonical_name"), str)
        }

        def matches(rule: str) -> bool:
            if rule.endswith("*"):
                prefix = rule[:-1]
                return any(name.startswith(prefix) for name in names) or any(
                    name.startswith(prefix) for name in canonical_names
                )
            return rule in names or rule in canonical_names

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
                "canonical_names": sorted(canonical_names)[:50],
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


class PythonEvaluatorError(RuntimeError):
    """A Python evaluator failed or returned an unsupported value."""


@dataclass(frozen=True)
class PythonFunction:
    call: Callable[[EvaluatorContext], Any]
    is_async: bool


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    def get_code(self, fullname: str) -> CodeType:
        source = self.get_source(fullname)
        if source is None:
            raise ImportError("source is unavailable")
        return self.source_to_code(source, self.get_filename(fullname))


def load_python_functions(tasks: Sequence[TaskConfig]) -> dict[tuple[Path, str], PythonFunction]:
    modules: dict[Path, ModuleType] = {}
    functions: dict[tuple[Path, str], PythonFunction] = {}
    for task in tasks:
        for index, entry in enumerate(task.evaluators, 1):
            if not isinstance(entry, PythonEvaluatorConfig):
                continue
            prefix = f"Task '{task.id}' evaluator {index} ('{entry.name}')"
            if entry.path not in modules:
                name = "_airedale_python_check_" + hashlib.sha256(str(entry.path).encode("utf-8")).hexdigest()[:16]
                loader = _SourceOnlyLoader(name, str(entry.path))
                try:
                    spec = importlib.util.spec_from_file_location(name, entry.path, loader=loader)
                    if spec is None or spec.loader is None:
                        raise ImportError("module spec is unavailable")
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[name] = module
                    try:
                        spec.loader.exec_module(module)
                    except BaseException:
                        sys.modules.pop(name, None)
                        raise
                except Exception as error:
                    detail = exception_summary(error)
                    if isinstance(error, SyntaxError) and error.lineno is not None:
                        detail += f", line {error.lineno}"
                    raise ConfigError(f"{prefix}: cannot load '{entry.file}' ({detail})") from None
                modules[entry.path] = module
            try:
                function = getattr(modules[entry.path], entry.function, None)
            except Exception as error:
                raise ConfigError(f"{prefix}: cannot load '{entry.file}' ({exception_summary(error)})") from None
            if not callable(function):
                raise ConfigError(f"{prefix}: '{entry.file}' has no callable '{entry.function}'")
            try:
                signature = inspect.signature(function)
            except (TypeError, ValueError):
                pass
            except Exception as error:
                raise ConfigError(f"{prefix}: cannot load '{entry.file}' ({exception_summary(error)})") from None
            else:
                try:
                    signature.bind(None)
                except TypeError:
                    raise ConfigError(
                        f"{prefix}: '{entry.function}' must take one argument (the evaluator context)"
                    ) from None
            functions[(entry.path, entry.function)] = PythonFunction(function, inspect.iscoroutinefunction(function))
    return functions


def _unsupported(part: str) -> PythonEvaluatorError:
    return PythonEvaluatorError(f"python evaluator returned an unsupported value ({part})")


def _normalize_python_result(value: Any, threshold: float) -> EvaluatorResult:
    result = value if isinstance(value, EvaluatorResult) else EvaluatorResult(value=value)
    score = result.value
    if not isinstance(score, int | float) or not 0 <= score <= 1:
        raise _unsupported("value")
    score = float(score)
    assessment = result.assessment
    if assessment not in (None, "pass", "fail"):
        raise _unsupported("assessment")
    reasoning = result.reasoning
    if reasoning is not None and (not isinstance(reasoning, str) or len(reasoning) > 65536):
        raise _unsupported("reasoning")
    metadata = result.metadata
    if metadata is not None:
        if not isinstance(metadata, dict):
            raise _unsupported("metadata")
        try:
            serialized = json.dumps(metadata, allow_nan=False)
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise _unsupported("metadata") from None
        if len(serialized) > 65536:
            raise _unsupported("metadata")
        metadata = json.loads(serialized)
    tags = result.tags
    if tags is not None and (
        not isinstance(tags, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in tags.items())
    ):
        raise _unsupported("tags")
    tags = {**(tags or {}), "evaluator_type": "python"}
    if len(json.dumps(tags, allow_nan=False)) > 65536:
        raise _unsupported("tags")
    return EvaluatorResult(
        value=score,
        assessment=assessment or ("pass" if score >= threshold else "fail"),
        reasoning=reasoning,
        metadata=metadata,
        tags=tags,
    )


class PythonEvaluator(BaseAsyncEvaluator):
    def __init__(self, config: PythonEvaluatorConfig, function: PythonFunction) -> None:
        super().__init__(name=config.name)
        self.config = config
        self.function = function

    async def evaluate(self, context: EvaluatorContext) -> EvaluatorResult:
        if context.output_data is None:
            return EvaluatorResult(
                value=0.0,
                assessment="fail",
                reasoning="The run failed: there is no output to check.",
                tags={"evaluator_type": "python"},
            )
        try:
            cloned = EvaluatorContext(
                input_data=copy.deepcopy(context.input_data),
                output_data=copy.deepcopy(context.output_data),
                expected_output=copy.deepcopy(context.expected_output),
                metadata=copy.deepcopy(context.metadata),
                span_id=context.span_id,
                trace_id=context.trace_id,
            )
            if self.function.is_async:
                value = await self.function.call(cloned)
            else:
                value = await asyncio.to_thread(self.function.call, cloned)
        except BaseException as error:
            caught = error
        else:
            if inspect.isawaitable(value):
                if inspect.iscoroutine(value):
                    value.close()
                raise _unsupported("value")
            return _normalize_python_result(value, self.config.pass_threshold)
        safe = safe_error(caught, PythonEvaluatorError)
        del caught
        raise safe


def build_evaluator(
    config: EvaluatorConfig, *, functions: Mapping[tuple[Path, str], PythonFunction] | None = None
) -> BaseEvaluator | BaseAsyncEvaluator:
    if isinstance(config, PythonEvaluatorConfig):
        key = (config.path, config.function)
        if functions is None or key not in functions:
            raise ValueError("python evaluator function was not loaded")
        return PythonEvaluator(config, functions[key])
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
