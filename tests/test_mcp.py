# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for airedale.mcp — McpServerSpec and rendering helpers."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys

import pytest

from airedale import mcp as mcp_module
from airedale.config.experiment import McpServerConfig
from airedale.mcp import (
    ManagedMcpServer,
    McpServerSpec,
    _BoundedByteBuffer,
    _toml_key,
    _toml_key_path,
    _toml_string,
    _toml_value,
    discover_claude_project_mcp_servers,
    provider_mcp_tool_name,
)

# ---------------------------------------------------------------------------
# McpServerSpec.from_config
# ---------------------------------------------------------------------------


class TestFromConfig:
    def test_http_server(self):
        cfg = McpServerConfig(
            name="apm",
            url="http://localhost:8000/mcp",
            headers={"source": "evals"},
            tool_names=("search_apm",),
        )
        spec = McpServerSpec.from_config(cfg)
        assert spec.name == "apm"
        assert spec.type == "http"
        assert spec.url == "http://localhost:8000/mcp"
        assert spec.command is None
        assert dict(spec.headers) == {"source": "evals"}
        assert spec.tool_names == ("search_apm",)
        assert not spec.is_managed

    def test_managed_http_server(self):
        cfg = McpServerConfig(
            name="apm",
            url="http://localhost:8000/mcp",
            command="my-server",
            args=("--port", "8000"),
            env={"MODE": "both"},
        )
        spec = McpServerSpec.from_config(cfg)
        assert spec.type == "http"
        assert spec.is_managed
        assert spec.command == "my-server"
        assert spec.args == ("--port", "8000")
        assert dict(spec.env) == {"MODE": "both"}

    def test_stdio_server(self):
        cfg = McpServerConfig(
            name="tools",
            command="python",
            args=("-m", "my_server"),
            env={"FOO": "bar"},
        )
        spec = McpServerSpec.from_config(cfg)
        assert spec.name == "tools"
        assert spec.type == "stdio"
        assert spec.url is None
        assert spec.command == "python"
        assert spec.args == ("-m", "my_server")
        assert dict(spec.env) == {"FOO": "bar"}
        assert not spec.is_managed


# ---------------------------------------------------------------------------
# merged_headers
# ---------------------------------------------------------------------------


class TestMergedHeaders:
    def test_static_headers_only(self):
        spec = McpServerSpec(name="s", url="http://localhost/mcp", headers={"source": "evals"})
        result = spec.merged_headers({})
        assert result == {"source": "evals"}

    def test_trace_headers_override_static(self):
        spec = McpServerSpec(name="s", url="http://localhost/mcp", headers={"x-foo": "static"})
        result = spec.merged_headers({"x-foo": "from-trace", "x-dd-trace-id": "123"})
        assert result["x-foo"] == "from-trace"
        assert result["x-dd-trace-id"] == "123"


# ---------------------------------------------------------------------------
# to_claude_config — HTTP and stdio
# ---------------------------------------------------------------------------


