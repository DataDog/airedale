# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Span-shape parity tests for the Codex (decorator) harness.

The Codex runner manufactures its LLMObs spans by hand (Codex has no native
ddtrace integration). These tests pin the *shape* of those spans to what the
native ``claude_agent_sdk`` integration produces for the equivalent situation:

- ``llm`` span: structured ``input.messages`` / ``output.messages`` where each
  tool call is its own assistant message carrying a ``tool_calls`` entry, plus a
  final assistant message with the answer.
- ``agent`` span: input/output are role/content **message lists** (LLMObs
  serializes them into ``.value`` for a non-llm span), plus an
  ``agent_manifest`` written under ``metadata._dd.agent_manifest``.
- ``tool`` spans: one per tool call, with raw arguments/result and metadata.

Everything runs offline against captured ``LLMObs.annotate`` calls.
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

import pytest

import airedale.harness.base as base
from airedale.harness.base import (
    AgentThought,
    AgentToolCall,
    _agent_transcript_messages,
    _annotate_agent_loop_span,
    _annotate_llm_span,
    _emit_tool_spans,
    _input_messages,
    _llm_output_messages,
)
from airedale.types import ModelSpec, UsageMetrics

MODEL = ModelSpec.parse("openai/gpt-5.5")


def _tool_call() -> AgentToolCall:
    return AgentToolCall(
        name="mcp.apm.search",
        arguments={"query": "ssi"},
        result={"hits": 3},
        metadata={"source": "openai-codex", "server": "apm", "tool": "search"},
    )


class _CapturingLLMObs:
    """Minimal LLMObs stand-in capturing annotate calls and tool spans."""

    enabled = True

    def __init__(self) -> None:
        self.annotations: list[dict[str, Any]] = []
        self.tool_spans: list[str] = []

    def annotate(self, **kwargs: Any) -> None:
        self.annotations.append(kwargs)

    @contextlib.contextmanager
    def tool(self, *, name: str):
        self.tool_spans.append(name)
        yield object()


@pytest.fixture
def llmobs(monkeypatch):
    fake = _CapturingLLMObs()
    monkeypatch.setattr(base, "LLMObs", fake)
    return fake


def test_readme_lists_every_tool_error_marker():
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.split("### Tool output and tool errors", 1)[1].split("\n#", 1)[0]
    for marker in [*base.TOOL_ERROR_MARKERS, "exit_code=<n>"]:
        assert f"`{marker}`" in section
    assert "MCP tool error text can still appear" not in readme


def test_tool_error_markers_are_the_documented_list():
    expected = {
        "tool_error",
        "task_failed",
        "failed",
        "declined",
        "mcp_tool_failed",
        "collab_agent_failed",
        "dynamic_tool_failed",
        "tool call failed",
        "tool did not run",
        "tool did not finish",
        "tool started again before it ended",
    }
    assert expected == base.TOOL_ERROR_MARKERS


def test_tool_error_marker_keeps_known_markers():
    for marker in [*base.TOOL_ERROR_MARKERS, "exit_code=1", "exit_code=-9", "exit_code=" + "9" * 20]:
        assert base.tool_error_marker(marker) == marker
    assert base.tool_error_marker(None) is None
    assert base.tool_error_marker("") is None


def test_tool_error_marker_replaces_other_values():
    class StringSubclass(str):
        pass

    for value in [
        "boom RAW-SECRET",
        "exit_code=1; rm",
        "exit_code=",
        "exit_code=" + "9" * 21,
        "Failed",
        StringSubclass("failed"),
        0,
        False,
        1,
        {"message": "x"},
        RuntimeError("x"),
    ]:
        assert base.tool_error_marker(value) == "tool_error"


def test_row_and_tool_span_carry_only_the_marker(llmobs):
    output = "x" * 100_000
    call = AgentToolCall(name="test", result=output, error="RAW-ERROR-SECRET", metadata={"error": "META-SECRET"})
    record = call.to_record()
    base._emit_tool_span(call)
    (annotation,) = llmobs.annotations
    assert record["error"] == annotation["metadata"]["error"] == "tool_error"
    assert record["result"] == annotation["output_data"] == output
    for secret in ("RAW-ERROR-SECRET", "META-SECRET"):
        assert secret not in json.dumps(record)
        assert secret not in json.dumps(annotation, default=str)


