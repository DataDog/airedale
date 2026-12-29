# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for the Codex runner's environment wiring.

`CodexRunner._codex_env()` **always** isolates `CODEX_HOME` to a fresh per-run
dir so the operator's global `~/.codex/config.toml` (MCP servers etc.) never
leaks into a run. Auth is preserved either via env (gateway token /
`OPENAI_API_KEY`) or by seeding only `auth.json` from the operator's real
`CODEX_HOME` into the isolated dir (so `codex login` keeps working without the
global config).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import traceback
from contextlib import suppress
from types import SimpleNamespace

import pytest
from openai_codex import ApprovalMode, Sandbox
from openai_codex.errors import CodexError, InternalRpcError, InvalidRequestError, TransportClosedError
from openai_codex.types import ReasoningEffort, TurnError

from airedale.config.experiment import CODEX_SANDBOXES, ScenarioConfig
from airedale.harness import ClaudeRunner, PiRunner, create_runner, runner_engine
from airedale.harness.base import TOOL_ERROR_MARKERS, AgentThought, AgentToolCall
from airedale.harness.codex import (
    CODEX_BUILTIN_TOOLS,
    CODEX_EFFORTS,
    CODEX_MCP_RESOURCE_TOOLS,
    CODEX_NETWORK_ACCESS_OVERRIDES,
    CODEX_SANDBOX_PRESETS,
    CODEX_UNREMOVABLE_BUILTIN_TOOLS,
    ISOLATED_CODEX_HOME_DIRNAME,
    CodexRunner,
    _codex_output_segments,
    codex_sandbox_plan,
    codex_tool_plan,
    read_codex_turn,
)
from airedale.mcp import McpServerSpec
from airedale.types import ModelSpec

ENGINE_CASES = [
    ("anthropic/claude-sonnet-4-6", "pi", "pi", PiRunner),
    ("openai/gpt-5.5", "pi", "pi", PiRunner),
    ("anthropic/claude-sonnet-4-6", "native", "claude", ClaudeRunner),
    ("openai/gpt-5.5", "native", "codex", CodexRunner),
]


class TestRunnerEngine:
    @pytest.mark.parametrize(("label", "harness", "engine", "runner_class"), ENGINE_CASES)
    def test_runner_engine(self, label, harness, engine, runner_class):
        scenario = ScenarioConfig(name="s", harness=harness)
        assert runner_engine(ModelSpec.parse(label), scenario) == engine

    @pytest.mark.parametrize(
        ("label", "harness", "runner_class"),
        [(label, harness, runner_class) for label, harness, _, runner_class in ENGINE_CASES],
    )
    def test_create_runner_matches_runner_engine(self, label, harness, runner_class, tmp_path):
        scenario = ScenarioConfig(name="s", harness=harness)
        model = ModelSpec.parse(label)
        assert isinstance(create_runner(model, scenario=scenario, gateway=None, cwd=str(tmp_path)), runner_class)


def _item(**fields):
    """Build a Codex ThreadItem-like object (attribute access, ``.root`` = self)."""
    ns = SimpleNamespace(**fields)
    ns.root = ns
    return ns


def _operator_home_with_auth(tmp_path, monkeypatch, *, with_auth: bool):
    """Point CODEX_HOME at a throwaway operator home, optionally with auth.json."""
    operator = tmp_path / "operator-codex-home"
    operator.mkdir()
    if with_auth:
        (operator / "auth.json").write_text('{"tokens": "operator"}')
    # Also drop a config.toml the run must NOT pick up.
    (operator / "config.toml").write_text("[mcp_servers.leaky]\nurl = 'http://x'\n")
    monkeypatch.setenv("CODEX_HOME", str(operator))
    return operator


class TestCodexDeadlineCancel:
    async def test_deadline_exits_codex_context(self, tmp_path, monkeypatch, private_report_dir):
        monkeypatch.setenv("OPENAI_API_KEY", "test")
        home = tmp_path / "operator"
        home.mkdir()
        monkeypatch.setenv("CODEX_HOME", str(home))
        exits = []
        stream_started = asyncio.Event()
        stream_closed = []

        class Turn:
            async def stream(self):
                stream_started.set()
                try:
                    await asyncio.Event().wait()
                    yield None
                finally:
                    stream_closed.append(True)

        class Thread:
            async def turn(self, *args, **kwargs):
                return Turn()

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                exits.append(True)

            async def thread_start(self, **kwargs):
                return Thread()

        runner = CodexRunner(cwd=tmp_path, codex_factory=lambda config: Client())
        async with asyncio.timeout(20):
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.2):
                    await runner.run(
                        model=ModelSpec.parse("openai/gpt-4o"),
                        system_prompt="S",
                        user_prompt="Q",
                        prompt_version="v",
                        harness="h",
                    )
        assert stream_started.is_set()
        assert stream_closed == [True]
        assert len(exits) == 1
        assert not list(private_report_dir.glob("codex-run-*.log"))


def _event(method, **fields):
    return SimpleNamespace(method=method, payload=SimpleNamespace(**fields))


def _completed(status="completed", error=None):
    return _event("turn/completed", turn=SimpleNamespace(id="turn-1", status=status, error=error))


def _run_fake(runner):
    return asyncio.run(
        runner._run_agent(
            model=ModelSpec.parse("openai/gpt-5.5"),
            system_prompt="system",
            user_prompt="user",
            trace_headers={},
            progress=None,
        )
    )


def test_canonical_tool_rules_codex(tmp_path, fake_codex):
    from support.canonical_tools import assert_cross_engine_result

    fake_codex.handle.events = [
        _event(
            "item/completed",
            turn_id="turn-1",
            item=_item(type="commandExecution", id="a", command="true", status="completed"),
        ),
        _event(
            "item/completed", turn_id="turn-1", item=_item(type="fileChange", id="b", changes=[], status="completed")
        ),
        _event(
            "item/completed",
            turn_id="turn-1",
            item=_item(type="mcpToolCall", id="c", server="docs-api", tool="get-page", status="completed"),
        ),
        _event("item/completed", turn_id="turn-1", item=_item(type="agentMessage", text="ok", phase="final_answer")),
        _usage_event(5, input_tokens=2, output_tokens=3),
        _completed(),
    ]
    runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
    result = asyncio.run(
        runner.run(
            model=ModelSpec.parse("openai/gpt-5.5"), system_prompt="s", user_prompt="q", prompt_version="v", harness="h"
        )
    )
    assert_cross_engine_result(result.to_output_data())
    assert [call["name"] for call in result.tool_calls] == ["shell", "apply_patch", "mcp.docs-api.get-page"]
    assert [call["canonical_name"] for call in result.tool_calls] == [
        "tool.shell",
        "tool.file_change",
        "mcp.docs-api.get-page",
    ]
    assert [set(call["metadata"]) for call in result.tool_calls] == [
        {"source", "tool_id", "status", "exit_code", "duration_ms", "command_source"},
        {"source", "tool_id", "status", "file_count"},
        {"source", "tool_id", "server", "tool", "status", "duration_ms"},
    ]


