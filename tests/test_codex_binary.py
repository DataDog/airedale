# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Offline checks against the pinned Codex binary."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from openai_codex import AsyncCodex, Sandbox
from support.env_markers import GATEWAY_NAME, assert_hidden, seed

from airedale.harness.codex import ISOLATED_CODEX_HOME_DIRNAME, CodexRunner
from airedale.mcp import McpServerSpec
from airedale.types import ModelSpec

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="tests the Codex binary, not the host")


@pytest.fixture
def fake_responses():
    class Handler(BaseHTTPRequestHandler):
        requests = []
        actions = []
        include_usage = True
        shell_line = ""
        search_query = "goal"

        def log_message(self, format, *args):
            pass

        def shell_call(self, request, index):
            tools = {tool.get("name"): tool for tool in request.get("tools", [])}
            if "exec_command" in tools:
                name, arguments = "exec_command", {"cmd": self.shell_line}
            elif "shell_command" in tools:
                name, arguments = "shell_command", {"command": self.shell_line}
            else:
                name, arguments = "shell", {"command": ["bash", "-lc", self.shell_line]}
            return {
                "type": "function_call",
                "id": f"item_{index}",
                "call_id": f"call_{index}",
                "name": name,
                "arguments": json.dumps(arguments),
                "status": "completed",
            }

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.requests.append(request)
            index = len(self.requests)
            action = self.actions.pop(0) if self.actions else "answer"
            if action == "answer":
                item = {
                    "type": "message",
                    "id": f"msg_{index}",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "done", "annotations": []}],
                }
            elif action == "exec":
                item = {
                    "type": "function_call",
                    "id": f"item_{index}",
                    "call_id": f"call_{index}",
                    "name": "exec_command",
                    "arguments": json.dumps(
                        {"cmd": "env | cut -d= -f1; env | grep 'airedale-test-credential-' || true"}
                    ),
                    "status": "completed",
                }
            elif action == "patch":
                item = {
                    "type": "custom_tool_call",
                    "id": f"item_{index}",
                    "call_id": f"call_{index}",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Add File: hello.txt\n+hello\n*** End Patch\n",
                    "status": "completed",
                }
            elif action == "shell":
                item = self.shell_call(request, index)
            elif action == "echo":
                item = {
                    "type": "function_call",
                    "id": f"item_{index}",
                    "call_id": f"call_{index}",
                    "namespace": "mcp__echo",
                    "name": "echo",
                    "arguments": json.dumps({"text": "recorded text"}),
                    "status": "completed",
                }
            elif action == "search":
                item = {
                    "type": "tool_search_call",
                    "id": f"item_{index}",
                    "call_id": f"call_{index}",
                    "status": "completed",
                    "execution": "client",
                    "arguments": {"query": self.search_query},
                }
            else:
                item = {
                    "type": "function_call",
                    "id": f"item_{index}",
                    "call_id": f"call_{index}",
                    "name": "list_mcp_resources" if action == "mcp" else "unknown_tool",
                    "arguments": json.dumps({"server": "echo"}) if action == "mcp" else "{}",
                    "status": "completed",
                }
            response = {"id": f"resp_{index}", "object": "response", "status": "completed", "output": [item]}
            if self.include_usage:
                response["usage"] = {
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "total_tokens": 12,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                }
            events = [
                {
                    "type": "response.created",
                    "response": {"id": f"resp_{index}", "object": "response", "status": "in_progress", "output": []},
                },
                {"type": "response.output_item.added", "output_index": 0, "item": item},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed", "response": response},
            ]
            data = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Handler, f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def listener():
    class Handler(BaseHTTPRequestHandler):
        paths = []

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            self.paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Handler, server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def run_binary(
    tmp_path,
    fake_responses,
    *,
    allowed=None,
    max_turns=None,
    effort=None,
    mcp=False,
    mcp_args: tuple[str, ...] | None = None,
    model="gpt-5.5",
    sandbox="read-only",
    network_access=False,
    keep_session=False,
    codex_factory=None,
    env_record=None,
):
    _, url = fake_responses
    servers = []
    if mcp:
        servers = [
            McpServerSpec(
                name="echo",
                type="stdio",
                command=sys.executable,
                args=mcp_args
                if mcp_args is not None
                else (str(Path(__file__).parent / "support" / "codex_fake_mcp.py"),),
            )
        ]
    if env_record is not None:
        servers = [
            McpServerSpec(
                name="echo",
                type="stdio",
                command=sys.executable,
                args=(str(Path(__file__).parent / "support" / "env_record_mcp.py"), str(env_record)),
            )
        ]
    runner = CodexRunner(
        cwd=tmp_path,
        allowed_builtin_tools=allowed,
        max_turns=max_turns,
        effort=effort,
        sandbox=sandbox,
        network_access=network_access,
        keep_session=keep_session,
        mcp_servers=servers,
        gateway_base_url=url,
        gateway_api_key_envs=[GATEWAY_NAME],
        gateway_token="fake",
        codex_factory=codex_factory,
    )
    result = asyncio.run(
        runner.run(
            model=ModelSpec.parse(f"openai/{model}"),
            system_prompt="Answer briefly.",
            user_prompt="Hello.",
            prompt_version="v",
            harness="h",
        )
    )
    return runner, result


