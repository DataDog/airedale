# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from typing import Any, cast

import pytest
from ddtrace.llmobs import EvaluatorContext, EvaluatorResult, MultiEvaluatorResult

from airedale.config import ConfigError
from airedale.config.experiment import PythonEvaluatorConfig, TaskConfig
from airedale.scoring.deterministic import PythonEvaluator, PythonEvaluatorError, PythonFunction, load_python_functions


def _config(path, name="check"):
    return PythonEvaluatorConfig(
        type="python", name=name, file=path.name, path=path, function="score", pass_threshold=0.5
    )


def _task(path, *, names=("check",)):
    return TaskConfig(id="t", prompt="Q", evaluators=tuple(_config(path, name) for name in names))


def _evaluator(tmp_path, fn):
    return PythonEvaluator(_config(tmp_path / "check.py"), PythonFunction(fn, asyncio.iscoroutinefunction(fn)))


@pytest.mark.parametrize(
    "value,score,assessment",
    [
        (True, 1.0, "pass"),
        (False, 0.0, "fail"),
        (0.9, 0.9, "pass"),
        (EvaluatorResult(value=True), 1.0, "pass"),
        (EvaluatorResult(value=0.1), 0.1, "fail"),
        (EvaluatorResult(value=0.9, assessment="fail"), 0.9, "fail"),
    ],
)
async def test_return_values(tmp_path, value, score, assessment):
    result = await _evaluator(tmp_path, lambda ctx: value).evaluate(EvaluatorContext(input_data={}, output_data={}))
    assert result.value == score and isinstance(result.value, float) and result.assessment == assessment
    assert result.tags == {"evaluator_type": "python"}


@pytest.mark.parametrize(
    "value,part",
    [
        (-1, "value"),
        (2, "value"),
        (float("nan"), "value"),
        (float("inf"), "value"),
        ("bad", "value"),
        (None, "value"),
        (MultiEvaluatorResult(values={"check": 1}), "value"),
        (EvaluatorResult(value=1, assessment="bad"), "assessment"),
        (EvaluatorResult(value=1, reasoning=cast("Any", 1)), "reasoning"),
        (EvaluatorResult(value=1, reasoning="x" * 65537), "reasoning"),
        (EvaluatorResult(value=1, metadata=cast("Any", {"x": {1}})), "metadata"),
        (EvaluatorResult(value=1, metadata={"x": float("nan")}), "metadata"),
        (EvaluatorResult(value=1, metadata={"x": float("inf")}), "metadata"),
        (EvaluatorResult(value=1, metadata={"x": "x" * 65536}), "metadata"),
        (EvaluatorResult(value=1, tags={"x": 1}), "tags"),
    ],
)
async def test_unsupported_values(tmp_path, value, part):
    with pytest.raises(PythonEvaluatorError, match=rf"unsupported value \({part}\)"):
        await _evaluator(tmp_path, lambda ctx: value).evaluate(EvaluatorContext(input_data={}, output_data={}))


async def test_metadata_is_a_detached_validated_snapshot(tmp_path):
    metadata: Any = {"nested": {"values": [1, 2]}}
    result = await _evaluator(tmp_path, lambda ctx: EvaluatorResult(value=1, metadata=metadata)).evaluate(
        EvaluatorContext(input_data={}, output_data={})
    )
    metadata["nested"]["values"].append(float("nan"))
    assert result.metadata == {"nested": {"values": [1, 2]}}
    json.dumps(result.metadata, allow_nan=False)


async def test_tags_merge_does_not_mutate(tmp_path):
    tags = {"evaluator_type": "old", "user": "x"}
    result = await _evaluator(tmp_path, lambda ctx: EvaluatorResult(value=1, tags=cast("Any", tags))).evaluate(
        EvaluatorContext(input_data={}, output_data={})
    )
    assert result.tags == {"evaluator_type": "python", "user": "x"}
    assert tags == {"evaluator_type": "old", "user": "x"}


async def test_merged_tags_size_limit(tmp_path):
    with pytest.raises(PythonEvaluatorError, match=r"unsupported value \(tags\)"):
        await _evaluator(tmp_path, lambda ctx: EvaluatorResult(value=1, tags={"x": "x" * 65520})).evaluate(
            EvaluatorContext(input_data={}, output_data={})
        )