class TestCodexTurnReader:
    def test_completed_turn_gives_answer_usage_and_items(self, fake_codex, tmp_path):
        usage = SimpleNamespace(total=SimpleNamespace(input_tokens=2, output_tokens=3, total_tokens=5))
        fake_codex.handle.events = [
            _event(
                "item/completed", turn_id="turn-1", item=_item(type="webSearch", id="a", query="first", action=None)
            ),
            _event("thread/tokenUsage/updated", turn_id="turn-1", token_usage=usage),
            _event(
                "item/completed", turn_id="turn-1", item=_item(type="webSearch", id="b", query="second", action=None)
            ),
            _event("thread/tokenUsage/updated", turn_id="turn-1", token_usage=usage),
            _event(
                "item/completed", turn_id="turn-1", item=_item(type="agentMessage", text="answer", phase="final_answer")
            ),
            _completed(),
        ]
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        assert result.answer == "answer"
        assert result.usage.total_tokens == 5
        assert [item.arguments["query"] for item in result.tool_calls] == ["first", "second"]
        assert fake_codex.handle.reads == 1

    def test_single_reader(self, fake_codex):
        fake_codex.handle.events = [_completed()]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=None, drain_seconds=0))
        assert result.status == "completed"
        assert fake_codex.handle.reads == 1

    def test_events_of_another_turn_are_ignored(self, fake_codex):
        fake_codex.handle.events = [
            _event("item/completed", turn_id="other", item=object()),
            _event("thread/tokenUsage/updated", turn_id="other", token_usage=object()),
            _completed(),
        ]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=None, drain_seconds=0))
        assert result.items == [] and result.usage is None

    def test_foreign_interrupt_fails_the_run(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed("interrupted")]
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        assert str(result.error) == "codex turn interrupted"

    def test_missing_completion_gives_no_status(self, fake_codex):
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=None, drain_seconds=0))
        assert result.status is None


def _usage_event(total, *, input_tokens=0, output_tokens=0):
    total_usage = SimpleNamespace(total_tokens=total, input_tokens=input_tokens, output_tokens=output_tokens)
    return _event("thread/tokenUsage/updated", turn_id="turn-1", token_usage=SimpleNamespace(total=total_usage))


class TestCodexTurnCap:
    def test_cap_interrupts_and_fails(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_usage_event(n) for n in (1, 2, 3)] + [_completed("interrupted")]
        result = _run_fake(CodexRunner(cwd=tmp_path, max_turns=2, codex_factory=fake_codex.factory))
        assert str(result.error) == "codex exceeded max_turns=2"
        assert fake_codex.handle.interrupts == 1

    def test_interrupt_race_with_completed_turn(self, fake_codex):
        fake_codex.handle.interrupt_error = InvalidRequestError(-32600, "no active turn")
        items = [_item(type="agentMessage", text=str(n), phase="final_answer") for n in (1, 2, 3)]
        fake_codex.handle.events = [
            event
            for n, item in enumerate(items, 1)
            for event in (_event("item/completed", turn_id="turn-1", item=item), _usage_event(n))
        ] + [_completed()]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=1))
        assert result.cap_exceeded and result.status == "completed"
        assert result.model_requests == 3 and result.items == items
        assert result.usage.total.total_tokens == 3

    def test_other_interrupt_error_stops_at_once(self, fake_codex, caplog):
        marker = MARKER
        fake_codex.handle.interrupt_error = CodexError(marker)
        fake_codex.handle.events = [_usage_event(n) for n in (1, 2, 3)] + [_completed()]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=30))
        assert marker not in caplog.text
        assert result.cap_exceeded and result.status is None
        assert result.kept_errors == [fake_codex.handle.interrupt_error]
        assert any(r.getMessage().startswith("Codex interrupt failed (CodexError at ") for r in caplog.records)

    def test_no_completion_after_interrupt(self, fake_codex):
        async def stream():
            for n in (1, 2, 3):
                yield _usage_event(n)
            await asyncio.Event().wait()

        fake_codex.handle.stream = stream
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=0.05))
        assert result.cap_exceeded and result.status is None

    def test_interrupt_without_reply_obeys_deadline_and_closes_stream(self, fake_codex):
        closed = []
        cancelled = []
        item = _item(type="agentMessage", text="partial", phase="final_answer")

        async def stream():
            try:
                yield _event("item/completed", turn_id="turn-1", item=item)
                for n in (1, 2, 3):
                    yield _usage_event(n)
                await asyncio.Event().wait()
            finally:
                closed.append(True)

        async def interrupt():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

        fake_codex.handle.stream = stream
        fake_codex.handle.interrupt = interrupt

        async def run():
            return await asyncio.wait_for(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=0.05), 1)

        result = asyncio.run(run())
        assert result.cap_exceeded and result.items == [item]
        assert result.usage.total.total_tokens == 3
        assert closed == [True] and cancelled == [True]

    def test_interrupt_and_stream_share_one_deadline(self, fake_codex, monkeypatch):
        timeouts = []
        wait_for = asyncio.wait_for

        async def record_wait(awaitable, timeout):
            timeouts.append(timeout)
            return await wait_for(awaitable, timeout)

        async def stream():
            for n in (1, 2, 3):
                yield _usage_event(n)
            await asyncio.Event().wait()

        async def interrupt():
            await asyncio.sleep(0.05)

        fake_codex.handle.stream = stream
        fake_codex.handle.interrupt = interrupt
        monkeypatch.setattr(asyncio, "wait_for", record_wait)
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=0.15))
        assert result.cap_exceeded
        assert len(timeouts) == 2 and timeouts[1] <= timeouts[0] - 0.04

    def test_stream_error_before_cap_is_kept(self, fake_codex):
        async def stream():
            yield _usage_event(1)
            raise TransportClosedError("closed")

        fake_codex.handle.stream = stream
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=1))
        assert isinstance(result.stream_error, TransportClosedError)
        assert result.model_requests == 1

    def test_duplicate_usage_counts_once(self, fake_codex):
        fake_codex.handle.events = [_usage_event(1), _usage_event(1), _completed()]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=1))
        assert result.model_requests == 1

    def test_usage_without_total_tokens(self, fake_codex):
        fake_codex.handle.events = [_usage_event(0, input_tokens=n, output_tokens=1) for n in (1, 2, 3)] + [
            _completed()
        ]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=1))
        assert result.model_requests == 3 and result.cap_exceeded

    def test_under_the_cap(self, fake_codex):
        fake_codex.handle.events = [_usage_event(1), _usage_event(2), _completed()]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=2, drain_seconds=1))
        assert not result.cap_exceeded and fake_codex.handle.interrupts == 0

    def test_no_cap(self, fake_codex):
        fake_codex.handle.events = [_usage_event(n) for n in range(1, 6)] + [_completed()]
        result = asyncio.run(read_codex_turn(fake_codex.handle, max_turns=None, drain_seconds=1))
        assert result.model_requests == 5 and fake_codex.handle.interrupts == 0