def test_successful_call_has_no_error_in_the_row_or_the_span(llmobs):
    call = AgentToolCall(name="test", metadata={"error": "META-SECRET"})
    assert call.to_record()["error"] is None
    assert "error" not in call.to_record()["metadata"]
    base._emit_tool_span(call)
    assert "error" not in llmobs.annotations[0]["metadata"]


def test_transcript_has_the_output_and_no_error_text():
    call = AgentToolCall(name="test", result="OUT", error="RAW-ERROR-SECRET")
    transcript = _agent_transcript_messages("done", [call])
    assert transcript[1]["tool_results"][0]["result"] == "OUT"
    assert "RAW-ERROR-SECRET" not in json.dumps(transcript)
    assert "RAW-ERROR-SECRET" not in json.dumps(_llm_output_messages("done", [call]))


# --------------------------------------------------------------------------- #
# Pure message-shape helpers
# --------------------------------------------------------------------------- #
def test_input_messages_keep_system_and_user():
    assert _input_messages("SYS", "USER") == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "USER"},
    ]


def test_llm_output_messages_interleave_tool_calls_then_answer():
    messages = _llm_output_messages("final", [_tool_call()])
    assert messages == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"name": "mcp.apm.search", "arguments": {"query": "ssi"}, "type": "tool_use"}],
        },
        {"role": "assistant", "content": "final"},
    ]
    # The llm span never emits tool_results (they live on tool spans / transcript).
    assert all("tool_results" not in message for message in messages)


def test_agent_transcript_pairs_tool_use_and_tool_result():
    messages = _agent_transcript_messages("final", [_tool_call()])
    assert messages == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"name": "mcp.apm.search", "arguments": {"query": "ssi"}, "type": "tool_use"}],
        },
        {
            "role": "user",
            "content": "",
            "tool_results": [{"name": "mcp.apm.search", "result": '{"hits":3}', "type": "tool_result"}],
        },
        {"role": "assistant", "content": "final"},
    ]


def test_llm_output_interleaves_reasoning_and_tool_calls_in_order():
    # Reasoning (and plan) segments surface as bare assistant messages, in item
    # order relative to tool calls, mirroring Claude's ThinkingBlock handling.
    segments = [
        AgentThought(text="thinking about it", kind="reasoning"),
        _tool_call(),
        AgentThought(text="1. do the thing", kind="plan"),
    ]
    messages = _llm_output_messages("final", segments)
    assert messages == [
        {"role": "assistant", "content": "thinking about it"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"name": "mcp.apm.search", "arguments": {"query": "ssi"}, "type": "tool_use"}],
        },
        {"role": "assistant", "content": "1. do the thing"},
        {"role": "assistant", "content": "final"},
    ]


def test_agent_transcript_interleaves_reasoning_with_tool_pairs():
    segments = [AgentThought(text="reasoning", kind="reasoning"), _tool_call()]
    messages = _agent_transcript_messages("final", segments)
    assert messages == [
        {"role": "assistant", "content": "reasoning"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"name": "mcp.apm.search", "arguments": {"query": "ssi"}, "type": "tool_use"}],
        },
        {
            "role": "user",
            "content": "",
            "tool_results": [{"name": "mcp.apm.search", "result": '{"hits":3}', "type": "tool_result"}],
        },
        {"role": "assistant", "content": "final"},
    ]


def test_tool_call_count_metadata_ignores_thoughts(llmobs):
    # Only tool calls count toward tool_call_count; thoughts are not tools.
    _annotate_agent_loop_span(
        model=MODEL,
        sdk_name="openai-codex",
        framework="OpenAI Codex",
        prompt_version="s1",
        harness="s1",
        system_prompt="SYS",
        user_prompt="USER",
        answer="final",
        usage=UsageMetrics(input_tokens=1, output_tokens=2, total_tokens=3),
        mcp_servers=[],
        segments=[AgentThought(text="thinking"), _tool_call(), AgentThought(text="plan", kind="plan")],
    )
    (call,) = llmobs.annotations
    assert call["metadata"]["tool_call_count"] == 1


