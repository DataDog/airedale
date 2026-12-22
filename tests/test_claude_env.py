# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from claude_agent_sdk import ClaudeSDKClient
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from support.env_markers import GATEWAY_NAME, assert_hidden, seed
from support.launcher_wrapper import shell_wrapped_launcher

from airedale.agent_env import LAUNCH_VARIABLE, WINDOWS_REQUIRED_NAMES
from airedale.config.experiment import EnvConfig
from airedale.harness import claude
from airedale.types import ModelSpec

BASH = shutil.which("bash")
MODEL = ModelSpec.parse("anthropic/claude-test")
FAKE_CLI = Path(__file__).parent / "support" / "claude_env_cli.py"


def test_target_uses_sdk_checks(monkeypatch):
    checked = []
    monkeypatch.setattr(SubprocessCLITransport, "_find_cli", lambda self: "/example/claude")
    monkeypatch.setattr(
        SubprocessCLITransport, "_reject_windows_batch_cli", staticmethod(lambda path: checked.append(path))
    )
    assert claude._claude_cli_target() == "/example/claude"
    assert checked == ["/example/claude"]


@pytest.mark.parametrize("system,raises", [("Windows", True), ("Linux", False)])
def test_target_rejects_batch_on_windows(monkeypatch, system, raises):
    monkeypatch.setattr("claude_agent_sdk._internal.transport.subprocess_cli.platform.system", lambda: system)
    monkeypatch.setattr(SubprocessCLITransport, "_find_cli", lambda self: "C:/example/claude.cmd")
    if raises:
        with pytest.raises(Exception, match="Refusing to execute batch script"):
            claude._claude_cli_target()
    else:
        assert claude._claude_cli_target().endswith(".cmd")


@pytest.mark.parametrize("policy", [EnvConfig(), EnvConfig(allow=()), EnvConfig(deny=("*",))])
def test_sdk_transport_launches_filtered_environment(tmp_path, monkeypatch, policy):
    markers = seed(monkeypatch, "anthropic")
    for name in (
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_AGENT_SDK_VERSION",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE",
        "PWD",
    ):
        monkeypatch.setenv(name, "outer-value")
    result = _run_transport(tmp_path, monkeypatch, policy)
    assert_hidden(result, markers)
    assert LAUNCH_VARIABLE not in result["names"]
    assert result["values"] == {
        "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
        "CLAUDE_AGENT_SDK_VERSION": importlib.metadata.version("claude-agent-sdk"),
        "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
        "PWD": str(tmp_path),
    }


def test_native_gateway_key_without_base_url_remains_inherited(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "native-key")
    runner = claude.ClaudeRunner(cwd=tmp_path, gateway_api_key="native-key", gateway_api_key_envs=["ANTHROPIC_API_KEY"])
    options = runner._build_options(model=MODEL, system_prompt="", trace_headers={})
    spec = json.loads(options.env[LAUNCH_VARIABLE])
    assert "ANTHROPIC_API_KEY" not in spec["rules"]["always_remove"]
    assert runner.agent_env_report is not None
    assert "ANTHROPIC_API_KEY" in runner.agent_env_report.passed


@pytest.mark.skipif(os.name != "nt", reason="Windows environment identity")
def test_windows_set_name_is_normalized_before_sdk_merge(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "parent")
    options = claude.ClaudeRunner(cwd=tmp_path, env_policy=EnvConfig(set={"tz": "UTC"}))._build_options(
        model=MODEL, system_prompt="", trace_headers={}
    )
    assert options.env["TZ"] == "UTC"
    assert "tz" not in options.env


@pytest.mark.parametrize(
    "launcher",
    [
        "installed",
        pytest.param("/bin/sh", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX shell wrapper")),
        pytest.param(
            "bash",
            marks=[
                pytest.mark.skipif(os.name == "nt", reason="POSIX shell wrapper"),
                pytest.mark.skipif(BASH is None, reason="bash not found"),
            ],
        ),
    ],
)
def test_sdk_adds_no_unlisted_environment_names(tmp_path, monkeypatch, launcher):
    if launcher != "installed":
        shell = BASH if launcher == "bash" else launcher
        assert shell is not None
        wrapper = shell_wrapped_launcher(tmp_path, shell)
        monkeypatch.setattr(claude, "find_launcher", lambda: (wrapper, "distribution"))
    for name in list(os.environ):
        if name.upper() not in WINDOWS_REQUIRED_NAMES:
            monkeypatch.delenv(name, raising=False)
    python_runtime = {"LC_CTYPE": "C.UTF-8"}
    if sys.platform == "darwin":
        python_runtime["__CF_USER_TEXT_ENCODING"] = "0x1F5:0:0"
    result = _run_transport(tmp_path, monkeypatch, EnvConfig(set=python_runtime))
    assert set(result["names"]) <= set(result["keep"])


def _run_transport(tmp_path, monkeypatch, policy):
    path = tmp_path / "env.json"
    original_spec = claude.launch_spec

    def fake_spec(**kwargs):
        kwargs["target"] = [sys.executable, str(FAKE_CLI), str(path)]
        return original_spec(**kwargs)

    monkeypatch.setattr(claude, "launch_spec", fake_spec)
    monkeypatch.setattr(claude, "_claude_cli_target", lambda: sys.executable)
    runner = claude.ClaudeRunner(cwd=tmp_path, env_policy=policy, gateway_api_key_envs=[GATEWAY_NAME])
    options = runner._build_options(model=MODEL, system_prompt="", trace_headers={})
    spec = json.loads(options.env[LAUNCH_VARIABLE])

    async def run():
        client = ClaudeSDKClient(options)
        await asyncio.wait_for(client.connect(), timeout=10)
        await client.disconnect()

    asyncio.run(run())
    data = json.loads(path.read_text())
    data["keep"] = spec["keep"]
    return data