MARKER = "sk-CODEX-MARKER"
SECOND_MARKER = "sk-CODEX-SECOND"


def _text(error):
    return "\n".join(
        [str(error), repr(error), repr(getattr(error, "__notes__", None)), "".join(traceback.format_exception(error))]
    )


def _assert_no_marker(marker, error, caplog):
    pending = [error]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        assert marker not in _text(current)
        pending.extend(link for link in (current.__context__, current.__cause__) if link is not None)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    for record in caplog.records:
        assert marker not in record.getMessage()
        assert marker not in (record.exc_text or "")
        if record.name.startswith("airedale"):
            assert not record.exc_info


def _report_text(directory, error_text):
    files = list(directory.glob("codex-run-*.log"))
    if os.name == "nt":
        assert not files
        assert error_text.endswith("; no private file was written")
        return None
    [path] = files
    assert path.stat().st_mode & 0o777 == 0o600
    assert error_text.endswith(f"; raw diagnostics in the private file {path}")
    return path.read_text(encoding="utf-8")


def _error_record(caplog):
    [record] = [r for r in caplog.records if r.name == "airedale.harness.codex" and r.levelno == logging.ERROR]
    assert record.getMessage().startswith("Codex eval run failed: ")
    return record.getMessage()


def _command_item():
    return _item(
        type="commandExecution",
        id="cmd",
        command="ls",
        cwd="/w",
        aggregated_output="ok",
        exit_code=0,
        status="completed",
    )