def test_tool_result_text_passes_strings_through():
    call = AgentToolCall(name="t", arguments={}, result="plain text")
    transcript = _agent_transcript_messages("a", [call])
    assert transcript[1]["tool_results"][0]["result"] == "plain text"


def test_tool_use_id_threads_into_entries():
    call = AgentToolCall(name="t", arguments={}, result="", metadata={"tool_use_id": "abc123"})
    transcript = _agent_transcript_messages("a", [call])
    assert transcript[0]["tool_calls"][0]["tool_id"] == "abc123"
    assert transcript[1]["tool_results"][0]["tool_id"] == "abc123"


# --------------------------------------------------------------------------- #
# Span annotation wiring
# --------------------------------------------------------------------------- #
def test_llm_span_uses_structured_messages(llmobs):
    _annotate_llm_span(
        model=MODEL,
        sdk_name="openai-codex",
        prompt_version="s1",
        harness="s1",
        system_prompt="SYS",
        user_prompt="USER",
        answer="final",
        usage=UsageMetrics(input_tokens=1, output_tokens=2, total_tokens=3),
        mcp_servers=[],
        segments=[_tool_call()],
    )
    (call,) = llmobs.annotations
    assert call["input_data"] == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USER"}]
    assert call["output_data"][-1] == {"role": "assistant", "content": "final"}
    assert call["output_data"][0]["tool_calls"][0]["name"] == "mcp.apm.search"


def test_agent_span_emits_message_lists_and_manifest(llmobs):
    _annotate_agent_loop_span(
        model=MODEL,
        sdk_name="openai-codex",
        framework="OpenAI Codex",
        prompt_version="s1",
        harness="s1",
        system_prompt="SYS",
        user_prompt="USER",
        answer="final",
        usage=UsageMetrics(input_tokens=1, output_tokens=2, total_tokens=3),
        mcp_servers=[],
        segments=[_tool_call()],
        allowed_builtin_tools=["Read", "Grep"],
        max_turns=42,
    )
    (call,) = llmobs.annotations
    # Input/output are message lists (LLMObs serializes them to .value for agent).
    assert isinstance(call["input_data"], list)
    assert call["input_data"][0]["role"] == "system"
    assert isinstance(call["output_data"], list)
    assert call["output_data"][-1] == {"role": "assistant", "content": "final"}
    # The manifest lands under metadata._dd.agent_manifest, matching the native path.
    manifest = call["metadata"]["_dd"]["agent_manifest"]
    assert manifest["framework"] == "OpenAI Codex"
    assert manifest["model"] == "gpt-5.5"
    assert manifest["max_iterations"] == 42
    assert {"name": "Read"} in manifest["tools"]


def test_codex_tool_id_threads_into_entries_and_span():
    # Codex extraction stores the item id under `tool_id` (vs Claude's
    # `tool_use_id`); both must correlate the llm tool_call, the transcript
    # tool_result, and the tool span.
    call = AgentToolCall(name="mcp.apm.search", arguments={}, result="", metadata={"tool_id": "item_42"})
    transcript = _agent_transcript_messages("a", [call])
    assert transcript[0]["tool_calls"][0]["tool_id"] == "item_42"
    assert transcript[1]["tool_results"][0]["tool_id"] == "item_42"
    assert _llm_output_messages("a", [call])[0]["tool_calls"][0]["tool_id"] == "item_42"


def test_emit_tool_spans_creates_one_span_per_call(llmobs):
    _emit_tool_spans([_tool_call(), _tool_call()])
    assert llmobs.tool_spans == ["mcp.apm.search", "mcp.apm.search"]
    assert len(llmobs.annotations) == 2
    first = llmobs.annotations[0]
    assert first["input_data"] == {"query": "ssi"}
    assert first["output_data"] == {"hits": 3}
    assert first["metadata"]["server"] == "apm"


def test_emit_tool_spans_swallows_telemetry_failures(monkeypatch):
    class _Boom:
        enabled = True

        def tool(self, *, name):  # noqa: ARG002
            raise RuntimeError("span backend down")

    monkeypatch.setattr(base, "LLMObs", _Boom())
    # A telemetry failure must not propagate and abort/mask a completed run.
    _emit_tool_spans([_tool_call()])


