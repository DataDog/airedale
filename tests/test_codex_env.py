# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from codex_cli_bin import bundled_path_dir
from openai_codex.client import CodexClient, CodexConfig
from support.env_markers import GATEWAY_NAME, assert_hidden, seed
from support.launcher_wrapper import shell_wrapped_launcher

from airedale.agent_env import find_launcher
from airedale.config.experiment import EnvConfig
from airedale.harness import codex

BASH = shutil.which("bash")
FAKE_CLI = Path(__file__).parent / "support" / "env_record_cli.py"


def test_marker_recorder_detects_unfiltered_environment(tmp_path, monkeypatch):
    markers = seed(monkeypatch, "openai")
    record = tmp_path / "unfiltered.json"
    subprocess.run([sys.executable, str(FAKE_CLI), str(record), "[]", "0"], input=b"", check=True)
    observed = json.loads(record.read_text())
    assert {name.upper() for name in markers} <= {name.upper() for name in observed["names"]}
    assert set(markers.values()) <= set(observed["marker_values"])
    with pytest.raises(AssertionError):
        assert_hidden(observed, markers)


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell wrapper")
@pytest.mark.skipif(BASH is None, reason="bash not found")
def test_shell_wrapper_adds_no_codex_names(tmp_path, monkeypatch):
    assert BASH is not None
    wrapper = shell_wrapped_launcher(tmp_path, BASH)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "operator"))
    monkeypatch.delenv("SHLVL", raising=False)
    monkeypatch.delenv("PWD", raising=False)
    record = tmp_path / "env.json"
    original_spec = codex.launch_spec

    def fake_spec(**kwargs):
        kwargs["target"] = [sys.executable, str(FAKE_CLI), str(record), "[]", "0"]
        return original_spec(**kwargs)

    monkeypatch.setattr(codex, "launch_spec", fake_spec)
    runner = codex.CodexRunner(cwd=tmp_path, env_policy=EnvConfig())
    client = CodexClient(CodexConfig(codex_bin=str(wrapper), cwd=str(tmp_path), env=runner._codex_env()))
    try:
        client.start()
        deadline = time.monotonic() + 5
        while not record.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        observed = json.loads(record.read_text())
    finally:
        client.close()
    assert "SHLVL" not in observed["names"]
    assert "PWD" not in observed["names"]


@pytest.mark.parametrize("path_value", [None, "custom-path", "inherited"])
def test_codex_client_receives_filtered_environment(tmp_path, monkeypatch, path_value):
    markers = seed(monkeypatch, "openai")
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
    runner = codex.CodexRunner(cwd=tmp_path, env_policy=policy, gateway_api_key_envs=[GATEWAY_NAME])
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
    assert_hidden(result, markers)
    prefix = str(bundled_path_dir()) if bundled_path_dir() is not None else ""
    expected_path = "parent-path" if path_value == "inherited" else path_value
    assert result["values"]["PATH"] == os.pathsep.join(part for part in (prefix, expected_path) if part)


@pytest.mark.parametrize("path_value", [None, "set-path"])
def test_no_bundled_directory_preserves_path_policy(tmp_path, monkeypatch, path_value):
    monkeypatch.setattr(codex, "bundled_path_dir", lambda: None)
    monkeypatch.setenv("PATH", "parent-path")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "operator"))
    policy = EnvConfig(deny=("PATH",), set={"PATH": path_value} if path_value else {})
    runner = codex.CodexRunner(cwd=tmp_path, env_policy=policy)
    env = runner._codex_env()
    spec = json.loads(env["AIREDALE_ENV_LAUNCH"])
    if path_value is None:
        assert "PATH" not in env
        assert "PATH" not in spec["keep"]
    else:
        assert env["PATH"] == path_value
        assert "PATH" in spec["keep"]

    record = tmp_path / "path.json"
    spec["target"] = [sys.executable, str(FAKE_CLI), str(record), json.dumps(["PATH"]), "0"]
    env["AIREDALE_ENV_LAUNCH"] = json.dumps(spec)
    launcher = find_launcher()
    assert launcher is not None
    client = CodexClient(CodexConfig(codex_bin=str(launcher[0]), cwd=str(tmp_path), env=env))
    try:
        client.start()
        deadline = time.monotonic() + 5
        while not record.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        observed = json.loads(record.read_text())
    finally:
        client.close()
    assert observed["values"]["PATH"] == path_value
    assert ("PATH" in observed["names"]) is (path_value is not None)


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