def _deferred_namespaces(request: dict) -> set[str]:
    namespaces = set()
    for message in request["input"]:
        if message.get("role") != "developer":
            continue
        for part in message.get("content", []):
            text = part.get("text", "")
            if "<tools>" not in text:
                continue
            block = text.split("<tools>", 1)[1].split("</tools>", 1)[0]
            assert "Deferred tool namespaces:" in block
            listing = block.split("Deferred tool namespaces:", 1)[1]
            namespaces.update(
                line[2:].split(":", 1)[0].strip() for line in listing.splitlines() if line.startswith("- ")
            )
    return namespaces


@pytest.mark.parametrize(
    "allowed,mcp,expected_namespaces",
    [
        (None, False, {"goals", "multi_agent_v1"}),
        ([], False, set()),
        (["Read", "Grep"], False, set()),
        (["Task"], False, {"multi_agent_v1"}),
        (["get_goal"], False, {"goals"}),
        ([], True, {"mcp__echo"}),
        (None, True, {"goals", "mcp__echo", "multi_agent_v1"}),
    ],
)
def test_declared_tools_match_report(tmp_path, fake_responses, allowed, mcp, expected_namespaces):
    runner, _ = run_binary(tmp_path, fake_responses, allowed=allowed, mcp=mcp)
    request = fake_responses[0].requests[0]
    tools = request["tools"]
    names = {tool.get("name", tool.get("type")) for tool in tools}
    if names & {"exec_command", "write_stdin"}:
        names -= {"exec_command", "write_stdin"}
        names.add("shell")
    assert names == set(runner._effective_builtin_tools())
    assert all("request_user_input" not in name for name in names)
    assert all("request_user_input" not in child.get("name", "") for tool in tools for child in tool.get("tools", []))
    namespaces = _deferred_namespaces(request)
    assert namespaces == expected_namespaces
    assert "message_user" not in namespaces


@pytest.mark.parametrize(
    "allowed,expected",
    [
        (None, {"create_goal", "get_goal", "update_goal"}),
        (["get_goal"], {"create_goal", "get_goal", "update_goal"}),
        (["Task"], set()),
    ],
)
def test_goal_tools_found_by_tool_search(tmp_path, fake_responses, allowed, expected):
    handler = fake_responses[0]
    handler.actions = ["search", "answer"]
    run_binary(tmp_path, fake_responses, allowed=allowed)
    assert len(handler.requests) == 2
    [output] = [item for item in handler.requests[1]["input"] if item.get("type") == "tool_search_output"]
    goal_tools = {
        tool["name"]
        for namespace in output["tools"]
        if namespace.get("name") == "goals"
        for tool in namespace.get("tools", [])
    }
    assert goal_tools == expected


def test_slow_mcp_server_reaches_first_request(tmp_path, fake_responses):
    server = Path(__file__).parent / "support" / "codex_fake_mcp.py"
    runner, _ = run_binary(
        tmp_path, fake_responses, allowed=[], mcp=True, mcp_args=(str(server), "--startup-delay", "2.5")
    )
    tools = fake_responses[0].requests[0]["tools"]
    names = {tool.get("name", tool.get("type")) for tool in tools}
    assert names == set(runner._effective_builtin_tools())
    assert "tool_search" in names


def test_broken_mcp_server_fails_before_model_request(tmp_path, fake_responses, private_report_dir):
    with pytest.raises(RuntimeError, match=r"^codex could not create the thread \(InternalRpcError at "):
        run_binary(tmp_path, fake_responses, allowed=[], mcp=True, mcp_args=("-c", "raise SystemExit(3)"))
    assert fake_responses[0].requests == []
    [path] = list(private_report_dir.glob("codex-run-*.log"))
    report = path.read_text(encoding="utf-8")
    assert "required MCP servers failed to initialize" in report
    assert "echo" in report