async def test_async_on_loop_thread_sync_in_worker_thread(tmp_path):
    thread = threading.get_ident()

    async def async_fn(ctx):
        assert threading.get_ident() == thread
        return True

    def sync_fn(ctx):
        assert threading.get_ident() != thread
        return True

    context = EvaluatorContext(input_data={}, output_data={})
    assert (await _evaluator(tmp_path, async_fn).evaluate(context)).value == 1.0
    assert (await _evaluator(tmp_path, sync_fn).evaluate(context)).value == 1.0


async def test_sync_callable_returning_coroutine_is_rejected(tmp_path):
    async def coroutine():
        return True

    with pytest.raises(PythonEvaluatorError, match=r"unsupported value \(value\)"):
        await _evaluator(tmp_path, lambda ctx: coroutine()).evaluate(EvaluatorContext(input_data={}, output_data={}))


async def test_output_none_skips_call(tmp_path):
    def fail(ctx):
        raise AssertionError("called")

    result = await _evaluator(tmp_path, fail).evaluate(EvaluatorContext(input_data={}, output_data=None))
    assert result.value == 0.0 and result.assessment == "fail"


async def test_exception_is_safe(tmp_path):
    def fail(ctx):
        raise ValueError("private-marker")

    with pytest.raises(PythonEvaluatorError) as exc:
        await _evaluator(tmp_path, fail).evaluate(EvaluatorContext(input_data={}, output_data={}))
    assert "ValueError at test_python_evaluator.py:" in str(exc.value)
    assert "private-marker" not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__context__ is None


async def test_cancellation_passes_through(tmp_path):
    error = asyncio.CancelledError()

    async def cancel(ctx):
        raise error

    with pytest.raises(asyncio.CancelledError) as caught:
        await _evaluator(tmp_path, cancel).evaluate(EvaluatorContext(input_data={}, output_data={}))
    assert caught.value is error


@pytest.mark.parametrize(
    "source,match",
    [
        ("raise ValueError('private-marker')", "cannot load"),
        ("def bad(:\n pass", "line 1"),
        ("other = 1", "has no callable"),
        ("score = 1", "has no callable"),
        ("def score(a, b): return 1", "must take one argument"),
        ("def __getattr__(name): raise RuntimeError('private-marker')", "cannot load"),
        (
            "class Score:\n @property\n def __signature__(self): raise RuntimeError('private-marker')\n def __call__(self, ctx): return 1\nscore = Score()",
            "cannot load",
        ),
    ],
)
def test_load_errors(tmp_path, source, match):
    path = tmp_path / "check.py"
    path.write_text(source)
    with pytest.raises(ConfigError, match=match) as caught:
        load_python_functions([_task(path)])
    assert "private-marker" not in str(caught.value)


def test_sys_path_unchanged(tmp_path):
    path = tmp_path / "check.py"
    path.write_text("def score(ctx): return True\n")
    before = sys.path[:]
    load_python_functions([_task(path)])
    assert sys.path == before


def test_one_import_per_file(tmp_path):
    path, marker = tmp_path / "check.py", tmp_path / "counter"
    path.write_text(
        f"from pathlib import Path\np = Path({str(marker)!r})\np.write_text(p.read_text() + 'x' if p.exists() else 'x')\ndef score(ctx): return True\n"
    )
    functions = load_python_functions([_task(path, names=("a", "b"))])
    assert len(functions) == 1 and marker.read_text() == "x"


def test_dataclass_module_loads(tmp_path):
    path = tmp_path / "check.py"
    path.write_text(
        "from __future__ import annotations\nfrom dataclasses import dataclass\nfrom typing import ClassVar\n@dataclass\nclass A:\n    x: ClassVar[int] = 1\ndef score(ctx): return A.x\n"
    )
    assert (
        load_python_functions([_task(path)])[(path, "score")].call(EvaluatorContext(input_data={}, output_data={})) == 1
    )


def test_reload_uses_edited_source_with_same_timestamp_and_size(tmp_path):
    path = tmp_path / "check.py"
    path.write_text("def score(ctx): return 1\n")
    first_stat = path.stat()
    first = load_python_functions([_task(path)])[(path, "score")]
    path.write_text("def score(ctx): return 2\n")
    os.utime(path, ns=(first_stat.st_atime_ns, first_stat.st_mtime_ns))
    assert path.stat().st_size == first_stat.st_size
    second = load_python_functions([_task(path)])[(path, "score")]
    context = EvaluatorContext(input_data={}, output_data={})
    assert first.call(context) == 1 and second.call(context) == 2
