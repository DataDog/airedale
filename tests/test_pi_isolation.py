# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""The boundary of a pi run: the project configuration is part of the experiment, the user configuration is not.

The live tests start the installed ``pi`` in RPC mode (no model request, no network) with the command line and the
environment that the runner builds, in a fake home directory that has user-level extensions, skills, prompt
templates and an ``mcp.json`` server, and a project (``cwd``) that has its own. They observe extension commands, skill
and prompt template names, and extension and MCP marker files. They do not observe settings, themes, packages,
``auth.json`` or the content of context files: context files are checked only through the ``--no-context-files``
flag (``test_command_line_and_environment_cut_the_user_level``). They are skipped when ``pi`` or ``node`` is not
installed.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from support.env_markers import GATEWAY_NAME, assert_hidden, seed

from airedale.harness.pi import PiRunner, _make_private_agent_dir
from airedale.mcp import McpServerSpec
from airedale.skills import pi_skill_dirs
from airedale.types import ModelSpec

MODEL = ModelSpec.parse("openai/gpt-5.5")
WAIT_TIMEOUT = 30
EXIT_TIMEOUT = 30
STUB_TIMEOUT = 5

EXTENSION = """
import { writeFileSync } from "node:fs";
export default function (pi: any) {
  writeFileSync(%(marker)r, "loaded");
  pi.registerCommand(%(command)r, { description: %(command)r, handler: async () => {} });
}
"""


def _pi_or_none() -> str | None:
    return shutil.which("pi") if shutil.which("node") else None


def _pi() -> str:
    pi = _pi_or_none()
    assert pi is not None
    return pi


needs_pi = pytest.mark.skipif(_pi_or_none() is None, reason="needs node and a pi executable")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _last_record(path: Path):
    try:
        text = path.read_text(encoding="utf-8")
        if not text.endswith("\n"):
            return None
        return json.loads(text.splitlines()[-1])
    except (FileNotFoundError, IndexError, UnicodeDecodeError, json.JSONDecodeError):
        return None


class _StubControl:
    def __init__(self) -> None:
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.setblocking(False)
        self.token = secrets.token_hex(16)
        self.reply = secrets.token_hex(16)
        host, port = self.listener.getsockname()
        self.argument = f"{host}:{port}:{self.token}:{self.reply}"
        self.pending: dict[socket.socket, bytes] = {}
        self.connection: socket.socket | None = None

    def poll(self, *, reply: bool = True) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except BlockingIOError:
                break
            conn.setblocking(False)
            self.pending[conn] = b""
        for conn in list(self.pending):
            try:
                data = conn.recv(1024)
            except BlockingIOError:
                continue
            except OSError:
                data = b""
            value = self.pending[conn] + data
            if not data or len(value) > len(self.token) + 1:
                del self.pending[conn]
                conn.close()
            elif value.endswith(b"\n"):
                del self.pending[conn]
                if value == (self.token + "\n").encode() and self.connection is None:
                    self.connection = conn
                    if reply:
                        conn.sendall((self.reply + "\n").encode())
                else:
                    conn.close()
            else:
                self.pending[conn] = value

    def stop(self, timeout: float = 5) -> str:
        self.poll(reply=False)
        self.listener.close()
        for conn in self.pending:
            conn.close()
        self.pending.clear()
        conn = self.connection
        if conn is None:
            return "not connected"
        stage = "pre-shutdown select"
        try:
            ready, _, _ = select.select([conn], [], [], 0)
            stage = "pre-shutdown recv"
            if ready and not conn.recv(1024):
                return "exited with pi"
            stage = "shutdown"
            conn.shutdown(socket.SHUT_WR)
            stage = "final select"
            ready, _, _ = select.select([conn], [], [], timeout)
            stage = "final recv"
            if ready and not conn.recv(1024):
                return "stopped by the test"
            return "still running"
        except OSError as error:
            return (
                f"socket error during {stage}: {type(error).__name__}; "
                f"errno={error.errno}; winerror={getattr(error, 'winerror', None)}"
            )
        finally:
            conn.close()