def test_span_helpers_are_noops_when_llmobs_disabled(monkeypatch):
    class _Disabled:
        enabled = False

    monkeypatch.setattr(base, "LLMObs", _Disabled)
    # Must not raise and must not attempt to open tool spans.
    _emit_tool_spans([_tool_call()])
    _annotate_agent_loop_span(
        model=MODEL,
        sdk_name="openai-codex",
        framework="OpenAI Codex",
        prompt_version="s1",
        harness="s1",
        system_prompt="SYS",
        user_prompt="USER",
        answer="final",
        usage=UsageMetrics(),
        mcp_servers=[],
        segments=[_tool_call()],
    )


# --------------------------------------------------------------------------- #
# Default run path (Codex): one llm span, then the tool spans
# --------------------------------------------------------------------------- #
class _ScriptedRunner(base.DecoratorSpanAgentRunner):
    sdk_name = "scripted"

    def __init__(self, result: base.AgentRunResult, **kwargs: Any) -> None:
        super().__init__(cwd="/tmp", **kwargs)
        self.result = result

    def _tool_name_resolver(self, run_result: base.AgentRunResult):
        from airedale.tool_names import ToolNameResolver

        return ToolNameResolver("codex")

    async def _run_agent(self, **kwargs: Any) -> base.AgentRunResult:
        return self.result


@pytest.fixture
def span_tree(monkeypatch, llmobs):
    """Record the decorator spans and the tool spans, with their parents."""
    events: list[tuple[str, str | None]] = []
    active: list[str] = []

    def _decorator(kind):
        def factory(**kwargs):
            def wrap(func):
                async def inner(*args, **kw):
                    events.append((kind, active[-1] if active else None))
                    active.append(kind)
                    try:
                        return await func(*args, **kw)
                    finally:
                        active.pop()

                return inner

            return wrap

        return factory

    @contextlib.contextmanager
    def tool(*, name: str):
        events.append((f"tool:{name}", active[-1] if active else None))
        yield object()

    async def _no_catalog(servers, headers, notes=None, cwd=None):
        return {}

    monkeypatch.setattr(base, "agent", _decorator("agent"))
    monkeypatch.setattr(base, "llm", _decorator("llm"))
    monkeypatch.setattr(llmobs, "tool", tool)
    monkeypatch.setattr(base, "_mcp_tool_metadata_catalog", _no_catalog)
    return events


@pytest.fixture
def real_spans(monkeypatch, llmobs):
    from ddtrace.trace import Span

    spans = {}

    def decorator(kind):
        def factory(**kwargs):
            def wrap(func):
                async def inner(*args, **kw):
                    with Span(kind) as span:
                        spans[kind] = span
                        return await func(*args, **kw)

                return inner

            return wrap

        return factory

    async def no_catalog(servers, headers, notes=None, cwd=None):
        return {}

    monkeypatch.setattr(base, "agent", decorator("agent"))
    monkeypatch.setattr(base, "llm", decorator("llm"))
    monkeypatch.setattr(base, "_mcp_tool_metadata_catalog", no_catalog)
    return spans