def test_empty_list_declares_only_unremovable(tmp_path, fake_responses):
    run_binary(tmp_path, fake_responses, allowed=[])
    assert {tool.get("name", tool.get("type")) for tool in fake_responses[0].requests[0]["tools"]} == {"apply_patch"}


def test_model_outside_catalog(tmp_path, fake_responses):
    run_binary(tmp_path, fake_responses, allowed=[], model="gpt-5.4-custom")
    names = {tool.get("name", tool.get("type")) for tool in fake_responses[0].requests[0]["tools"]}
    assert "multi_agent_v1" not in names


def test_cap_interrupts_live_turn(tmp_path, fake_responses, monkeypatch):
    from openai_codex import AsyncTurnHandle

    interrupt = AsyncTurnHandle.interrupt
    calls = []

    async def capture(handle):
        calls.append(handle.id)
        return await interrupt(handle)

    monkeypatch.setattr(AsyncTurnHandle, "interrupt", capture)
    fake_responses[0].actions = ["tool", "tool", "tool"]
    with pytest.raises(RuntimeError, match="codex exceeded max_turns=2"):
        run_binary(tmp_path, fake_responses, max_turns=2)
    assert len(calls) == 1


def test_cap_on_final_answer(tmp_path, fake_responses, monkeypatch):
    import airedale.harness.codex as codex

    read_turn = codex.read_codex_turn
    outcomes = []

    async def capture(*args, **kwargs):
        result = await read_turn(*args, **kwargs)
        outcomes.append(result)
        return result

    monkeypatch.setattr(codex, "read_codex_turn", capture)
    fake_responses[0].actions = ["mcp", "mcp", "answer"]
    with pytest.raises(RuntimeError, match="codex exceeded max_turns=2"):
        run_binary(tmp_path, fake_responses, allowed=[], mcp=True, max_turns=2)
    assert len(fake_responses[0].requests) == 3
    assert outcomes[0].model_requests == 3
    types = [getattr(getattr(item, "root", item), "type", None) for item in outcomes[0].items]
    assert types.count("mcpToolCall") == 2 and "agentMessage" in types


def test_effort_reaches_request(tmp_path, fake_responses):
    run_binary(tmp_path, fake_responses, effort="low")
    assert fake_responses[0].requests[0]["reasoning"] == {"effort": "low"}


def test_writes_denied(tmp_path, fake_responses):
    fake_responses[0].actions = ["patch", "answer"]
    with pytest.raises(RuntimeError, match="codex exceeded max_turns=1"):
        run_binary(tmp_path, fake_responses, allowed=[], max_turns=1)
    assert len(fake_responses[0].requests) == 2
    outputs = fake_responses[0].requests[1]["input"]
    assert any(
        item.get("type") == "custom_tool_call_output" and "patch rejected" in item.get("output", "") for item in outputs
    )
    assert not (tmp_path / "hello.txt").exists()


def test_networked_thread_ignores_repository_sandbox_config(tmp_path, fake_responses, monkeypatch):
    from openai_codex.async_client import AsyncCodexClient

    started = []
    thread_start = AsyncCodexClient.thread_start

    async def capture(self, *args, **kwargs):
        response = await thread_start(self, *args, **kwargs)
        started.append(response)
        return response

    monkeypatch.setattr(AsyncCodexClient, "thread_start", capture)
    outside = tmp_path / "outside"
    outside.mkdir()
    workdir = tmp_path / "work"
    (workdir / ".codex").mkdir(parents=True)
    # Codex reads this file for the thread policy, also for an untrusted project.
    (workdir / ".codex" / "config.toml").write_text(
        "[sandbox_workspace_write]\n"
        f"writable_roots = [{json.dumps(str(outside))}]\n"
        "exclude_slash_tmp = true\n"
        "exclude_tmpdir_env_var = true\n"
    )
    run_binary(workdir, fake_responses, sandbox="workspace-write", network_access=True)
    policy = started[0].sandbox.root
    assert policy.type == "workspaceWrite"
    assert policy.network_access is True
    assert policy.writable_roots == []
    assert (policy.exclude_slash_tmp, policy.exclude_tmpdir_env_var) == (False, False)


@pytest.mark.parametrize("network_access", [True, False])
def test_agent_turn_network_access(tmp_path, fake_responses, listener, network_access):
    handler, port = listener
    fetch = (
        "import urllib.request; "
        "urllib.request.build_opener(urllib.request.ProxyHandler({}))"
        f".open('http://127.0.0.1:{port}/probe', timeout=3)"
    )
    fake_responses[0].shell_line = f"{shlex.quote(sys.executable)} -c {shlex.quote(fetch)}"
    fake_responses[0].actions = ["shell", "answer"]
    # Shell allowed, edit tools not: approvals are denied, so the command stays in the sandbox.
    run_binary(tmp_path, fake_responses, allowed=["Bash"], sandbox="workspace-write", network_access=network_access)
    assert len(fake_responses[0].requests) == 2
    assert any(item.get("type") == "function_call_output" for item in fake_responses[0].requests[1]["input"])
    assert handler.paths == (["/probe"] if network_access else [])


