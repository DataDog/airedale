# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Offline checks against the bundled Claude CLI."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from airedale.harness.claude import ClaudeRunner
from airedale.types import ModelSpec

_MANAGED_DIRS = (
    Path("/etc/claude-code"),
    Path("/Library/Application Support/ClaudeCode"),
    Path("C:/Program Files/ClaudeCode"),
)
pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the tool command uses a POSIX shell"),
    pytest.mark.skipif(
        any(
            (directory / name).exists()
            for directory in _MANAGED_DIRS
            for name in ("managed-settings.json", "managed-settings.d")
        ),
        reason="Claude Code managed settings can override the fake endpoint",
    ),
]


def _tool_results(request):
    return [
        block
        for message in request.get("messages", [])
        for block in (message.get("content") if isinstance(message.get("content"), list) else [])
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]


@pytest.fixture
def fake_messages():
    class Handler(BaseHTTPRequestHandler):
        requests = []

        def log_message(self, format, *args):
            pass

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if path == "/v1/messages/count_tokens":
                data = b'{"input_tokens":10}'
                content_type = "application/json"
            elif path == "/v1/messages":
                self.requests.append(request)
                use_tool = any(tool.get("name") == "Bash" for tool in request.get("tools", [])) and not _tool_results(
                    request
                )
                block = (
                    {"type": "tool_use", "id": "tool_1", "name": "Bash", "input": {}}
                    if use_tool
                    else {"type": "text", "text": ""}
                )
                delta = (
                    {"type": "input_json_delta", "partial_json": json.dumps({"command": "env | cut -d= -f1"})}
                    if use_tool
                    else {"type": "text_delta", "text": "done"}
                )
                events = [
                    {
                        "type": "message_start",
                        "message": {
                            "id": "msg_1",
                            "type": "message",
                            "role": "assistant",
                            "model": request["model"],
                            "content": [],
                            "stop_reason": None,
                            "stop_sequence": None,
                            "usage": {"input_tokens": 10, "output_tokens": 1},
                        },
                    },
                    {"type": "content_block_start", "index": 0, "content_block": block},
                    {"type": "content_block_delta", "index": 0, "delta": delta},
                    {"type": "content_block_stop", "index": 0},
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": "tool_use" if use_tool else "end_turn", "stop_sequence": None},
                        "usage": {"output_tokens": 2},
                    },
                    {"type": "message_stop"},
                ]
                data = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
                content_type = "text/event-stream"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Handler, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_bash_environment_reaches_fake_endpoint(tmp_path, monkeypatch, fake_messages):
    handler, url = fake_messages
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    runner = ClaudeRunner(cwd=tmp_path, gateway_base_url=url, gateway_api_key="fake", allowed_builtin_tools=["Bash"])

    async def run():
        return await asyncio.wait_for(
            runner.run(
                model=ModelSpec.parse("anthropic/claude-sonnet-4-6"),
                system_prompt="Answer briefly.",
                user_prompt="Hello.",
                prompt_version="v",
                harness="h",
            ),
            timeout=120,
        )

    asyncio.run(run())
    results = [block for request in handler.requests for block in _tool_results(request)]
    assert len(handler.requests) >= 2
    assert any("PATH" in json.dumps(block.get("content")) for block in results)
