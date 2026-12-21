# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import pytest

from airedale.agent_env import EnvRules, inherited, launch_spec, resolve, sdk_environment, valid_entry


@pytest.mark.parametrize(
    ("name", "allow", "deny", "removed", "windows", "expected"),
    [
        ("PATH", ("*",), (), (), False, True),
        ("PATH", (), (), (), False, False),
        ("PATH", ("*",), ("*",), (), False, False),
        ("path", ("PATH",), ("pAtH",), (), False, False),
        ("AWS_KEY", ("AWS_*",), (), (), False, True),
        ("AWS_KEY", ("AWS",), (), (), False, False),
        ("dd_SITE", ("*",), (), (), False, False),
        ("DD_SITE", ("D*",), (), (), False, False),
        ("dd_SITE", ("DD_SITE",), (), (), False, True),
        ("OPENAI_API_KEY", ("OPENAI_API_KEY",), (), ("OPENAI_API_KEY",), False, False),
        ("systemroot", (), ("*",), (), True, True),
    ],
)
def test_rules(name, allow, deny, removed, windows, expected):
    assert inherited(name, EnvRules(allow, deny, removed), windows=windows) is expected


def test_shell_start_names_follow_parent():
    result = resolve({}, provider="anthropic")
    assert {"PWD", "SHLVL"} <= set(result.rules.always_remove)

    parent = {"SHLVL": "3", "PWD": "/w"}
    result = resolve(parent, provider="anthropic")
    assert not {"PWD", "SHLVL"} & set(result.rules.always_remove)
    assert result.env == parent

    result = resolve({"shlvl": "1"}, provider="anthropic", windows=False)
    assert "PWD" in result.rules.always_remove
    assert "SHLVL" not in result.rules.always_remove
    assert result.env == {"shlvl": "1"}

    result = resolve({"PATH": "/bin"}, provider="anthropic")
    assert result.env == {"PATH": "/bin"}
    assert result.keep == ()
    assert result.report.passed == ("PATH",)
    assert result.report.removed == ()


def test_credentials_and_gateway_names():
    parent = {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "b", "GATEWAY_KEY": "c"}
    native = resolve(parent, provider="anthropic", gateway_names=["gateway_key", "anthropic_api_key"])
    assert native.env == {"ANTHROPIC_API_KEY": "a"}
    assert resolve(parent, provider="anthropic", gateway_credential=True, gateway_names=["GATEWAY_KEY"]).env == {}
    assert resolve(parent, provider="anthropic", allow=[]).env == {}
    assert (
        resolve(
            parent, provider="anthropic", allow=["OPENAI_API_KEY", "GATEWAY_KEY"], gateway_names=["GATEWAY_KEY"]
        ).env
        == {}
    )


def test_pi_session_and_windows_requirements():
    parent = {
        "pi_model": "outer",
        "systemroot": "root",
        "windir": "win",
        "systemdrive": "drive",
        "comspec": "shell",
        "pathext": "ext",
    }
    assert resolve(parent, provider="openai", pi=True, windows=True, deny=["*"]).env == {
        "SYSTEMROOT": "root",
        "WINDIR": "win",
        "SYSTEMDRIVE": "drive",
        "COMSPEC": "shell",
        "PATHEXT": "ext",
    }


def test_set_runner_precedence_and_identity():
    result = resolve({"tz": "x", "TZ": "y"}, provider="openai", allow=[], set_values={"TZ": "UTC"}, windows=False)
    assert result.env == {"TZ": "UTC"}
    assert result.report.passed == ("TZ",)
    assert result.report.removed == ("tz",)
    result = resolve(
        {"tz": "x"}, provider="openai", set_values={"tZ": "UTC"}, runner_values={"TZ": "runner"}, windows=True
    )
    assert result.env == {"TZ": "runner"}
    assert result.keep == ("TZ",)
    assert not result.report.removed


def test_sdk_environment_uses_platform_identity():
    assert sdk_environment({"path": "set"}, {"PATH": "runner"}, windows=True) == {"PATH": "runner"}
    assert sdk_environment({"path": "set"}, {"PATH": "runner"}, windows=False) == {
        "path": "set",
        "PATH": "runner",
    }


def test_gateway_set_rejected_and_runner_can_replace_gateway_name():
    with pytest.raises(ValueError):
        resolve({}, provider="anthropic", gateway_names=["GATEWAY"], set_values={"gateway": "literal"})
    result = resolve(
        {"ANTHROPIC_API_KEY": "parent"},
        provider="anthropic",
        gateway_credential=True,
        gateway_names=["ANTHROPIC_API_KEY"],
        runner_values={"ANTHROPIC_API_KEY": "gateway"},
    )
    assert result.env == {"ANTHROPIC_API_KEY": "gateway"}
    assert result.keep == ("ANTHROPIC_API_KEY",)
    assert not result.report.removed


@pytest.mark.parametrize("value", ["", "X=Y", "X\x00Y", "A*B", "A**"])
def test_invalid_entries(value):
    assert not valid_entry(value)


def test_spec_size():
    with pytest.raises(ValueError):
        launch_spec(version="1", target=["x" * 32000], keep=[], rules=EnvRules())
