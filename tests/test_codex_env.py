# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
from codex_cli_bin import bundled_path_dir
from openai_codex.client import CodexClient, CodexConfig

from airedale.agent_env import find_launcher
from airedale.config.experiment import EnvConfig
from airedale.harness import codex

FAKE_CLI = Path(__file__).parent / "support" / "env_record_cli.py"


@pytest.mark.parametrize("path_value", [None, "custom-path", "inherited"])
def test_codex_client_receives_filtered_environment(tmp_path, monkeypatch, path_value):
    monkeypatch.setenv("DD_API_KEY", "secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("PATH", "parent-path")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "operator"))
    path = tmp_path / "env.json"
    original_spec = codex.launch_spec

    def fake_spec(**kwargs):
        kwargs["target"] = [sys.executable, str(FAKE_CLI), str(path), json.dumps(["PATH"]), "0"]
        return original_spec(**kwargs)

    monkeypatch.setattr(codex, "launch_spec", fake_spec)
    policy = (
        EnvConfig()
        if path_value == "inherited"
        else EnvConfig(allow=(), set={"PATH": path_value} if path_value else {})
    )
    runner = codex.CodexRunner(cwd=tmp_path, env_policy=policy)
    launcher = find_launcher()
    assert launcher is not None
    client = CodexClient(CodexConfig(codex_bin=str(launcher[0]), cwd=str(tmp_path), env=runner._codex_env()))
    try:
        client.start()
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        result = json.loads(path.read_text())
    finally:
        client.close()
    assert "DD_API_KEY" not in result["names"]
    assert "ANTHROPIC_API_KEY" not in result["names"]
    prefix = str(bundled_path_dir()) if bundled_path_dir() is not None else ""
    expected_path = "parent-path" if path_value == "inherited" else path_value
    assert result["values"]["PATH"] == os.pathsep.join(part for part in (prefix, expected_path) if part)


def test_native_gateway_key_without_base_url_remains_inherited(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "native-key")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "operator"))
    runner = codex.CodexRunner(cwd=tmp_path, gateway_token="native-key", gateway_api_key_envs=["OPENAI_API_KEY"])
    env = runner._codex_env()
    spec = json.loads(env["AIREDALE_ENV_LAUNCH"])
    assert "OPENAI_API_KEY" not in spec["rules"]["always_remove"]
    assert runner.agent_env_report is not None
    assert "OPENAI_API_KEY" in runner.agent_env_report.passed
    assert not (tmp_path / codex.ISOLATED_CODEX_HOME_DIRNAME / "auth.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows environment identity")
def test_windows_path_set_is_normalized_before_sdk_merge(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "parent-path")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "operator"))
    env = codex.CodexRunner(cwd=tmp_path, env_policy=EnvConfig(set={"path": "set-path"}))._codex_env()
    assert "path" not in env
    prefix = str(bundled_path_dir()) if bundled_path_dir() is not None else ""
    assert env["PATH"] == os.pathsep.join(part for part in (prefix, "set-path") if part)


@pytest.mark.parametrize("policy", [EnvConfig(allow=()), EnvConfig(deny=("OPENAI_API_KEY",))])
def test_filtered_key_copies_auth_json(tmp_path, monkeypatch, policy):
    operator = tmp_path / "operator"
    operator.mkdir()
    (operator / "auth.json").write_text('{"tokens": "operator"}')
    monkeypatch.setenv("CODEX_HOME", str(operator))
    monkeypatch.setenv("OPENAI_API_KEY", "parent-secret")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    runner = codex.CodexRunner(cwd=cwd, env_policy=policy)
    runner._codex_env()
    assert (cwd / codex.ISOLATED_CODEX_HOME_DIRNAME / "auth.json").read_text() == '{"tokens": "operator"}'