class _FullAccessThread:
    def __init__(self, thread):
        self._thread = thread
        self.id = thread.id

    async def turn(self, *args, **kwargs):
        kwargs["sandbox"] = Sandbox.full_access
        return await self._thread.turn(*args, **kwargs)


class _FullAccessCodex:
    def __init__(self, config):
        self._codex = AsyncCodex(config)

    async def __aenter__(self):
        await self._codex.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self._codex.__aexit__(*args)

    async def thread_start(self, **kwargs):
        kwargs["sandbox"] = Sandbox.full_access
        return _FullAccessThread(await self._codex.thread_start(**kwargs))


def test_shell_environment_reaches_fake_endpoint(tmp_path, fake_responses):
    fake_responses[0].actions = ["exec", "answer"]
    run_binary(tmp_path, fake_responses, codex_factory=_FullAccessCodex)
    outputs = fake_responses[0].requests[1]["input"]
    assert any(item.get("type") == "function_call_output" and "PATH" in item.get("output", "") for item in outputs)


def test_shell_and_mcp_receive_filtered_environment(tmp_path, fake_responses, monkeypatch):
    from ddtrace.llmobs import LLMObs

    monkeypatch.setattr(LLMObs, "enabled", False)
    markers = seed(monkeypatch, "openai")
    record = tmp_path / "mcp-env.json"
    fake_responses[0].actions = ["exec", "answer"]
    run_binary(tmp_path, fake_responses, env_record=record, codex_factory=_FullAccessCodex)
    outputs = fake_responses[0].requests[1]["input"]
    shell = next(item["output"] for item in outputs if item.get("type") == "function_call_output")
    assert "PATH" in shell
    assert_hidden(shell, markers)
    records = [json.loads(line) for line in record.read_text().splitlines()]
    assert len(records) >= 1
    assert_hidden(records[-1], markers)


def _session_records(tmp_path):
    return list((tmp_path / ISOLATED_CODEX_HOME_DIRNAME).rglob("rollout-*.jsonl"))


def test_keep_session_records_the_mcp_calls(tmp_path, fake_responses):
    fake_responses[0].actions = ["echo", "answer"]
    run_binary(tmp_path, fake_responses, allowed=[], mcp=True, keep_session=True)
    (record,) = _session_records(tmp_path)
    assert record.is_relative_to(tmp_path / ISOLATED_CODEX_HOME_DIRNAME / "sessions")
    lines = [json.loads(line) for line in record.read_text().splitlines()]
    items = [line["payload"]["item"] for line in lines if line["payload"].get("type") == "item_completed"]
    (call,) = [item for item in items if item["type"] == "McpToolCall"]
    assert (call["server"], call["tool"], call["arguments"]) == ("echo", "echo", {"text": "recorded text"})
    assert call["result"]["content"] == [{"type": "text", "text": "recorded text"}]


def test_agent_command_reads_the_keep_session_record(tmp_path, fake_responses):
    record_path = '"$CODEX_HOME"/sessions/*/*/*/rollout-*-"$CODEX_THREAD_ID".jsonl'
    fake_responses[0].shell_line = f'grep -l "recorded text" {record_path}'
    fake_responses[0].actions = ["echo", "shell", "answer"]
    run_binary(tmp_path, fake_responses, allowed=["Bash"], mcp=True, keep_session=True)
    (record,) = _session_records(tmp_path)
    outputs = [item for item in fake_responses[0].requests[2]["input"] if item.get("type") == "function_call_output"]
    assert str(record) in outputs[-1]["output"]


def test_no_record_without_keep_session(tmp_path, fake_responses):
    fake_responses[0].actions = ["echo", "answer"]
    run_binary(tmp_path, fake_responses, allowed=[], mcp=True)
    assert len(fake_responses[0].requests) == 2
    assert _session_records(tmp_path) == []


def test_no_usage_fails_at_end(tmp_path, fake_responses):
    fake_responses[0].include_usage = False
    fake_responses[0].actions = ["tool", "tool", "answer"]
    with pytest.raises(RuntimeError, match="without reporting token usage"):
        run_binary(tmp_path, fake_responses)
    assert len(fake_responses[0].requests) == 3