class TestToClaudeConfig:
    def test_http_config_type_and_fields(self):
        spec = McpServerSpec(
            name="apm",
            url="http://localhost:8000/mcp",
            headers={"source": "evals"},
        )
        result = spec.to_claude_config({})
        # McpHttpServerConfig returns a dict
        assert result == {"type": "http", "url": "http://localhost:8000/mcp", "headers": {"source": "evals"}}

    def test_managed_http_renders_as_http(self):
        spec = McpServerSpec(name="apm", url="http://localhost:8000/mcp", command="my-server", args=("--port", "8000"))
        result = spec.to_claude_config({})
        # The launch command is internal; Claude only sees the http transport.
        assert result == {"type": "http", "url": "http://localhost:8000/mcp", "headers": {}}

    def test_stdio_config_type_and_fields(self):
        spec = McpServerSpec(
            name="tools",
            command="python",
            args=("-m", "my_server"),
            env={"FOO": "bar"},
        )
        result = spec.to_claude_config({})
        assert result == {"type": "stdio", "command": "python", "args": ["-m", "my_server"], "env": {"FOO": "bar"}}

    def test_http_without_url_rejected(self):
        spec = McpServerSpec(name="apm", type="http")
        with pytest.raises(ValueError, match="MCP server 'apm' of type 'http' has no 'url'"):
            spec.to_claude_config({})

    def test_stdio_without_command_rejected(self):
        spec = McpServerSpec(name="tools", type="stdio")
        with pytest.raises(ValueError, match="MCP server 'tools' of type 'stdio' has no 'command'"):
            spec.to_claude_config({})

    def test_unsupported_type_raises(self):
        # Force an unsupported transport type to exercise the guard.
        spec = McpServerSpec(name="bad", url="http://localhost/mcp")
        object.__setattr__(spec, "type", "sse")
        with pytest.raises(ValueError, match="unsupported type"):
            spec.to_claude_config({})

    @pytest.mark.parametrize("method", ["to_claude_config", "to_codex_config_overrides", "to_pi_config"])
    def test_unsupported_type_error_does_not_quote_the_type(self, method):
        # The value is not echoed: it can be anything the user wrote (a pasted token, a URL with a key).
        marker = "SECRET-TYPE-MARKER-0123"
        spec = McpServerSpec(name="bad", url="http://localhost/mcp")
        object.__setattr__(spec, "type", marker)
        with pytest.raises(ValueError, match="unsupported type") as error:
            getattr(spec, method)({})
        assert marker not in str(error.value)
        assert "'bad'" in str(error.value)  # The server name stays.
        assert "'stdio' or 'http'" in str(error.value)  # And the expected types.

    def test_unsupported_type_error_of_the_tool_listing_does_not_quote_the_type(self):
        import asyncio

        from airedale.mcp import _list_mcp_tools

        marker = "SECRET-TYPE-MARKER-0123"
        spec = McpServerSpec(name="bad", url="http://localhost/mcp")
        object.__setattr__(spec, "type", marker)
        with pytest.raises(ValueError, match="unsupported type") as error:
            asyncio.run(_list_mcp_tools(spec, {}))
        assert marker not in str(error.value)


# ---------------------------------------------------------------------------
# to_codex_config_overrides
# ---------------------------------------------------------------------------


class TestToCodexConfigOverrides:
    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            (McpServerSpec(name="tools", command="python"), "mcp_servers.tools.required=true"),
            (McpServerSpec(name="apm", url="http://localhost/mcp"), "mcp_servers.apm.required=true"),
            (McpServerSpec(name="my server", url="http://localhost/mcp"), 'mcp_servers."my server".required=true'),
        ],
    )
    def test_server_is_required(self, spec, expected):
        assert expected in spec.to_codex_config_overrides({})

    def test_http_basic_overrides(self):
        spec = McpServerSpec(name="apm", url="http://localhost:8000/mcp")
        overrides = spec.to_codex_config_overrides({})
        url_override = next(o for o in overrides if ".url=" in o)
        assert '"http://localhost:8000/mcp"' in url_override

    def test_http_headers_in_overrides(self):
        spec = McpServerSpec(name="apm", url="http://localhost/mcp", headers={"source": "evals"})
        overrides = spec.to_codex_config_overrides({"x-dd-trace-id": "123"})
        headers_override = next(o for o in overrides if "http_headers" in o)
        assert "source" in headers_override
        assert "x-dd-trace-id" in headers_override

    def test_stdio_command_override(self):
        spec = McpServerSpec(name="tools", command="python", args=("-m", "server"), env={"FOO": "bar"})
        overrides = spec.to_codex_config_overrides({})
        cmd_override = next(o for o in overrides if ".command=" in o)
        assert '"python"' in cmd_override
        args_override = next(o for o in overrides if ".args=" in o)
        assert '"-m"' in args_override
        env_override = next(o for o in overrides if ".env=" in o)
        assert "FOO" in env_override

    def test_key_prefix_uses_server_name(self):
        spec = McpServerSpec(name="my-server", url="http://localhost/mcp")
        overrides = spec.to_codex_config_overrides({})
        assert all(o.startswith("mcp_servers.my-server.") for o in overrides)


# ---------------------------------------------------------------------------
# to_safe_dict
# ---------------------------------------------------------------------------