class TestCodexRunSpans:
    def test_codex_tool_errors_in_rows_and_tool_spans(self, real_spans, llmobs, fake_codex, tmp_path):
        import asyncio
        from types import SimpleNamespace

        from airedale.harness.codex import CodexRunner

        items = [
            SimpleNamespace(type="commandExecution", id="shell", status="failed", aggregated_output="SHELL-OUT"),
            SimpleNamespace(
                type="mcpToolCall",
                id="mcp1",
                status="failed",
                result=None,
                error=SimpleNamespace(message="MCP-RAW-ERROR"),
            ),
            SimpleNamespace(
                type="mcpToolCall", id="mcp2", status="failed", result={"content": "ISERR-OUTPUT"}, error=None
            ),
            SimpleNamespace(type="mcpToolCall", id="mcp3", status="completed", result={"content": "OK"}, error=None),
        ]
        fake_codex.handle.events = [
            *(
                SimpleNamespace(method="item/completed", payload=SimpleNamespace(turn_id="turn-1", item=item))
                for item in items
            ),
            SimpleNamespace(
                method="thread/tokenUsage/updated",
                payload=SimpleNamespace(
                    turn_id="turn-1", token_usage=SimpleNamespace(total=SimpleNamespace(total_tokens=1))
                ),
            ),
            SimpleNamespace(
                method="turn/completed", payload=SimpleNamespace(turn=SimpleNamespace(id="turn-1", status="completed"))
            ),
        ]
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        row = asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        assert [call["error"] for call in row.tool_calls] == ["failed", "mcp_tool_failed", "mcp_tool_failed", None]
        spans = [
            a for a in llmobs.annotations if a.get("metadata", {}).get("tool_id") in {"shell", "mcp1", "mcp2", "mcp3"}
        ]
        assert [s["metadata"].get("error") for s in spans] == ["failed", "mcp_tool_failed", "mcp_tool_failed", None]
        assert [s["output_data"] for s in spans] == [c["result"] for c in row.tool_calls]
        assert "MCP-RAW-ERROR" not in json.dumps(llmobs.annotations, default=str)
        assert "MCP-RAW-ERROR" not in json.dumps(row.tool_calls)

    def test_thread_start_error_leaves_fixed_text_on_the_spans(self, real_spans, fake_codex, tmp_path):
        import asyncio

        from openai_codex.errors import InternalRpcError

        from airedale.harness.codex import CodexRunner

        marker = "sk-CODEX-MARKER"
        fake_codex.thread_error = InternalRpcError(-32603, marker)
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        with pytest.raises(RuntimeError) as raised:
            asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        for span in real_spans.values():
            assert marker not in (span.get_tag("error.message") or "")
            assert marker not in (span.get_tag("error.stack") or "")
            assert span.get_tag("error.message") == str(raised.value)
        assert len(real_spans) == 2

    def test_failed_turn_leaves_fixed_text_and_the_transcript_on_the_spans(
        self, real_spans, llmobs, fake_codex, tmp_path
    ):
        import asyncio
        from types import SimpleNamespace

        from openai_codex.types import TurnError

        from airedale.harness.codex import CodexRunner

        marker = "sk-CODEX-MARKER"
        item = SimpleNamespace(
            type="commandExecution",
            id="cmd",
            command="ls",
            cwd="/w",
            aggregated_output="ok",
            exit_code=0,
            status="completed",
        )
        fake_codex.handle.events = [
            SimpleNamespace(method="item/completed", payload=SimpleNamespace(turn_id="turn-1", item=item)),
            SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(
                    turn=SimpleNamespace(id="turn-1", status="failed", error=TurnError(message=marker))
                ),
            ),
        ]
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        with pytest.raises(RuntimeError):
            asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        assert marker not in repr(real_spans["agent"].get_tags())
        assert real_spans["agent"].get_tag("error.message").startswith("codex turn failed with status failed")
        assert real_spans["llm"].get_tag("error.message") is None
        assert any("ls" in str(annotation) for annotation in llmobs.annotations)
        assert llmobs.tool_spans == ["shell"]

    @pytest.mark.parametrize("where", ["read", "event"])
    def test_unexpected_stream_error_does_not_annotate_transcript(
        self, where, real_spans, llmobs, fake_codex, tmp_path
    ):
        import asyncio
        from types import SimpleNamespace

        from airedale.harness.codex import CodexRunner

        marker = "sk-CODEX-MARKER"
        item = SimpleNamespace(
            type="commandExecution",
            id="cmd",
            command="transcript-command",
            cwd="/w",
            aggregated_output="ok",
            exit_code=0,
            status="completed",
        )

        class BadPayload:
            @property
            def turn(self):
                raise ValueError(marker)

        async def stream():
            yield SimpleNamespace(method="item/completed", payload=SimpleNamespace(turn_id="turn-1", item=item))
            if where == "event":
                yield SimpleNamespace(method="turn/completed", payload=BadPayload())
            raise ValueError(marker)

        fake_codex.handle.stream = stream
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        with pytest.raises(RuntimeError) as raised:
            asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        assert str(raised.value).startswith("codex turn stream failed (ValueError at ")
        for span in real_spans.values():
            assert marker not in (span.get_tag("error.stack") or "")
            assert span.get_tag("error.message") == str(raised.value)
        assert len(real_spans) == 2
        assert not any("transcript-command" in str(annotation) for annotation in llmobs.annotations)
        assert llmobs.tool_spans == []

    def test_client_cleanup_failure_keeps_transcript_on_spans(self, real_spans, llmobs, fake_codex, tmp_path):
        import asyncio
        from types import SimpleNamespace

        from openai_codex.errors import CodexError

        from airedale.harness.codex import CodexRunner

        marker = "sk-CODEX-MARKER"
        item = SimpleNamespace(
            type="commandExecution",
            id="cmd",
            command="ls",
            cwd="/w",
            aggregated_output="ok",
            exit_code=0,
            status="completed",
        )
        fake_codex.handle.events = [
            SimpleNamespace(method="item/completed", payload=SimpleNamespace(turn_id="turn-1", item=item)),
            SimpleNamespace(
                method="turn/completed", payload=SimpleNamespace(turn=SimpleNamespace(id="turn-1", status="completed"))
            ),
        ]
        fake_codex.stop_error = CodexError(marker)
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        with pytest.raises(RuntimeError) as raised:
            asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        assert str(raised.value).startswith("codex could not stop (CodexError at ")
        assert marker not in repr(real_spans["agent"].get_tags())
        assert real_spans["agent"].get_tag("error.message") == str(raised.value)
        assert real_spans["llm"].get_tag("error.message") is None
        assert any("ls" in str(annotation) for annotation in llmobs.annotations)
        assert llmobs.tool_spans == ["shell"]

    async def test_cancellation_during_cleanup_leaves_no_raw_text_on_the_spans(
        self, real_spans, fake_codex, tmp_path, wait_for_task_event
    ):
        import asyncio

        from openai_codex.errors import InternalRpcError

        from airedale.harness.codex import CodexRunner

        marker = "sk-CODEX-MARKER"
        fake_codex.thread_error = InternalRpcError(-32603, marker)
        fake_codex.stop_wait = asyncio.Event()
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        task = asyncio.create_task(
            runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h")
        )
        await wait_for_task_event(fake_codex.stopping, task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for span in real_spans.values():
            assert marker not in (span.get_tag("error.stack") or "")
            assert span.get_tag("error.type") == "asyncio.exceptions.CancelledError"
        assert len(real_spans) == 2

    def test_manifest_reports_cap_and_tools(self, span_tree, llmobs, fake_codex, tmp_path):
        import asyncio
        from types import SimpleNamespace

        from airedale.harness.codex import CodexRunner

        fake_codex.handle.events = [
            SimpleNamespace(
                method="thread/tokenUsage/updated",
                payload=SimpleNamespace(
                    turn_id="turn-1", token_usage=SimpleNamespace(total=SimpleNamespace(total_tokens=1))
                ),
            ),
            SimpleNamespace(
                method="turn/completed", payload=SimpleNamespace(turn=SimpleNamespace(id="turn-1", status="completed"))
            ),
        ]
        runner = CodexRunner(cwd=tmp_path, max_turns=2, allowed_builtin_tools=[], codex_factory=fake_codex.factory)
        asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        metadata = next(
            annotation["metadata"] for annotation in llmobs.annotations if "_dd" in annotation.get("metadata", {})
        )
        manifest = metadata["_dd"]["agent_manifest"]
        assert manifest["max_iterations"] == 2
        assert manifest["tools"] == [{"name": "apply_patch"}]
        assert metadata["codex_unremovable_builtin_tools"] == ["apply_patch"]

    def test_effort_in_agent_metadata(self, span_tree, llmobs, fake_codex, tmp_path):
        import asyncio
        from types import SimpleNamespace

        from airedale.harness.codex import CodexRunner

        fake_codex.handle.events = [
            SimpleNamespace(
                method="thread/tokenUsage/updated",
                payload=SimpleNamespace(
                    turn_id="turn-1", token_usage=SimpleNamespace(total=SimpleNamespace(total_tokens=1))
                ),
            ),
            SimpleNamespace(
                method="turn/completed", payload=SimpleNamespace(turn=SimpleNamespace(id="turn-1", status="completed"))
            ),
        ]
        runner = CodexRunner(cwd=tmp_path, effort="low", codex_factory=fake_codex.factory)
        asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        assert any(annotation.get("metadata", {}).get("effort") == "low" for annotation in llmobs.annotations)

    @pytest.mark.parametrize("stream_error", [False, True])
    def test_cap_keeps_partial_transcript(self, span_tree, llmobs, fake_codex, tmp_path, stream_error):
        import asyncio
        from types import SimpleNamespace

        from openai_codex.errors import TransportClosedError

        from airedale.harness.codex import CodexRunner

        item = SimpleNamespace(
            type="commandExecution",
            id="cmd",
            command="ls",
            cwd="/w",
            aggregated_output="ok",
            exit_code=0,
            status="completed",
        )
        fake_codex.handle.events = [
            SimpleNamespace(method="item/completed", payload=SimpleNamespace(turn_id="turn-1", item=item)),
            *[
                SimpleNamespace(
                    method="thread/tokenUsage/updated",
                    payload=SimpleNamespace(
                        turn_id="turn-1", token_usage=SimpleNamespace(total=SimpleNamespace(total_tokens=n))
                    ),
                )
                for n in (1, 2, 3)
            ],
            SimpleNamespace(
                method="turn/completed",
                payload=SimpleNamespace(turn=SimpleNamespace(id="turn-1", status="interrupted")),
            ),
        ]
        if stream_error:

            async def stream():
                for event in fake_codex.handle.events[:-1]:
                    yield event
                raise TransportClosedError("closed")

            fake_codex.handle.stream = stream
        runner = CodexRunner(cwd=tmp_path, max_turns=2, codex_factory=fake_codex.factory)
        with pytest.raises(RuntimeError, match="codex exceeded max_turns=2"):
            asyncio.run(runner.run(model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"))
        assert fake_codex.handle.interrupts == 1
        assert ("tool:shell", "agent") in span_tree
        assert any("ls" in str(annotation) for annotation in llmobs.annotations)


class TestDefaultRunPath:
    def test_rows_and_tool_spans_get_the_same_marker(self, span_tree, llmobs):
        import asyncio

        call = AgentToolCall(name="test", result="OUT", error="RAW-ERROR-SECRET")
        result = base.AgentRunResult(
            answer="done",
            usage=UsageMetrics(input_tokens=1, output_tokens=2, total_tokens=3),
            tool_calls=[call],
            segments=[call],
        )
        row = asyncio.run(
            _ScriptedRunner(result).run(
                model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"
            )
        )
        assert row.tool_calls[0]["error"] == "tool_error"
        assert any(a.get("metadata", {}).get("error") == "tool_error" for a in llmobs.annotations)

    def test_single_llm_span_then_tool_spans(self, span_tree, llmobs):
        import asyncio

        result = base.AgentRunResult(
            answer="done",
            usage=UsageMetrics(input_tokens=1, output_tokens=2, total_tokens=3),
            tool_calls=[_tool_call()],
        )
        harness_result = asyncio.run(
            _ScriptedRunner(result).run(
                model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"
            )
        )
        assert harness_result.answer == "done"
        assert span_tree == [("agent", None), ("llm", "agent"), ("tool:mcp.apm.search", "agent")]
        assert sum(1 for annotation in llmobs.annotations if "tool_definitions" in annotation) == 1

    def test_missing_usage_still_raises(self, span_tree):
        import asyncio

        result = base.AgentRunResult(answer="done", usage=UsageMetrics(), tool_calls=[])
        with pytest.raises(RuntimeError, match="without reporting token usage"):
            asyncio.run(
                _ScriptedRunner(result).run(
                    model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"
                )
            )

    def test_run_error_wins_over_missing_usage(self, span_tree):
        import asyncio

        result = base.AgentRunResult(answer="", usage=UsageMetrics(), tool_calls=[], error=RuntimeError("boom"))
        with pytest.raises(RuntimeError, match="boom"):
            asyncio.run(
                _ScriptedRunner(result).run(
                    model=MODEL, system_prompt="S", user_prompt="Q", prompt_version="v", harness="h"
                )
            )