class TestCodexFailedRunReport:
    @pytest.mark.parametrize("link", ["context", "cause", "notes"])
    def test_privacy_check_inspects_suppressed_exception_chains(self, link, caplog):
        safe = RuntimeError("safe")
        nested = RuntimeError("nested")
        nested.__context__ = safe
        if link == "notes":
            nested.add_note(MARKER)
            safe.__context__ = nested
        elif link == "context":
            nested.add_note(MARKER)
            safe.__context__ = nested
            safe.__suppress_context__ = True
        else:
            nested.add_note(MARKER)
            safe.__cause__ = nested
        with pytest.raises(AssertionError):
            _assert_no_marker(MARKER, safe, caplog)

    def test_privacy_check_handles_cycles(self, caplog):
        first, second = RuntimeError("one"), RuntimeError("two")
        first.__context__ = second
        second.__cause__ = first
        _assert_no_marker(MARKER, first, caplog)

    @pytest.mark.parametrize(
        ("stage", "prefix"),
        [
            ("start_error", "codex could not start (TransportClosedError at "),
            ("thread_error", "codex could not create the thread (InternalRpcError at "),
            ("turn_start_error", "codex could not start the turn (CodexError at "),
        ],
    )
    def test_client_lifecycle_error_goes_only_to_the_report(
        self, stage, prefix, fake_codex, tmp_path, private_report_dir, caplog
    ):
        marker = MARKER
        errors = {
            "start_error": TransportClosedError(f"Codex process closed stdout. stderr_tail={marker}"),
            "thread_error": InternalRpcError(-32603, marker),
            "turn_start_error": CodexError(marker),
            "stop_error": CodexError(marker),
        }
        setattr(fake_codex.thread if stage == "turn_start_error" else fake_codex, stage, errors[stage])
        fake_codex.handle.events = [_completed()]
        with pytest.raises(RuntimeError) as raised:
            _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        _assert_no_marker(marker, raised.value, caplog)
        assert str(raised.value).startswith(prefix)
        if stage == "thread_error":
            assert fake_codex.thread.turn_kwargs is None
        report = _report_text(private_report_dir, str(raised.value))
        if report is not None:
            assert marker in report
        assert _error_record(caplog) == f"Codex eval run failed: {raised.value}"

    def test_stream_error_keeps_the_partial_transcript(self, fake_codex, tmp_path, private_report_dir, caplog):
        marker = MARKER

        async def stream():
            yield _event("item/completed", turn_id="turn-1", item=_command_item())
            raise TransportClosedError(marker)

        fake_codex.handle.stream = stream
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        _assert_no_marker(marker, result.error, caplog)
        assert str(result.error).startswith("codex turn stream failed (TransportClosedError at ")
        assert isinstance(result.segments[0], AgentToolCall) and result.segments[0].name == "shell"
        report = _report_text(private_report_dir, str(result.error))
        if report is not None:
            assert marker in report

    def test_failed_turn_keeps_the_partial_transcript(self, fake_codex, tmp_path, private_report_dir, caplog):
        marker, marker2 = MARKER, SECOND_MARKER
        error = TurnError.model_validate(
            {
                "message": marker,
                "additionalDetails": marker2,
                "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 502}},
            }
        )
        fake_codex.handle.events = [
            _event("item/completed", turn_id="turn-1", item=_command_item()),
            _usage_event(2),
            _completed("failed", error),
        ]
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        _assert_no_marker(marker, result.error, caplog)
        _assert_no_marker(marker2, result.error, caplog)
        assert str(result.error).startswith("codex turn failed with status failed")
        assert isinstance(result.segments[0], AgentToolCall) and result.segments[0].name == "shell"
        assert result.usage.total_tokens == 2
        report = _report_text(private_report_dir, str(result.error))
        if report is not None:
            assert "== provider message of the failed turn ==" in report
            assert f"message: {marker}" in report and f"additional details: {marker2}" in report
            assert 'codex error info: {"httpConnectionFailed":{"httpStatusCode":502}}' in report

    def test_failed_turn_without_raw_value_writes_no_report(self, fake_codex, tmp_path, private_report_dir, caplog):
        fake_codex.handle.events = [_completed("failed")]
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        assert str(result.error) == "codex turn failed with status failed"
        assert not list(private_report_dir.glob("codex-run-*.log"))
        assert not [r for r in caplog.records if r.levelno == logging.ERROR]

    def test_missing_completion_keeps_the_partial_transcript(self, fake_codex, tmp_path, private_report_dir):
        fake_codex.handle.events = [_event("item/completed", turn_id="turn-1", item=_command_item())]
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        assert str(result.error) == "turn completed event not received"
        assert isinstance(result.segments[0], AgentToolCall) and result.segments[0].name == "shell"
        assert not list(private_report_dir.glob("codex-run-*.log"))

    def test_interrupt_error_after_the_cap_goes_only_to_the_report(
        self, fake_codex, tmp_path, private_report_dir, caplog
    ):
        marker = MARKER
        fake_codex.handle.interrupt_error = CodexError(marker)
        fake_codex.handle.events = [_usage_event(n) for n in (1, 2, 3)]
        result = _run_fake(CodexRunner(cwd=tmp_path, max_turns=2, codex_factory=fake_codex.factory))
        _assert_no_marker(marker, result.error, caplog)
        assert str(result.error).startswith("codex exceeded max_turns=2")
        assert any(r.getMessage().startswith("Codex interrupt failed (CodexError at ") for r in caplog.records)
        report = _report_text(private_report_dir, str(result.error))
        if report is not None:
            assert marker in report and "== other values kept out of the error, the logs and the spans ==" in report

    def test_cap_without_raw_value_keeps_its_text(self, fake_codex, tmp_path, private_report_dir):
        fake_codex.handle.events = [_usage_event(n) for n in (1, 2, 3)] + [_completed("interrupted")]
        result = _run_fake(CodexRunner(cwd=tmp_path, max_turns=2, codex_factory=fake_codex.factory))
        assert str(result.error) == "codex exceeded max_turns=2"
        assert not list(private_report_dir.glob("codex-run-*.log"))

    @pytest.mark.parametrize("source", ["probe", "turn"])
    def test_interrupted_turn_with_raw_value_writes_report(
        self, source, fake_codex, tmp_path, private_report_dir, caplog
    ):
        marker = MARKER
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        if source == "probe":
            runner._mcp_probe_notes = [f"stderr of MCP server 'echo' during the metadata probe (last bytes):\n{marker}"]
        fake_codex.handle.events = [_completed("interrupted", TurnError(message=marker) if source == "turn" else None)]
        result = _run_fake(runner)
        _assert_no_marker(marker, result.error, caplog)
        assert str(result.error).startswith("codex turn interrupted")
        report = _report_text(private_report_dir, str(result.error))
        if report is not None:
            assert marker in report

    @pytest.mark.skipif(os.name == "nt", reason="private reports are unavailable on Windows")
    def test_report_contents_and_limit(self, fake_codex, tmp_path, private_report_dir):
        fake_codex.handle.events = [
            _usage_event(1),
            _usage_event(2),
            _completed("failed", TurnError(message="x" * 30000)),
        ]
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        report = _report_text(private_report_dir, str(result.error))
        assert (
            report.splitlines()[0]
            == "Raw diagnostics of a failed Codex run. They can hold credentials: keep this file private."
        )
        for field in (
            "model: openai/gpt-5.5",
            "failed step: codex turn failed with status failed",
            "thread: thread-1",
            "turn: turn-1",
            "turn status: failed",
            "model requests: 2",
        ):
            assert field in report
        assert "x" * 20000 in report and "x" * 20001 not in report

    def test_report_keeps_the_stream_error_when_the_stream_close_fails(
        self, fake_codex, tmp_path, private_report_dir, caplog
    ):
        marker, marker2 = MARKER, SECOND_MARKER

        class Stream:
            async def __anext__(self):
                raise CodexError(marker)

            async def aclose(self):
                raise CodexError(marker2)

        fake_codex.handle.stream = lambda: Stream()
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        _assert_no_marker(marker, result.error, caplog)
        _assert_no_marker(marker2, result.error, caplog)
        assert str(result.error).startswith("codex turn stream failed (CodexError at ")
        report = _report_text(private_report_dir, str(result.error))
        if report is not None:
            assert marker in report and marker2 in report

    def test_client_cleanup_error_after_reader_error_keeps_both(self, fake_codex, tmp_path, private_report_dir, caplog):
        async def stream():
            yield _event("item/completed", turn_id="turn-1", item=_command_item())
            raise ValueError(MARKER)

        fake_codex.handle.stream = stream
        fake_codex.stop_error = CodexError(SECOND_MARKER)
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        _assert_no_marker(MARKER, result.error, caplog)
        _assert_no_marker(SECOND_MARKER, result.error, caplog)
        assert str(result.error).startswith("codex turn stream failed (CodexError at ")
        assert isinstance(result.segments[0], AgentToolCall)
        report = _report_text(private_report_dir, str(result.error))
        if report is not None:
            assert MARKER in report and SECOND_MARKER in report

    @pytest.mark.parametrize("failure", ["stream-close", "client-stop"])
    def test_cleanup_failure_keeps_partial_transcript(self, failure, fake_codex, tmp_path, private_report_dir, caplog):
        marker = MARKER
        events = [_event("item/completed", turn_id="turn-1", item=_command_item()), _usage_event(2)]
        if failure == "stream-close":

            class Stream:
                def __init__(self):
                    self.events = iter(events)

                async def __anext__(self):
                    try:
                        return next(self.events)
                    except StopIteration:
                        raise StopAsyncIteration from None

                async def aclose(self):
                    raise CodexError(marker)

            fake_codex.handle.stream = lambda: Stream()
            prefix = "codex turn stream failed (CodexError at "
        else:
            fake_codex.handle.events = [*events, _completed()]
            fake_codex.stop_error = CodexError(marker)
            prefix = "codex could not stop (CodexError at "
        result = _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        _assert_no_marker(marker, result.error, caplog)
        assert str(result.error).startswith(prefix)
        assert result.usage.total_tokens == 2
        assert isinstance(result.segments[0], AgentToolCall) and result.segments[0].name == "shell"
        report = _report_text(private_report_dir, str(result.error))
        if report is not None:
            assert marker in report

    @pytest.mark.parametrize("failure", ["writer", "directory"])
    def test_report_write_failure_keeps_the_run_error(
        self, failure, fake_codex, tmp_path, private_report_dir, caplog, monkeypatch
    ):
        import airedale.harness.codex as codex_module

        if failure == "directory" and os.name == "nt":
            pytest.skip("POSIX mode check")
        marker = MARKER
        fake_codex.thread_error = InternalRpcError(-32603, marker)
        if failure == "writer":

            def fail(*args, **kwargs):
                raise OSError(marker)

            monkeypatch.setattr(codex_module, "open_private_report", fail, raising=False)
        else:
            private_report_dir.chmod(0o755)
        with pytest.raises(RuntimeError) as raised:
            _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        _assert_no_marker(marker, raised.value, caplog)
        assert str(raised.value).endswith("; no private file was written")
        assert _error_record(caplog) == f"Codex eval run failed: {raised.value}"
        assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
            "Unable to write the private report of the failed Codex run"
        ]
        assert not list(private_report_dir.glob("codex-run-*.log"))

    @pytest.mark.parametrize("probe_note", [False, True])
    async def test_cancellation_writes_no_report(
        self, probe_note, fake_codex, tmp_path, private_report_dir, caplog, wait_for_task_event
    ):
        started = asyncio.Event()

        async def stream():
            started.set()
            await asyncio.Event().wait()
            yield None

        fake_codex.handle.stream = stream
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        if probe_note:
            runner._mcp_probe_notes = [MARKER]
        task = asyncio.create_task(
            runner._run_agent(
                model=ModelSpec.parse("openai/gpt-5.5"),
                system_prompt="s",
                user_prompt="u",
                trace_headers={},
                progress=None,
            )
        )
        await wait_for_task_event(started, task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled() and not list(private_report_dir.glob("codex-run-*.log"))
        assert not [r for r in caplog.records if r.levelno == logging.ERROR]

    @pytest.mark.parametrize("kind", ["external", "deadline"])
    async def test_sdk_error_during_cancellation_keeps_the_cancellation(
        self, kind, fake_codex, tmp_path, private_report_dir, caplog, wait_for_task_event
    ):
        marker = MARKER
        started = asyncio.Event()

        async def stream():
            started.set()
            await asyncio.Event().wait()
            yield None

        fake_codex.handle.stream = stream
        fake_codex.stop_error = CodexError(marker)
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)

        async def run():
            return await runner._run_agent(
                model=ModelSpec.parse("openai/gpt-5.5"),
                system_prompt="s",
                user_prompt="u",
                trace_headers={},
                progress=None,
            )

        if kind == "external":
            task = asyncio.create_task(run())
            await wait_for_task_event(started, task)
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as raised:
                await task
            assert task.cancelled()
        else:
            with pytest.raises(TimeoutError) as raised:
                async with asyncio.timeout(0.2):
                    await run()
        _assert_no_marker(marker, raised.value, caplog)
        message = _error_record(caplog)
        assert message.startswith("Codex eval run failed: codex turn stream failed (CodexError at ")
        report = _report_text(private_report_dir, message)
        if report is not None:
            assert marker in report

    async def test_wait_for_task_event_reports_early_failure(self, wait_for_task_event):
        async def fail():
            raise RuntimeError("runner stopped")

        task = asyncio.create_task(fail())
        with pytest.raises(RuntimeError, match="runner stopped"):
            await wait_for_task_event(asyncio.Event(), task)

    async def test_old_cancellation_does_not_change_a_new_sdk_error(self, fake_codex, tmp_path, caplog):
        fake_codex.thread_error = InternalRpcError(-32603, MARKER)
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)

        async def run_after_cancellation():
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.sleep(0)
            assert task.cancelling() > 0
            try:
                with pytest.raises(RuntimeError) as raised:
                    await runner._run_agent(
                        model=ModelSpec.parse("openai/gpt-5.5"),
                        system_prompt="s",
                        user_prompt="u",
                        trace_headers={},
                        progress=None,
                    )
                _assert_no_marker(MARKER, raised.value, caplog)
                assert str(raised.value).startswith("codex could not create the thread (InternalRpcError at ")
            finally:
                task.uncancel()

        await asyncio.create_task(run_after_cancellation())

    async def test_sdk_error_after_an_inner_timeout_is_not_a_cancellation(self, fake_codex, tmp_path, caplog):
        marker = MARKER

        async def thread_start(**kwargs):
            try:
                await asyncio.wait_for(asyncio.Event().wait(), 0.01)
            except TimeoutError:
                raise CodexError(marker)  # noqa: B904 - retain the timeout context for this check

        fake_codex.thread_start = thread_start
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        with pytest.raises(RuntimeError) as raised:
            await runner._run_agent(
                model=ModelSpec.parse("openai/gpt-5.5"),
                system_prompt="s",
                user_prompt="u",
                trace_headers={},
                progress=None,
            )
        _assert_no_marker(marker, raised.value, caplog)
        assert str(raised.value).startswith("codex could not create the thread (CodexError at ")

    @pytest.mark.parametrize("source", ["stream", "turn", "interrupt"])
    async def test_cancellation_during_cleanup_reports_retained_errors(
        self, source, fake_codex, tmp_path, private_report_dir, caplog, wait_for_task_event
    ):
        marker = MARKER
        if source == "stream":

            async def stream():
                raise CodexError(marker)
                yield None

            fake_codex.handle.stream = stream
        elif source == "turn":
            fake_codex.handle.events = [_completed("failed", TurnError(message=marker))]
        else:
            fake_codex.handle.interrupt_error = CodexError(marker)
            fake_codex.handle.events = [_usage_event(1), _usage_event(2)]
        fake_codex.stop_wait = asyncio.Event()
        runner = CodexRunner(cwd=tmp_path, max_turns=1, codex_factory=fake_codex.factory)
        task = asyncio.create_task(
            runner._run_agent(
                model=ModelSpec.parse("openai/gpt-5.5"),
                system_prompt="s",
                user_prompt="u",
                trace_headers={},
                progress=None,
            )
        )
        await wait_for_task_event(fake_codex.stopping, task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as raised:
            await task
        assert task.cancelled()
        _assert_no_marker(marker, raised.value, caplog)
        report = _report_text(private_report_dir, _error_record(caplog))
        if report is not None:
            assert marker in report

    async def test_cancellation_during_cleanup_of_an_sdk_error(
        self, fake_codex, tmp_path, private_report_dir, caplog, wait_for_task_event
    ):
        marker = MARKER
        fake_codex.thread_error = InternalRpcError(-32603, marker)
        fake_codex.stop_wait = asyncio.Event()
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        task = asyncio.create_task(
            runner._run_agent(
                model=ModelSpec.parse("openai/gpt-5.5"),
                system_prompt="s",
                user_prompt="u",
                trace_headers={},
                progress=None,
            )
        )
        await wait_for_task_event(fake_codex.stopping, task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as raised:
            await task
        _assert_no_marker(marker, raised.value, caplog)
        report = _report_text(private_report_dir, _error_record(caplog))
        if report is not None:
            assert marker in report


class TestCodexEffort:
    @pytest.mark.parametrize("effort", ["low", "medium"])
    def test_effort_sent(self, fake_codex, tmp_path, effort):
        fake_codex.handle.events = [_completed()]
        _run_fake(CodexRunner(cwd=tmp_path, effort=effort, codex_factory=fake_codex.factory))
        assert fake_codex.thread.turn_kwargs["effort"] == ReasoningEffort(effort)

    def test_no_effort_sends_nothing(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed()]
        _run_fake(CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory))
        assert "effort" not in fake_codex.thread.turn_kwargs

    def test_unknown_effort_refused(self, fake_codex, tmp_path):
        runner = CodexRunner(cwd=tmp_path, effort="hgih", codex_factory=fake_codex.factory)
        with pytest.raises(ValueError, match="unsupported Codex effort 'hgih'"):
            asyncio.run(
                runner.run(
                    model=ModelSpec.parse("openai/gpt-5.5"),
                    system_prompt="S",
                    user_prompt="Q",
                    prompt_version="v",
                    harness="h",
                )
            )
        assert fake_codex.config is None

    def test_effort_list_matches_sdk(self):
        assert tuple(member.value for member in ReasoningEffort) == CODEX_EFFORTS


class TestCodexSandbox:
    def test_default_is_read_only_on_thread_and_turn(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed()]
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        _run_fake(runner)
        assert fake_codex.start_kwargs["sandbox"] == Sandbox.read_only
        assert fake_codex.thread.turn_kwargs["sandbox"] == Sandbox.read_only
        assert not set(CODEX_NETWORK_ACCESS_OVERRIDES) & set(fake_codex.config.config_overrides)
        assert runner._run_metadata()["codex_sandbox"] == "read-only"
        assert "codex_network_access" not in runner._run_metadata()

    @pytest.mark.parametrize(
        ("sandbox", "preset"),
        [("workspace-write", Sandbox.workspace_write), ("danger-full-access", Sandbox.full_access)],
    )
    def test_sandbox_without_network_on_thread_and_turn(self, fake_codex, tmp_path, sandbox, preset):
        fake_codex.handle.events = [_completed()]
        _run_fake(CodexRunner(cwd=tmp_path, sandbox=sandbox, codex_factory=fake_codex.factory))
        assert fake_codex.start_kwargs["sandbox"] == preset
        assert fake_codex.thread.turn_kwargs["sandbox"] == preset
        assert not set(CODEX_NETWORK_ACCESS_OVERRIDES) & set(fake_codex.config.config_overrides)

    def test_workspace_write_with_network(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed()]
        runner = CodexRunner(
            cwd=tmp_path, sandbox="workspace-write", network_access=True, codex_factory=fake_codex.factory
        )
        _run_fake(runner)
        assert fake_codex.start_kwargs["sandbox"] == Sandbox.workspace_write
        # A turn preset would send networkAccess=false and replace the thread policy.
        assert "sandbox" not in fake_codex.thread.turn_kwargs
        overrides = fake_codex.config.config_overrides
        assert "sandbox_workspace_write.network_access=true" in overrides
        # The thread policy also takes the workdir's .codex/config.toml: pin the values the turn preset sends.
        assert "sandbox_workspace_write.writable_roots=[]" in overrides
        assert "sandbox_workspace_write.exclude_slash_tmp=false" in overrides
        assert "sandbox_workspace_write.exclude_tmpdir_env_var=false" in overrides
        metadata = runner._run_metadata()
        assert (metadata["codex_sandbox"], metadata["codex_network_access"]) == ("workspace-write", True)

    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"sandbox": "full-access"}, "unsupported Codex sandbox 'full-access'"),
            ({"sandbox": "read-only", "network_access": True}, "requires the 'workspace-write' sandbox"),
            ({"sandbox": "danger-full-access", "network_access": True}, "requires the 'workspace-write' sandbox"),
        ],
    )
    def test_invalid_settings_refused_before_codex_starts(self, fake_codex, tmp_path, kwargs, message):
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory, **kwargs)
        with pytest.raises(ValueError, match=message):
            asyncio.run(
                runner.run(
                    model=ModelSpec.parse("openai/gpt-5.5"),
                    system_prompt="S",
                    user_prompt="Q",
                    prompt_version="v",
                    harness="h",
                )
            )
        assert fake_codex.config is None

    def test_create_runner_passes_scenario_settings(self, tmp_path):
        scenario = ScenarioConfig(name="s", codex_sandbox="workspace-write", codex_network_access=True)
        runner = create_runner(ModelSpec.parse("openai/gpt-5.5"), scenario=scenario, gateway=None, cwd=str(tmp_path))
        assert isinstance(runner, CodexRunner)
        assert (runner.sandbox, runner.network_access) == ("workspace-write", True)

    def test_presets_cover_config_names_and_sdk(self):
        assert tuple(CODEX_SANDBOX_PRESETS) == CODEX_SANDBOXES
        assert set(CODEX_SANDBOX_PRESETS.values()) == set(Sandbox)

    def test_plan(self):
        assert codex_sandbox_plan("read-only", network_access=False).config_overrides == ()
        plan = codex_sandbox_plan("workspace-write", network_access=True)
        assert (plan.thread_sandbox, plan.turn_sandbox) == (Sandbox.workspace_write, None)
        assert plan.config_overrides == CODEX_NETWORK_ACCESS_OVERRIDES