class TestToSafeDict:
    def test_header_values_redacted(self):
        spec = McpServerSpec(
            name="apm",
            url="http://localhost/mcp",
            headers={"Authorization": "Bearer secret", "source": "evals"},
        )
        safe = spec.to_safe_dict()
        assert safe["headers"]["Authorization"] == "<redacted>"
        assert safe["headers"]["source"] == "<redacted>"
        # Keys are still present, just values replaced
        assert set(safe["headers"].keys()) == {"Authorization", "source"}

    def test_env_values_are_not_reported_only_the_names(self):
        spec = McpServerSpec(name="srv", command="uvx", env={"API_TOKEN": "SECRET-ENV-VALUE", "EMPTY": ""})
        safe = spec.to_safe_dict()
        assert safe["env"] == {"API_TOKEN": "<set>", "EMPTY": "<set>"}
        assert "SECRET-ENV-VALUE" not in json.dumps(safe)
        assert spec.to_dict()["env"]["API_TOKEN"] == "SECRET-ENV-VALUE"  # The runtime config keeps the values.

    def test_url_name_and_type_preserved(self):
        spec = McpServerSpec(name="apm", url="http://localhost/mcp")
        safe = spec.to_safe_dict()
        assert safe["name"] == "apm"
        assert safe["url"] == "http://localhost/mcp"
        assert safe["type"] == "http"


# ---------------------------------------------------------------------------
# discover_claude_project_mcp_servers
# ---------------------------------------------------------------------------


class TestDiscoverClaudeProjectMcpServers:
    def test_missing_file_returns_empty(self, tmp_path):
        assert discover_claude_project_mcp_servers(tmp_path) == []

    def test_empty_file_returns_empty(self, tmp_path):
        (tmp_path / ".mcp.json").write_text("")
        assert discover_claude_project_mcp_servers(tmp_path) == []

    def test_malformed_json_returns_empty(self, tmp_path):
        (tmp_path / ".mcp.json").write_text("{not json")
        assert discover_claude_project_mcp_servers(tmp_path) == []

    def test_parses_http_and_stdio(self, tmp_path):
        (tmp_path / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "repo-http": {"url": "http://localhost:9000/mcp", "headers": {"x-repo": "1"}},
                        "repo-stdio": {"command": "python", "args": ["-m", "srv"], "env": {"A": "b"}},
                    }
                }
            )
        )
        specs = {s.name: s for s in discover_claude_project_mcp_servers(tmp_path)}
        assert specs["repo-http"].type == "http"
        assert specs["repo-http"].url == "http://localhost:9000/mcp"
        assert dict(specs["repo-http"].headers) == {"x-repo": "1"}
        assert specs["repo-stdio"].type == "stdio"
        assert specs["repo-stdio"].command == "python"
        assert specs["repo-stdio"].args == ("-m", "srv")
        assert dict(specs["repo-stdio"].env) == {"A": "b"}


# ---------------------------------------------------------------------------
# provider_mcp_tool_name
# ---------------------------------------------------------------------------


class TestProviderMcpToolName:
    def test_claude_sdk_format(self):
        name = provider_mcp_tool_name("apm", "search_libraries", sdk_name="claude-agent-sdk")
        assert name == "mcp__apm__search_libraries"

    def test_codex_format(self):
        name = provider_mcp_tool_name("apm", "search_libraries", sdk_name="openai-codex")
        assert name == "mcp.apm.search_libraries"

    def test_other_sdk_uses_dot_format(self):
        name = provider_mcp_tool_name("srv", "do_thing", sdk_name="other-sdk")
        assert name == "mcp.srv.do_thing"


# ---------------------------------------------------------------------------
# TOML helpers
# ---------------------------------------------------------------------------


class TestTomlValue:
    def test_string(self):
        assert _toml_value("hello") == '"hello"'

    def test_string_with_quotes(self):
        # json.dumps escapes internal quotes
        assert _toml_value('say "hi"') == '"say \\"hi\\""'

    def test_bool_true(self):
        assert _toml_value(True) == "true"

    def test_bool_false(self):
        assert _toml_value(False) == "false"

    def test_int(self):
        assert _toml_value(42) == "42"

    def test_dict(self):
        result = _toml_value({"key": "val"})
        assert result == '{key = "val"}'

    def test_list(self):
        result = _toml_value(["a", "b"])
        assert result == '["a", "b"]'

    def test_none(self):
        assert _toml_value(None) == '""'


