# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import importlib.metadata
import json
import os
import shutil
import subprocess
import sys

import pytest
from support.launcher_wrapper import shell_wrapped_launcher
from test_env_launcher import LAUNCHER, SCRIPT, base_env

from airedale.agent_env import LAUNCH_VARIABLE, launch_spec, resolve

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX exec semantics")
BASH = shutil.which("bash")


@pytest.mark.parametrize(
    "shell",
    ["/bin/sh", pytest.param(BASH, marks=pytest.mark.skipif(BASH is None, reason="bash not found"), id="bash")],
)
@pytest.mark.parametrize(
    "parent,allow,deny,set_values,expected",
    [
        ({}, ("*",), (), {}, {"SHLVL": None, "PWD": None}),
        ({"SHLVL": "3"}, ("*",), (), {}, {"SHLVL": "3"}),
        ({}, ("*",), (), {"SHLVL": "7"}, {"SHLVL": "7"}),
        ({}, ("SHLVL",), (), {}, {"SHLVL": None}),
        ({"SHLVL": "3"}, ("*",), ("SHLVL",), {}, {"SHLVL": None}),
    ],
    ids=["absent", "parent", "set", "allow-absent", "deny-parent"],
)
def test_shell_wrapper_adds_no_names(tmp_path, shell, parent, allow, deny, set_values, expected):
    assert shell is not None
    wrapper = shell_wrapped_launcher(tmp_path, shell)
    record = tmp_path / "record.json"
    result = resolve(parent, provider="anthropic", allow=allow, deny=deny, set_values=set_values)
    env = {
        **base_env(),
        **parent,
        **set_values,
        LAUNCH_VARIABLE: launch_spec(
            version=importlib.metadata.version("airedale"),
            target=[sys.executable, str(SCRIPT), str(record), '["SHLVL", "PWD"]', "0"],
            keep=result.keep,
            rules=result.rules,
        ),
    }
    process = subprocess.run([str(wrapper)], env=env, capture_output=True, timeout=20, cwd=tmp_path)
    assert process.returncode == 0, process.stderr
    observed = json.loads(record.read_text())
    for name, value in expected.items():
        assert observed["values"][name] == value
        assert (name in observed["names"]) is (value is not None)


def test_exec_preserves_pid_and_posix_identity(tmp_path):
    record = tmp_path / "record.json"
    parent = {**base_env(), "tz": "parent", "TZ": "parent"}
    result = resolve(parent, provider="openai", allow=[], set_values={"TZ": "UTC"})
    parent.update(
        {
            "TZ": "UTC",
            LAUNCH_VARIABLE: launch_spec(
                version=importlib.metadata.version("airedale"),
                target=[sys.executable, str(SCRIPT), str(record), '["tz", "TZ"]', "0"],
                keep=result.keep,
                rules=result.rules,
            ),
        }
    )
    process = subprocess.Popen(
        [str(LAUNCHER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=parent
    )
    stdout, _ = process.communicate(b"input", timeout=20)
    recorded = json.loads(record.read_text())
    assert process.returncode == 0 and stdout == b"input"
    assert recorded["pid"] == process.pid
    assert recorded["values"] == {"tz": None, "TZ": "UTC"}