class TestCodexKeepSession:
    def test_thread_is_ephemeral_without_keep_session(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed()]
        runner = CodexRunner(cwd=tmp_path, codex_factory=fake_codex.factory)
        _run_fake(runner)
        assert fake_codex.start_kwargs["ephemeral"] is True
        assert "codex_keep_session" not in runner._run_metadata()

    def test_thread_is_not_ephemeral_with_keep_session(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed()]
        runner = CodexRunner(cwd=tmp_path, keep_session=True, codex_factory=fake_codex.factory)
        _run_fake(runner)
        assert fake_codex.start_kwargs["ephemeral"] is False
        assert runner._run_metadata()["codex_keep_session"] is True

    @pytest.mark.parametrize("keep_session", [True, False])
    def test_create_runner_passes_keep_session(self, tmp_path, keep_session):
        scenario = ScenarioConfig(name="s", codex_keep_session=keep_session)
        runner = create_runner(ModelSpec.parse("openai/gpt-5.5"), scenario=scenario, gateway=None, cwd=str(tmp_path))
        assert isinstance(runner, CodexRunner)
        assert runner.keep_session is keep_session


class TestCodexOutputSegments:
    """The extraction must capture built-in tool activity, not just MCP calls.

    Regression: a Codex run that only shelled into a checkout previously reported
    zero tool usage because ``commandExecution`` items were dropped.
    """

    def test_mcp_tool_call_sets_the_identity(self):
        item = _item(type="mcpToolCall", id="m1", server="docs-api", tool="get-page", status="completed")
        (call,) = _codex_output_segments([item])
        assert isinstance(call, AgentToolCall)
        assert call.mcp_identity == ("docs-api", "get-page")
        assert "mcp_identity" not in call.to_record()

    def test_mcp_call_error_message_is_not_copied(self):
        (call,) = _codex_output_segments(
            [
                _item(
                    type="mcpToolCall",
                    server="apm",
                    tool="search",
                    status="failed",
                    result=None,
                    error=SimpleNamespace(message="MCP-RAW-ERROR"),
                )
            ]
        )
        assert isinstance(call, AgentToolCall)
        assert call.error == "mcp_tool_failed"
        assert call.result is None
        assert "MCP-RAW-ERROR" not in json.dumps(call.to_record())

    def test_mcp_error_result_gets_the_marker_and_keeps_the_output(self):
        result = {"content": ["ISERR-OUTPUT"]}
        (call,) = _codex_output_segments([_item(type="mcpToolCall", status="failed", error=None, result=result)])
        assert isinstance(call, AgentToolCall)
        assert call.error == "mcp_tool_failed"
        assert call.result == result

    def test_successful_mcp_call_has_no_error(self):
        result = {"content": ["OUTPUT"]}
        (call,) = _codex_output_segments([_item(type="mcpToolCall", status="completed", error=None, result=result)])
        assert isinstance(call, AgentToolCall)
        assert call.error is None
        assert call.result == result

    @pytest.mark.parametrize(
        ("fields", "marker"),
        [
            ({"type": "commandExecution", "status": "failed"}, "failed"),
            ({"type": "commandExecution", "status": "declined"}, "declined"),
            ({"type": "commandExecution", "status": "completed", "exit_code": 2}, "exit_code=2"),
            ({"type": "fileChange", "status": "failed"}, "failed"),
            ({"type": "fileChange", "status": "declined"}, "declined"),
            ({"type": "collabAgentToolCall", "status": "failed"}, "collab_agent_failed"),
            ({"type": "dynamicToolCall", "success": False}, "dynamic_tool_failed"),
            ({"type": "mcpToolCall", "status": "failed"}, "mcp_tool_failed"),
        ],
    )
    def test_every_codex_failure_marker_survives_the_row(self, fields, marker):
        (call,) = _codex_output_segments([_item(**fields)])
        assert isinstance(call, AgentToolCall)
        assert call.error == marker == call.to_record()["error"]
        assert marker in TOOL_ERROR_MARKERS or marker == "exit_code=2"

    def test_command_execution_becomes_shell_tool_call(self):
        item = _item(
            type="commandExecution",
            id="cmd_1",
            command="ls -la",
            cwd="/work",
            aggregated_output="total 0",
            exit_code=0,
            status=SimpleNamespace(value="completed"),
            duration_ms=12,
            source=SimpleNamespace(value="agent"),
        )
        (call,) = _codex_output_segments([item])
        assert isinstance(call, AgentToolCall)
        assert call.name == "shell"
        assert call.arguments == {"command": "ls -la", "cwd": "/work"}
        assert call.result == "total 0"
        assert call.error is None
        assert call.metadata["exit_code"] == 0

    def test_failed_command_records_error(self):
        item = _item(
            type="commandExecution",
            id="cmd_2",
            command="false",
            cwd="/work",
            aggregated_output="",
            exit_code=1,
            status=SimpleNamespace(value="failed"),
        )
        (call,) = _codex_output_segments([item])
        assert isinstance(call, AgentToolCall)
        assert call.error == "failed"

    def test_file_change_becomes_apply_patch_tool_call(self):
        item = _item(
            type="fileChange",
            id="fc_1",
            status=SimpleNamespace(value="completed"),
            # kind is a PatchChangeKind RootModel: .root.type carries the literal.
            changes=[SimpleNamespace(path="a.py", kind=SimpleNamespace(root=SimpleNamespace(type="add")), diff="+x")],
        )
        (call,) = _codex_output_segments([item])
        assert isinstance(call, AgentToolCall)
        assert call.name == "apply_patch"
        assert call.arguments == {"changes": [{"path": "a.py", "kind": "add"}]}
        assert call.result[0]["kind"] == "add"
        assert call.metadata["file_count"] == 1

    def test_declined_command_records_error(self):
        item = _item(
            type="commandExecution",
            id="cmd_3",
            command="rm -rf /",
            cwd="/work",
            aggregated_output="",
            exit_code=None,
            status=SimpleNamespace(value="declined"),
        )
        (call,) = _codex_output_segments([item])
        assert isinstance(call, AgentToolCall)
        assert call.error == "declined"

    def test_web_search_becomes_tool_call(self):
        item = _item(type="webSearch", id="ws_1", query="what is ssi", action=None)
        (call,) = _codex_output_segments([item])
        assert isinstance(call, AgentToolCall)
        assert call.name == "web_search"
        assert call.arguments == {"query": "what is ssi"}

    def test_reasoning_and_plan_become_thoughts_and_preserve_order(self):
        items = [
            _item(type="reasoning", id="r1", summary=["first I look"], content=[]),
            _item(
                type="commandExecution",
                id="c1",
                command="cat README",
                cwd="/w",
                aggregated_output="docs",
                exit_code=0,
                status=SimpleNamespace(value="completed"),
            ),
            _item(type="plan", id="p1", text="1. summarize"),
        ]
        segments = _codex_output_segments(items)
        assert [type(s).__name__ for s in segments] == ["AgentThought", "AgentToolCall", "AgentThought"]
        assert segments[0] == AgentThought(text="first I look", kind="reasoning")
        assert segments[2] == AgentThought(text="1. summarize", kind="plan")

    def test_empty_reasoning_is_dropped(self):
        assert _codex_output_segments([_item(type="reasoning", id="r", summary=[], content=[])]) == []

    def test_unknown_item_types_are_skipped(self):
        items = [
            _item(type="userMessage", id="u"),
            _item(type="agentMessage", id="a", text="the answer"),
            _item(type="contextCompaction", id="cc"),
        ]
        assert _codex_output_segments(items) == []


