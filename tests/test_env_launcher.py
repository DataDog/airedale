# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import importlib.metadata
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from airedale.agent_env import LAUNCH_VARIABLE, launch_spec, resolve

SCRIPT = Path(__file__).parent / "support" / "env_record_cli.py"
LAUNCHER = Path(sys.executable).parent / ("airedale-env-launcher.exe" if os.name == "nt" else "airedale-env-launcher")


def invoke(
    tmp_path, parent, *, allow=("*",), deny=(), gateway_names=(), set_values=None, runner_values=None, late=None, code=0
):
    result = resolve(
        parent,
        provider="anthropic",
        allow=allow,
        deny=deny,
        gateway_names=gateway_names,
        set_values=set_values,
        runner_values=runner_values,
    )
    record = tmp_path / "record.json"
    names = ["TZ", "DD_SITE", "OPENAI_API_KEY", "GATEWAY_KEY", "AWS_LATE", "LATE", "ANTHROPIC_API_KEY"]
    target = [sys.executable, str(SCRIPT), str(record), json.dumps(names), str(code)]
    env = dict(parent)
    env.update(set_values or {})
    env.update(runner_values or {})
    env.update(late or {})
    env[LAUNCH_VARIABLE] = launch_spec(
        version=importlib.metadata.version("airedale"), target=target, keep=result.keep, rules=result.rules
    )
    process = subprocess.run([str(LAUNCHER)], input=b"round trip", capture_output=True, env=env, timeout=20)
    return process, json.loads(record.read_text()) if record.exists() else None


def base_env():
    return {
        key: value
        for key, value in os.environ.items()
        if key.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"}
    }


def test_filter_keep_and_round_trip(tmp_path):
    parent = {**base_env(), "TZ": "parent", "DD_SITE": "site", "OPENAI_API_KEY": "unused", "GATEWAY_KEY": "secret"}
    process, record = invoke(
        tmp_path,
        parent,
        allow=["*", "DD_SITE", "OPENAI_API_KEY", "GATEWAY_KEY"],
        deny=["AWS_*"],
        gateway_names=["GATEWAY_KEY"],
        set_values={"TZ": "UTC"},
        late={"AWS_LATE": "secret", "LATE": "ok"},
        code=7,
    )
    assert process.returncode == 7 and process.stdout == b"round trip"
    assert record is not None
    assert record["values"]["TZ"] == "UTC" and record["values"]["DD_SITE"] == "site"
    assert all(record["values"][name] is None for name in ("OPENAI_API_KEY", "GATEWAY_KEY", "AWS_LATE"))
    assert record["values"]["LATE"] == "ok" and LAUNCH_VARIABLE not in record["names"]


def test_late_names_and_runner_values(tmp_path):
    process, record = invoke(
        tmp_path,
        base_env(),
        allow=[],
        gateway_names=["ANTHROPIC_API_KEY", "GATEWAY_KEY"],
        runner_values={"ANTHROPIC_API_KEY": "gateway"},
        late={"LATE": "secret", "GATEWAY_KEY": "secret"},
    )
    assert process.returncode == 0
    assert record is not None
    assert record["values"]["LATE"] is None
    assert record["values"]["GATEWAY_KEY"] is None
    assert record["values"]["ANTHROPIC_API_KEY"] == "gateway"


def test_datadog_pattern_does_not_allow_name(tmp_path):
    process, record = invoke(tmp_path, {**base_env(), "DD_SITE": "site"}, allow=["*", "D*"])
    assert process.returncode == 0
    assert record is not None
    assert record["values"]["DD_SITE"] is None


def test_windows_parent_open_failure_does_not_spawn(capsys):
    from airedale.env_launcher import _run_windows

    class Api:
        def OpenProcess(self, *args):  # noqa: N802
            return None

    def forbidden(*args, **kwargs):
        raise AssertionError("must not spawn")

    assert _run_windows(["target"], {}, api=Api(), popen=forbidden) == 2
    assert "Windows process error" in capsys.readouterr().err


def test_windows_attach_failure_stops_process(monkeypatch, capsys):
    from airedale.env_launcher import _run_windows

    calls = []

    class Api:
        def OpenProcess(self, *args):  # noqa: N802
            return 42

        def CloseHandle(self, handle):  # noqa: N802
            calls.append(("close", handle))

    class Process:
        pid = 123

        def kill(self):
            calls.append("kill")

        def wait(self):
            calls.append("wait")

    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: calls.append(args[0]))
    assert _run_windows(["target"], {}, api=Api(), popen=lambda *a, **kw: Process(), attach=lambda pid: None) == 2
    assert calls == [["taskkill", "/PID", "123", "/T", "/F"], "kill", "wait", ("close", 42)]
    assert "Windows process error" in capsys.readouterr().err


def test_missing_distribution_fails_closed(monkeypatch, capsysbinary):
    from airedale.env_launcher import main

    monkeypatch.setenv(LAUNCH_VARIABLE, json.dumps({"version": "1", "target": [], "keep": [], "rules": {}}))

    def missing(_name):
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert main() == 2
    assert capsysbinary.readouterr().err == b"agent environment launcher: invalid spec or target\n"


def test_real_launcher_lookup():
    from airedale.agent_env import find_launcher

    result = find_launcher()
    assert result is not None
    path, source = result
    assert source == "distribution"
    assert path == LAUNCHER.resolve()


def test_launcher_lookup_order(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from airedale import agent_env

    filename = "airedale-env-launcher.exe" if os.name == "nt" else "airedale-env-launcher"
    paths = [tmp_path / name / filename for name in ("dist", "bin", "scripts", "user")]
    for path in paths:
        path.parent.mkdir()
        path.touch()
    entry = SimpleNamespace(name=filename, locate=lambda: paths[0])
    monkeypatch.setattr(agent_env.importlib.metadata, "distribution", lambda name: SimpleNamespace(files=[entry]))
    monkeypatch.setattr(agent_env.sys, "executable", str(paths[1].parent / "python"))
    monkeypatch.setattr(
        agent_env.sysconfig, "get_path", lambda name, scheme=None: str(paths[3 if scheme else 2].parent)
    )
    for path, source in zip(paths, ("distribution", "executable", "scripts", "user"), strict=True):
        assert agent_env.find_launcher() == (path.resolve(), source)
        path.unlink()
    assert agent_env.find_launcher() is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "{",
        json.dumps(
            {
                "version": "wrong",
                "target": [sys.executable],
                "keep": [],
                "rules": {"allow": ["*"], "deny": [], "always_remove": []},
            }
        ),
    ],
)
def test_invalid_spec_fails_closed(raw):
    env = base_env()
    if raw is not None:
        env[LAUNCH_VARIABLE] = raw
    process = subprocess.run([str(LAUNCHER)], env=env, capture_output=True, timeout=20)
    assert process.returncode == 2
    assert process.stderr == b"agent environment launcher: invalid spec or target\n"