class TestTomlKey:
    def test_simple_key_unquoted(self):
        assert _toml_key("simple") == "simple"
        assert _toml_key("my-key") == "my-key"
        assert _toml_key("my_key123") == "my_key123"

    def test_key_with_space_quoted(self):
        result = _toml_key("with space")
        assert result == '"with space"'

    def test_key_with_dot_quoted(self):
        # dot is NOT in `[A-Za-z0-9_-]` so it needs quoting
        result = _toml_key("my.key")
        assert result == '"my.key"'


class TestTomlKeyPath:
    def test_two_simple_parts(self):
        assert _toml_key_path("mcp_servers", "my-server") == "mcp_servers.my-server"

    def test_part_with_space_quoted(self):
        result = _toml_key_path("mcp_servers", "my server")
        assert result == 'mcp_servers."my server"'


class TestTomlString:
    def test_simple(self):
        assert _toml_string("hello") == '"hello"'

    def test_escapes_newline(self):
        assert "\\n" in _toml_string("line\nnewline")

    def test_escapes_backslash(self):
        assert "\\\\" in _toml_string("back\\slash")


class TestBoundedByteBuffer:
    def test_retains_only_tail_within_limit(self):
        buf = _BoundedByteBuffer(limit=4)
        buf.append(b"abcdef")
        assert buf.text() == "cdef"

    def test_accumulates_under_limit(self):
        buf = _BoundedByteBuffer(limit=10)
        buf.append(b"ab")
        buf.append(b"cd")
        assert buf.text() == "abcd"


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX process groups (os.setsid, killpg)")
class TestManagedMcpServerTermination:
    """Regression tests for the teardown deadlock.

    A managed server that floods its stdout pipe and ignores SIGTERM used to
    wedge teardown: the undrained pipe buffer filled, the child blocked on its
    next write, and ``process.wait()`` then deadlocked. Draining the pipes for
    the server's whole lifetime is what keeps teardown from hanging.
    """

    async def test_terminate_does_not_hang_on_flooding_child(self, monkeypatch):
        # Keep the SIGTERM grace period short so the test is fast.
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS", 0.3)

        # Child: ignore SIGTERM and flood stdout far beyond the OS pipe buffer.
        program = (
            "import signal, sys\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "chunk = b'x' * 4096\n"
            "while True:\n"
            "    sys.stdout.buffer.write(chunk)\n"
            "    sys.stdout.flush()\n"
        )
        srv = ManagedMcpServer(McpServerSpec(name="flooder", url="http://localhost:0/mcp"))
        srv.process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            program,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Isolate into its own process group, exactly as __aenter__ does, so
            # _signal_group's killpg targets only this child (never the runner).
            preexec_fn=os.setsid,
        )
        srv.owns_process = True
        srv._start_draining()
        # Let the child flood and the drain tasks empty the pipe for a moment.
        # Without draining the pipe buffer would fill, block the child, and wedge
        # teardown; here it proves the buffer keeps draining instead.
        await asyncio.sleep(0.2)

        # Without draining + a working SIGKILL fallback, this would hang forever.
        await asyncio.wait_for(srv._terminate(), timeout=10.0)

        assert srv.process.returncode is not None  # actually reaped
        assert srv._drain_tasks == []  # drain tasks cancelled and cleared
        # The drain captured (a bounded tail of) the flood for diagnostics.
        assert srv._output["stdout"].text() != ""


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX process groups")
class TestManagedMcpServerStartupCleanup:
    @staticmethod
    def server(program):
        return ManagedMcpServer(
            McpServerSpec(name="test", url="http://localhost:0/mcp", command=sys.executable, args=("-c", program))
        )

    async def test_health_timeout_stops_and_reaps_the_process(self, monkeypatch):
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_HEALTH_TIMEOUT_SECONDS", 0.3)
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_HEALTH_POLL_SECONDS", 0.05)
        server = self.server("import time; time.sleep(60)")

        async def unhealthy():
            return False

        monkeypatch.setattr(server, "_is_healthy", unhealthy)
        with pytest.raises(RuntimeError, match="failed to become reachable"):
            await server.__aenter__()
        assert server.process is not None and server.process.returncode is not None
        assert server._drain_tasks == []

    async def test_cancel_during_health_wait_stops_and_reaps_the_process(self, monkeypatch):
        server = self.server("import time; time.sleep(60)")
        waiting = asyncio.Event()

        async def unhealthy():
            if server.process is not None:
                waiting.set()
                await asyncio.Event().wait()
            return False

        monkeypatch.setattr(server, "_is_healthy", unhealthy)
        task = asyncio.create_task(server.__aenter__())
        await asyncio.wait_for(waiting.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert server.process is not None and server.process.returncode is not None
        assert server._drain_tasks == []

    async def test_cancellation_during_timeout_cleanup_waits_for_termination(self, monkeypatch, tmp_path):
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_HEALTH_TIMEOUT_SECONDS", 0.3)
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_HEALTH_POLL_SECONDS", 0.01)
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS", 0.2)
        ready = tmp_path / "ready"
        server = self.server(
            "import pathlib,signal,time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"pathlib.Path({str(ready)!r}).touch()\n"
            "time.sleep(60)\n"
        )
        stopping = asyncio.Event()
        original_terminate = server._terminate

        async def unhealthy():
            if server.process is not None:
                async with asyncio.timeout(5):
                    while not ready.exists():
                        await asyncio.sleep(0.01)
            return False

        async def terminate():
            stopping.set()
            await original_terminate()

        monkeypatch.setattr(server, "_is_healthy", unhealthy)
        monkeypatch.setattr(server, "_terminate", terminate)
        task = asyncio.create_task(server.__aenter__())
        try:
            await asyncio.wait_for(stopping.wait(), 5)
            task.cancel()
            await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
            assert server.process is not None and server.process.returncode is not None
            assert server._drain_tasks == []
        finally:
            if server.process is not None and server.process.returncode is None:
                os.killpg(server.process.pid, signal.SIGKILL)
                await server.process.wait()

    async def test_process_that_exits_during_startup_raises_as_before(self, monkeypatch):
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_HEALTH_POLL_SECONDS", 0.05)
        server = self.server("pass")

        async def unhealthy():
            return False

        monkeypatch.setattr(server, "_is_healthy", unhealthy)
        with pytest.raises(RuntimeError, match="process died"):
            await server.__aenter__()
        assert server.process is not None and server.process.returncode is not None
        assert server._drain_tasks == []

    async def test_child_of_an_exited_launcher_is_stopped(self, monkeypatch, tmp_path):
        await self.check_child(monkeypatch, tmp_path, ignore_term=False, launcher_exits=True)

    async def test_child_that_ignores_sigterm_is_killed(self, monkeypatch, tmp_path, caplog):
        await self.check_child(monkeypatch, tmp_path, ignore_term=True, launcher_exits=False)
        assert "forcing kill" in caplog.text

    async def check_child(self, monkeypatch, tmp_path, *, ignore_term, launcher_exits):
        import fcntl

        monkeypatch.setattr(mcp_module, "MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS", 0.3)
        monkeypatch.setattr(mcp_module, "MANAGED_MCP_HEALTH_POLL_SECONDS", 0.05)
        lock = tmp_path / "child.lock"
        ready = tmp_path / "ready"
        child = (
            "import fcntl,signal,time,pathlib\n"
            + ("signal.signal(signal.SIGTERM,signal.SIG_IGN)\n" if ignore_term else "")
            + f"f=open({str(lock)!r},'w'); fcntl.flock(f,fcntl.LOCK_EX); pathlib.Path({str(ready)!r}).touch()\n"
            + "time.sleep(60)\n"
        )
        launcher = (
            "import subprocess,sys,time,pathlib\n"
            + f"subprocess.Popen([sys.executable,'-c',{child!r}])\n"
            + f"p=pathlib.Path({str(ready)!r})\n"
            + "while not p.exists(): time.sleep(0.01)\n"
            + ("time.sleep(60)\n" if not launcher_exits else "")
        )
        server = self.server(launcher)
        calls = 0

        async def healthy():
            nonlocal calls
            calls += 1
            return not launcher_exits and calls > 1 and ready.exists()

        monkeypatch.setattr(server, "_is_healthy", healthy)
        if launcher_exits:
            with pytest.raises(RuntimeError, match="process died"):
                await asyncio.wait_for(server.__aenter__(), 10)
        else:
            async with server:
                pass
        with lock.open("r") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