class TestCodexToolPlan:
    def test_omitted_keeps_defaults(self):
        plan = codex_tool_plan(None, has_mcp_servers=False)
        assert plan.config_overrides == ("tools.experimental_request_user_input.enabled=false",)
        assert plan.approval_mode == ApprovalMode.auto_review
        assert (
            plan.reported_tools
            == CODEX_BUILTIN_TOOLS
            == (
                "shell",
                "apply_patch",
                "web_search",
                "view_image",
                "list_agent_models",
                "tool_search",
            )
        )

    def test_empty_list(self):
        plan = codex_tool_plan((), has_mcp_servers=False)
        assert len(plan.config_overrides) == 7
        assert plan.approval_mode == ApprovalMode.deny_all
        assert plan.reported_tools == plan.unremovable == CODEX_UNREMOVABLE_BUILTIN_TOOLS

    def test_read_grep_gives_shell(self):
        plan = codex_tool_plan(("Read", "Grep"), has_mcp_servers=False)
        assert "features.shell_tool=false" not in plan.config_overrides
        assert plan.approval_mode == ApprovalMode.deny_all
        assert plan.reported_tools == ("shell", "apply_patch")

    def test_edit_keeps_auto_review(self):
        plan = codex_tool_plan(("Edit",), has_mcp_servers=False)
        assert "features.shell_tool=false" in plan.config_overrides
        assert plan.approval_mode == ApprovalMode.auto_review and not plan.unremovable

    def test_task_turns_on_sub_agents(self):
        plan = codex_tool_plan(("Task",), has_mcp_servers=False)
        assert "features.multi_agent=false" not in plan.config_overrides
        assert plan.reported_tools == ("apply_patch", "list_agent_models", "tool_search")

    @pytest.mark.parametrize("name", ["get_goal", "create_goal", "update_goal"])
    def test_goal_names_allow_goals(self, name):
        plan = codex_tool_plan((name,), has_mcp_servers=False)
        assert "features.goals=false" not in plan.config_overrides
        assert "features.multi_agent=false" in plan.config_overrides
        assert plan.reported_tools == ("apply_patch", "tool_search")
        assert plan.ignored == ()

    def test_task_and_goal_report_search_once(self):
        plan = codex_tool_plan(("Task", "get_goal"), has_mcp_servers=False)
        assert plan.reported_tools == ("apply_patch", "list_agent_models", "tool_search")
        assert plan.reported_tools.count("tool_search") == 1

    def test_list_agent_models_is_ignored(self):
        plan = codex_tool_plan(("list_agent_models",), has_mcp_servers=False)
        assert plan.ignored == ("list_agent_models",)
        assert "features.multi_agent=false" in plan.config_overrides
        assert plan.reported_tools == ("apply_patch",)

    def test_ignored_names(self, fake_codex, tmp_path, caplog):
        fake_codex.handle.events = [_completed()]
        runner = CodexRunner(
            cwd=tmp_path, allowed_builtin_tools=["ExitPlanMode", "request_user_input"], codex_factory=fake_codex.factory
        )
        _run_fake(runner)
        assert runner._run_metadata()["codex_ignored_builtin_tools"] == ["ExitPlanMode", "request_user_input"]
        assert "ExitPlanMode" in caplog.text and "request_user_input" in caplog.text

    def test_empty_list_with_mcp_server(self):
        plan = codex_tool_plan((), has_mcp_servers=True)
        assert plan.reported_tools == ("apply_patch", "tool_search", *CODEX_MCP_RESOURCE_TOOLS)
        assert plan.unremovable == ("apply_patch",)

    def test_run_uses_plan(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed()]
        _run_fake(CodexRunner(cwd=tmp_path, allowed_builtin_tools=[], codex_factory=fake_codex.factory))
        assert fake_codex.start_kwargs["approval_mode"] == ApprovalMode.deny_all
        assert fake_codex.thread.turn_kwargs["approval_mode"] == ApprovalMode.deny_all
        assert len(fake_codex.config.config_overrides) == 7
        assert not any(".required=" in override for override in fake_codex.config.config_overrides)

    def test_run_requires_scenario_mcp_server(self, fake_codex, tmp_path):
        fake_codex.handle.events = [_completed()]
        runner = CodexRunner(
            cwd=tmp_path,
            mcp_servers=[McpServerSpec(name="echo", command="python")],
            codex_factory=fake_codex.factory,
        )
        _run_fake(runner)
        assert "mcp_servers.echo.required=true" in fake_codex.config.config_overrides