def _wait_for_control(control: _StubControl, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while control.connection is None and time.monotonic() < deadline:
        control.poll()
        time.sleep(0.01)
    assert control.connection is not None


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, None),
        ("", None),
        ('{"a":1}', None),
        ("bad\n", None),
        ('{"a":1}\n', {"a": 1}),
        ('{"a":1}\n{"a":2}\n', {"a": 2}),
    ],
)
def test_record_reader_last_complete_line(tmp_path, content, expected):
    path = tmp_path / "record"
    if content is not None:
        path.write_text(content)
    assert _last_record(path) == expected


def _stub_process(record: Path, control: _StubControl, *args: str) -> subprocess.Popen:
    stub = Path(__file__).parent / "support" / "env_record_mcp.py"
    return subprocess.Popen([sys.executable, str(stub), str(record), "--control", control.argument, *args])


def test_stub_control_stops_a_slow_start(tmp_path):
    control = _StubControl()
    record = tmp_path / "record"
    process = _stub_process(record, control, "--sleep-before-record", "30")
    try:
        _wait_for_control(control)
        before_stop = process.poll()
        state = control.stop()
        after_stop = process.poll()
        assert state == "stopped by the test", f"{state}; process before stop={before_stop}, after stop={after_stop}"
        assert process.wait(timeout=5) == 0
        assert not record.exists()
    finally:
        if control.listener.fileno() != -1:
            control.stop()
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize(
    "stage", ["pre-shutdown select", "pre-shutdown recv", "shutdown", "final select", "final recv"]
)
def test_stub_control_reports_socket_errors(monkeypatch, stage):
    class ProbeResetError(ConnectionResetError):
        winerror = 10054

    control = _StubControl()
    conn = Mock(spec=socket.socket)
    control.connection = conn
    error = ProbeResetError(54, "injected")
    pre = ([conn], [], []) if stage == "pre-shutdown recv" else ([], [], [])
    post = ([conn], [], [])
    select_results = [pre, post]
    if stage == "pre-shutdown select":
        select_results[0] = error
    elif stage == "final select":
        select_results[1] = error
    elif stage in ("pre-shutdown recv", "final recv"):
        conn.recv.side_effect = error
    elif stage == "shutdown":
        conn.shutdown.side_effect = error
    monkeypatch.setattr(select, "select", Mock(side_effect=select_results))

    assert control.stop() == f"socket error during {stage}: ProbeResetError; errno=54; winerror=10054"
    conn.close.assert_called_once()


def test_stub_control_late_stub_ends(tmp_path):
    control = _StubControl()
    record = tmp_path / "record"
    assert control.stop() == "not connected"
    process = _stub_process(record, control, "--sleep-before-ready", "1")
    try:
        assert process.wait(timeout=5) == 0
        assert not record.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize("echo", [True, False], ids=["echo", "silent"])