class TestCodexEnv:
    def test_always_isolates_codex_home(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        _operator_home_with_auth(tmp_path, monkeypatch, with_auth=False)
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        runner = CodexRunner(cwd=cwd)
        env = runner._codex_env()
        isolated = cwd / ISOLATED_CODEX_HOME_DIRNAME
        assert env["CODEX_HOME"] == str(isolated)
        assert isolated.is_dir()
        # The isolated home does not contain the operator's global config.
        assert not (isolated / "config.toml").exists()

    def test_codex_login_auth_seeded_without_env_auth(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        _operator_home_with_auth(tmp_path, monkeypatch, with_auth=True)
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        runner = CodexRunner(cwd=cwd)
        env = runner._codex_env()
        seeded = cwd / ISOLATED_CODEX_HOME_DIRNAME / "auth.json"
        # auth.json is copied in (codex login preserved) but config.toml is not.
        assert seeded.read_text() == '{"tokens": "operator"}'
        assert not (cwd / ISOLATED_CODEX_HOME_DIRNAME / "config.toml").exists()
        assert "OPENAI_BASE_URL" not in env

    def test_env_api_key_does_not_seed_auth_json(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        _operator_home_with_auth(tmp_path, monkeypatch, with_auth=True)
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        runner = CodexRunner(cwd=cwd)
        env = runner._codex_env()
        # With env auth we rely on OPENAI_API_KEY, not the operator's auth.json.
        assert not (cwd / ISOLATED_CODEX_HOME_DIRNAME / "auth.json").exists()
        assert env["CODEX_HOME"] == str(cwd / ISOLATED_CODEX_HOME_DIRNAME)

    def test_gateway_sets_base_url_token_and_isolates(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        _operator_home_with_auth(tmp_path, monkeypatch, with_auth=True)
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        runner = CodexRunner(
            cwd=cwd,
            gateway_base_url="https://gw.example.com/v1",
            gateway_token="bearer-xyz",
        )
        env = runner._codex_env()
        assert env["OPENAI_BASE_URL"] == "https://gw.example.com/v1"
        assert env["OPENAI_API_KEY"] == "bearer-xyz"
        assert env["CODEX_HOME"] == str(cwd / ISOLATED_CODEX_HOME_DIRNAME)
        # Gateway token is env auth -> no auth.json seeding.
        assert not (cwd / ISOLATED_CODEX_HOME_DIRNAME / "auth.json").exists()

    def test_missing_operator_auth_is_tolerated(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        _operator_home_with_auth(tmp_path, monkeypatch, with_auth=False)
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        runner = CodexRunner(cwd=cwd)
        env = runner._codex_env()
        # No env auth and no operator auth.json: still isolates, nothing seeded.
        assert env["CODEX_HOME"] == str(cwd / ISOLATED_CODEX_HOME_DIRNAME)
        assert not (cwd / ISOLATED_CODEX_HOME_DIRNAME / "auth.json").exists()