def test_stub_control_port_in_use(tmp_path, echo):
    control = _StubControl()
    address = control.listener.getsockname()
    assert control.stop() == "not connected"
    record = tmp_path / "record"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(address)
        listener.listen()
        listener.settimeout(5)
        process = _stub_process(record, control)
        try:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(5)
                token = b""
                while not token.endswith(b"\n"):
                    chunk = conn.recv(1024)
                    assert chunk
                    token += chunk
                assert token == (control.token + "\n").encode()
                if echo:
                    conn.sendall(token)
                assert process.wait(timeout=10) == 0
                assert not record.exists()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake home with a user extension, skills (``~/.pi/agent`` and ``~/.agents``), a prompt template, an MCP server,
    a context file and a settings file, and a project with its own extension, skill and MCP server.

    The test observes the extension, the skills, the prompt template and the MCP server only (see the module docstring).
    """
    home, cwd, markers = tmp_path / "home", tmp_path / "cwd", tmp_path / "markers"
    markers.mkdir()
    user = home / ".pi" / "agent"
    _write(
        user / "extensions" / "user-ext.ts", EXTENSION % {"marker": str(markers / "user-ext"), "command": "user-cmd"}
    )
    _write(user / "skills" / "user-skill" / "SKILL.md", "---\nname: user-skill\ndescription: user\n---\nx\n")
    _write(user / "prompts" / "user-prompt.md", "---\ndescription: user prompt\n---\nhello\n")
    # Not observed by the test (it lists commands and marker files only); kept as realistic user-level files.
    _write(user / "AGENTS.md", "USER CONTEXT FILE\n")
    _write(user / "settings.json", json.dumps({"defaultProvider": "anthropic"}))
    _write(
        user / "mcp.json",
        json.dumps({"mcpServers": {"usersrv": {"command": "touch", "args": [str(markers / "user-mcp")]}}}),
    )
    _write(home / ".agents" / "skills" / "user-agents-skill" / "SKILL.md", "---\nname: ua\ndescription: user\n---\nx\n")
    _write(
        cwd / ".pi" / "extensions" / "proj-ext.ts",
        EXTENSION % {"marker": str(markers / "proj-ext"), "command": "proj-cmd"},
    )
    _write(cwd / ".pi" / "skills" / "proj-skill" / "SKILL.md", "---\nname: proj-skill\ndescription: project\n---\nx\n")
    _write(
        cwd / ".pi" / "mcp.json",
        json.dumps({"mcpServers": {"projsrv": {"command": "touch", "args": [str(markers / "proj-mcp")]}}}),
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    return {"home": home, "cwd": cwd, "markers": markers}


def _rpc(command: list[str], env: dict[str, str], cwd: Path) -> dict[str, list[str]]:
    requests = "\n".join(json.dumps(r) for r in [{"id": "1", "type": "get_commands"}]) + "\n"
    result = subprocess.run(command, input=requests, cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    responses = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    [commands] = [r for r in responses if r.get("id") == "1"]
    assert commands["success"], result.stderr[-500:]
    listed = commands["data"]["commands"]
    return {
        "names": sorted(c["name"] for c in listed),
        "scopes": sorted({c.get("sourceInfo", {}).get("scope", "") for c in listed}),
    }


def _runner_command(cwd: Path, pi: str) -> tuple[list[str], dict[str, str], Path]:
    runner = PiRunner(cwd=cwd, pi_command=[pi])
    agent_dir = _make_private_agent_dir(cwd)
    prompt = runner._write_agent_dir(agent_dir, model=MODEL, system_prompt="S", trace_headers={})
    command = runner._command(model=MODEL, system_prompt_path=prompt, skill_dirs=pi_skill_dirs([], str(cwd)))
    command[command.index("--mode") + 1] = "rpc"
    env = runner._env(agent_dir, model=MODEL)
    env["OPENAI_API_KEY"] = "dummy-key-for-the-test"
    return command, env, agent_dir


@needs_pi
def test_user_configuration_is_not_loaded_and_project_configuration_is(world):
    command, env, agent_dir = _runner_command(world["cwd"], _pi())
    try:
        seen = _rpc(command, env, world["cwd"])
    finally:
        shutil.rmtree(agent_dir, ignore_errors=True)
    names = seen["names"]
    # The project extension and the project skill are part of the experiment.
    assert "proj-cmd" in names and "skill:proj-skill" in names
    # Nothing of the user level that the test observes: extension commands, skills (``~/.pi/agent`` and ``~/.agents``), prompt templates.
    assert not {"user-cmd", "user-prompt", "skill:user-skill", "skill:ua"} & set(names), names
    markers = sorted(p.name for p in world["markers"].iterdir())
    assert "proj-ext" in markers and "proj-mcp" in markers
    assert "user-ext" not in markers and "user-mcp" not in markers
    assert "user" not in seen["scopes"]


@needs_pi
def test_the_check_can_see_a_leak(world):
    """Control: pi started as a user would start it (no isolation) does load the user level."""
    env = {**__import__("os").environ, "OPENAI_API_KEY": "dummy", "PI_OFFLINE": "1", "PI_SKIP_VERSION_CHECK": "1"}
    seen = _rpc([_pi(), "--mode", "rpc", "--no-session", "--approve"], env, world["cwd"])
    assert {"user-cmd", "user-prompt", "skill:user-skill", "skill:ua", "proj-cmd"} <= set(seen["names"])
    assert (world["markers"] / "user-ext").exists()


def _stdout_records(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.split("\n")[:-1]
    records = []
    for line in lines:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            records.append(item)
    return records


def _run_environment_test(tmp_path, monkeypatch, *, before_record: str, before_ready: str = "0", forced: bool = False):
    markers = seed(monkeypatch, "openai")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "operator"))
    record = tmp_path / "mcp-env.json"
    control = _StubControl()
    server = McpServerSpec(
        name="echo",
        type="stdio",
        command=sys.executable,
        args=(
            str(Path(__file__).parent / "support" / "env_record_mcp.py"),
            str(record),
            "--control",
            control.argument,
            "--sleep-before-record",
            before_record,
            "--sleep-before-ready",
            before_ready,
        ),
    )
    runner = PiRunner(cwd=tmp_path, pi_command=[_pi()], mcp_servers=[server], gateway_api_key_env=GATEWAY_NAME)
    agent_dir = _make_private_agent_dir(tmp_path)
    process = None
    stub_state = "not connected"
    reason = ""
    killed = False
    connected = False
    started = time.monotonic()
    io_dir = tmp_path / "pi-io"
    io_dir.mkdir()
    stdout_path, stderr_path = io_dir / "stdout", io_dir / "stderr"
    try:
        prompt = runner._write_agent_dir(agent_dir, model=MODEL, system_prompt="S", trace_headers={})
        command = runner._command(model=MODEL, system_prompt_path=prompt, skill_dirs=[])
        command[command.index("--mode") + 1] = "rpc"
        env = runner._env(agent_dir, model=MODEL)
        request = (
            json.dumps(
                {
                    "id": "env",
                    "type": "bash",
                    "command": "env | cut -d= -f1; env | grep 'airedale-test-credential-' || true",
                }
            )
            + "\n"
        )
        with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open("w", encoding="utf-8") as stderr:
            try:
                process = subprocess.Popen(
                    command, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, cwd=tmp_path, env=env, text=True
                )
                assert process.stdin is not None
                try:
                    process.stdin.write(request)
                    process.stdin.flush()
                except BrokenPipeError:
                    reason = "pi closed stdin before the request"
                deadline = time.monotonic() + WAIT_TIMEOUT
                while not reason:
                    control.poll()
                    responses = [
                        r for r in _stdout_records(stdout_path) if r.get("type") == "response" and r.get("id") == "env"
                    ]
                    response = responses[-1] if responses else None
                    if forced and control.connection is not None:
                        connected = True
                        process.send_signal(signal.SIGSTOP)
                        break
                    if response is not None and (not response.get("success") or _last_record(record) is not None):
                        break
                    if process.poll() is not None:
                        reason = "pi exited before the response and record were ready"
                        break
                    if time.monotonic() >= deadline:
                        reason = f"response or complete record missing after {WAIT_TIMEOUT} s"
                        break
                    time.sleep(0.01)
            finally:
                if process is not None:
                    if process.stdin is not None:
                        with contextlib.suppress(BrokenPipeError):
                            process.stdin.close()
                    try:
                        process.wait(timeout=EXIT_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                        killed = True
                        reason = f"pi did not exit within {EXIT_TIMEOUT} s after the stdin close; killed"
    finally:
        try:
            stub_state = control.stop(STUB_TIMEOUT)
        finally:
            shutil.rmtree(agent_dir, ignore_errors=True)
    records = _stdout_records(stdout_path)
    responses = [r for r in records if r.get("type") == "response" and r.get("id") == "env"]
    response = responses[-1] if responses else None
    mcp_record = _last_record(record)
    failed = bool(
        reason
        or stub_state == "still running"
        or stub_state.startswith("socket error")
        or process is None
        or process.returncode != 0
        or response is None
        or not response.get("success")
        or mcp_record is None
    )
    version = "unknown"
    if failed:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            version = subprocess.run([_pi(), "--version"], text=True, capture_output=True, timeout=10).stdout.strip()
    state = (
        "absent"
        if not record.exists()
        else f"size={record.stat().st_size}, newline={record.read_bytes().endswith(bytes([10]))}"
    )
    diagnostics = (
        f"{reason}; elapsed={time.monotonic() - started:.2f}s; wait bound={WAIT_TIMEOUT}s; "
        f"pi exit={process.returncode if process is not None else 'not started'}; pi version={version}; "
        f"stderr={stderr_path.read_text(encoding='utf-8', errors='replace')[-2000:]}; "
        f"record={state}; stub={stub_state}; stdout kinds={[(r.get('type'), r.get('id')) for r in records]}"
    )
    return response, mcp_record, diagnostics, stub_state, killed, connected, markers, failed


@needs_pi
@pytest.mark.parametrize("before_record", ["0", "1.5"], ids=["fast-start", "slow-start"])
def test_shell_and_mcp_receive_filtered_environment(tmp_path, monkeypatch, before_record):
    response, mcp_record, diagnostics, stub_state, killed, _, markers, failed = _run_environment_test(
        tmp_path, monkeypatch, before_record=before_record
    )
    assert not killed and stub_state in ("not connected", "exited with pi", "stopped by the test"), diagnostics
    if response is not None and not response.get("success") and "unknown" in str(response.get("error", "")).lower():
        pytest.skip("pi has no RPC bash command")
    assert not failed, diagnostics
    assert response is not None and response.get("success"), diagnostics
    assert mcp_record is not None, diagnostics
    output = json.dumps(response.get("data"))
    assert "PATH" in output
    assert_hidden(output, markers)
    assert_hidden(mcp_record, markers)


@needs_pi
@pytest.mark.skipif(os.name == "nt", reason="SIGSTOP is not available on Windows")
@pytest.mark.parametrize("before_ready", ["0", "1"], ids=["ready-now", "ready-late"])
def test_forced_shutdown_stops_the_stub(tmp_path, monkeypatch, before_ready):
    monkeypatch.setattr(sys.modules[__name__], "EXIT_TIMEOUT", 1)
    _, mcp_record, diagnostics, stub_state, killed, connected, _, _ = _run_environment_test(
        tmp_path, monkeypatch, before_record="30", before_ready=before_ready, forced=True
    )
    assert connected, diagnostics
    assert killed, diagnostics
    assert "pi did not exit within 1 s after the stdin close; killed" in diagnostics
    assert stub_state == "stopped by the test", diagnostics
    assert mcp_record is None, diagnostics
    assert not (tmp_path / "mcp-env.json").exists()


def test_command_line_and_environment_cut_the_user_level(tmp_path):
    """No pi needed: the flags and the agent directory that cut the user-level sources."""
    runner = PiRunner(cwd=tmp_path, pi_command=["pi"])
    agent_dir = _make_private_agent_dir(tmp_path)
    try:
        prompt = runner._write_agent_dir(agent_dir, model=MODEL, system_prompt="S", trace_headers={})
        command = runner._command(model=MODEL, system_prompt_path=prompt, skill_dirs=[])
        env = runner._env(agent_dir, model=MODEL)
        # User skills (``~/.pi/agent/skills``, ``~/.agents/skills``, ancestors), prompts, themes and context files.
        for flag in ("--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files", "--no-session"):
            assert flag in command
        # Everything else of the user level lives in the agent directory, which is private to the run.
        assert env["PI_CODING_AGENT_DIR"] == str(agent_dir)
        assert agent_dir != Path.home() / ".pi" / "agent"
        allowed = {"airedale-system-prompt.md", "auth.json", "mcp.json", "models.json", "settings.json"}
        assert {p.name for p in agent_dir.iterdir()} <= allowed
        assert json.loads((agent_dir / "settings.json").read_text()) == {}
    finally:
        shutil.rmtree(agent_dir, ignore_errors=True)
