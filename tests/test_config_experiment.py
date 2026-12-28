# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for airedale.config.experiment — load_experiment parsing and validation."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from airedale.config import ConfigError
from airedale.config.experiment import EnvConfig, ScenarioConfig, load_experiment

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def write_toml(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "experiment.toml"
    p.write_text(textwrap.dedent(content))
    return p


MINIMAL = """
project = "test-project"
models = ["anthropic/claude-3-haiku-20240307"]

[scenarios.default]
description = "Default scenario"

[tasks.task1]
prompt = "What is X?"
criteria = ["Defines X correctly"]
"""


class TestWorkdirCapture:
    @staticmethod
    def parse(tmp_path, value):
        from airedale.config.experiment import _parse_workdir

        return _parse_workdir("test", {"capture": value}, config_dir=tmp_path).capture

    def test_capture_true_defaults(self, tmp_path):
        from airedale.config.experiment import WorkdirCaptureConfig

        assert self.parse(tmp_path, True) == WorkdirCaptureConfig()
        assert self.parse(tmp_path, {}) == WorkdirCaptureConfig()

    def test_capture_false_and_absent(self, tmp_path):
        assert self.parse(tmp_path, False) is None
        assert load_experiment(write_toml(tmp_path, MINIMAL)).scenarios[0].workdir is None

    def test_capture_table(self, tmp_path):
        from airedale.config.experiment import WorkdirCaptureConfig

        assert self.parse(
            tmp_path,
            {"max_bytes": 4096, "max_files": 3, "max_file_bytes": 100, "exclude": ["./node_modules/"]},
        ) == WorkdirCaptureConfig(4096, 3, 100, ("node_modules",))

    @pytest.mark.parametrize(
        "value",
        [
            "true",
            {"unknown": 1},
            {"max_bytes": 4095},
            {"max_bytes": 2000001},
            {"max_files": 0},
            {"max_files": 10001},
            {"max_file_bytes": 0},
            {"max_file_bytes": 262145},
            {"max_files": True},
            {"exclude": "dist"},
        ],
    )
    def test_capture_ranges(self, tmp_path, value):
        with pytest.raises(ConfigError):
            self.parse(tmp_path, value)

    @pytest.mark.parametrize("path", ["", ".", "./", "/abs", "a/../b", "a//b", "a/./b", "foo\\bar", "a\0b"])
    def test_exclude_refused(self, tmp_path, path):
        with pytest.raises(ConfigError):
            self.parse(tmp_path, {"exclude": [path]})

    def test_exclude_too_many(self, tmp_path):
        with pytest.raises(ConfigError, match="64"):
            self.parse(tmp_path, {"exclude": ["x"] * 65})

    def test_exclude_entry_too_long(self, tmp_path):
        with pytest.raises(ConfigError, match="255"):
            self.parse(tmp_path, {"exclude": ["é" * 128]})

    def test_envelope_bound_uses_longest_codes(self, tmp_path):
        import json

        from airedale.config.experiment import WorkdirCaptureConfig, capture_envelope, capture_envelope_bound

        paths = tuple(["é" * 127] * 4 + ["é" * 81, "x" * 252])
        config = WorkdirCaptureConfig(4096, 200, 1, paths)
        short = capture_envelope(
            config,
            mode="files",
            status="partial",
            reason="unreadable_paths",
            truncated=False,
            total_files=10**20 - 1,
            omitted_files=10**20 - 1,
        )
        short["files"] = []
        assert len(json.dumps(short, ensure_ascii=True)) <= 4096 < capture_envelope_bound(config)
        with pytest.raises(ConfigError, match="byte limit"):
            self.parse(tmp_path, {"max_bytes": 4096, "max_file_bytes": 1, "exclude": list(paths)})

    def test_pathspecs_too_long(self, tmp_path):
        skills = {f"s{i}": str(tmp_path / ("x" * 240 + str(i))) for i in range(1000)}
        from airedale.config.experiment import _parse_scenario

        with pytest.raises(ConfigError, match="16 KiB"):
            _parse_scenario(
                "test", {"workdir": {"capture": True}, "skills": list(skills)}, {}, skills, {}, config_dir=tmp_path
            )

    @pytest.mark.parametrize("key,low,high", [("max_bytes", 4096, 2000000), ("max_files", 1, 10000)])
    def test_capture_range_endpoints(self, tmp_path, key, low, high):
        for value in (low, high):
            settings = {key: value}
            if key == "max_bytes":
                settings["max_file_bytes"] = 1
            assert self.parse(tmp_path, settings) is not None

    def test_max_file_bytes_above_max_bytes(self, tmp_path):
        with pytest.raises(ConfigError):
            self.parse(tmp_path, {"max_bytes": 4096, "max_file_bytes": 4097})
        assert self.parse(tmp_path, {"max_bytes": 4096, "max_file_bytes": 4096}) is not None

    def test_exclude_normalized(self, tmp_path):
        capture = self.parse(tmp_path, {"exclude": ["./node_modules/"]})
        assert capture is not None
        assert capture.exclude == ("node_modules",)

    def test_defaults_workdir_replaced(self, tmp_path):
        config = MINIMAL.replace(
            '[scenarios.default]\ndescription = "Default scenario"',
            "[defaults.workdir]\ncapture = true\n\n[scenarios.default.workdir]\ncapture = false",
        )
        workdir = load_experiment(write_toml(tmp_path, config)).scenarios[0].workdir
        assert workdir is not None and workdir.capture is None


class TestAgentEnv:
    def test_scenario_accepts_positional_env(self):
        env = EnvConfig(deny=("AWS_*",))
        scenario = ScenarioConfig("s", None, None, (), None, None, None, (), None, "native", None, env)
        assert scenario.env is env
        assert scenario.codex_sandbox == "read-only"
        assert scenario.codex_network_access is False

    def test_defaults_and_per_key_fallback(self, tmp_path):
        default = load_experiment(write_toml(tmp_path, MINIMAL)).scenarios[0].env
        assert default.allow == ("*",) and default.deny == () and default.set == {}
        text = MINIMAL.replace(
            "[scenarios.default]",
            '[defaults.env]\nallow = ["PATH"]\ndeny = ["AWS_*"]\n\n'
            '[scenarios.default.env]\nset = { TZ = "UTC" }\n\n[scenarios.default]',
        )
        env = load_experiment(write_toml(tmp_path, text)).scenarios[0].env
        assert (env.allow, env.deny, env.set) == (("PATH",), ("AWS_*",), {"TZ": "UTC"})

    @pytest.mark.parametrize(
        "entry",
        [
            'inherit = "all"',
            'allow = "PATH"',
            'allow = [""]',
            'allow = ["A*B"]',
            'allow = ["DD_*"]',
            'deny = ["A=B"]',
            'set = "TZ"',
            "set = { TZ = 1 }",
            'set = { TZ = "x", tz = "y" }',
            'set = { "X*" = "x" }',
        ],
    )
    def test_invalid_env(self, tmp_path, entry):
        text = MINIMAL.replace("[scenarios.default]", f"[defaults.env]\n{entry}\n\n[scenarios.default]")
        with pytest.raises(ConfigError):
            load_experiment(write_toml(tmp_path, text))

    @pytest.mark.parametrize(
        "table",
        [
            {"allow": ["BAD\x00NAME"]},
            {"deny": ["BAD\x00NAME"]},
            {"set": {"BAD\x00NAME": "x"}},
            {"set": {"GOOD": "x\x00y"}},
        ],
    )
    def test_nul_is_rejected(self, table):
        from airedale.config.experiment import _parse_env_table

        with pytest.raises(ConfigError):
            _parse_env_table(table, "env")

    def test_reserved_names_in_both_cases(self, tmp_path):
        from airedale.agent_env import RESERVED_SET_NAMES

        for name in RESERVED_SET_NAMES:
            for spelling in (name, name.lower()):
                text = MINIMAL.replace(
                    "[scenarios.default]", f'[defaults.env.set]\n{spelling} = "x"\n\n[scenarios.default]'
                )
                with pytest.raises(ConfigError):
                    load_experiment(write_toml(tmp_path, text))


class TestTimeoutSeconds:
    def test_absent_is_none(self, tmp_path):
        assert load_experiment(write_toml(tmp_path, MINIMAL)).scenarios[0].timeout_seconds is None

    def test_defaults_value_applies(self, tmp_path):
        config = MINIMAL.replace("[scenarios.default]", "[defaults]\ntimeout_seconds = 600\n\n[scenarios.default]")
        assert load_experiment(write_toml(tmp_path, config)).scenarios[0].timeout_seconds == 600.0

    def test_scenario_value_wins_over_defaults(self, tmp_path):
        config = MINIMAL.replace(
            "[scenarios.default]", "[defaults]\ntimeout_seconds = 600\n\n[scenarios.default]\ntimeout_seconds = 30"
        )
        assert load_experiment(write_toml(tmp_path, config)).scenarios[0].timeout_seconds == 30.0

    @pytest.mark.parametrize("value", ["600", "0.5"])
    def test_int_and_float_accepted(self, tmp_path, value):
        config = MINIMAL.replace("[scenarios.default]", f"[scenarios.default]\ntimeout_seconds = {value}")
        assert load_experiment(write_toml(tmp_path, config)).scenarios[0].timeout_seconds == float(value)

    @pytest.mark.parametrize("value", ["0", "-1", "true", '"600"', "inf", "nan", "9" * 400, "-" + "9" * 400])
    def test_invalid_value_in_defaults_is_rejected(self, tmp_path, value):
        config = MINIMAL.replace("[scenarios.default]", f"[defaults]\ntimeout_seconds = {value}\n\n[scenarios.default]")
        with pytest.raises(ConfigError, match=r"\[defaults\] timeout_seconds"):
            load_experiment(write_toml(tmp_path, config))

    @pytest.mark.parametrize("value", ["0", "-1", "true", '"600"', "inf", "nan", "9" * 400, "-" + "9" * 400])
    def test_invalid_value_in_scenario_is_rejected(self, tmp_path, value):
        config = MINIMAL.replace("[scenarios.default]", f"[scenarios.default]\ntimeout_seconds = {value}")
        with pytest.raises(ConfigError, match="Scenario 'default' timeout_seconds"):
            load_experiment(write_toml(tmp_path, config))


# ---------------------------------------------------------------------------
# Valid configurations
# ---------------------------------------------------------------------------


class TestLoadExperimentValid:
    def test_minimal_loads(self, tmp_path):
        config = load_experiment(write_toml(tmp_path, MINIMAL))
        assert config.project == "test-project"
        assert len(config.models) == 1
        assert len(config.scenarios) == 1
        assert len(config.tasks) == 1

    def test_dataset_name_defaults_to_project(self, tmp_path):
        config = load_experiment(write_toml(tmp_path, MINIMAL))
        assert config.dataset_name == "test-project"

    def test_explicit_dataset_name(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        dataset_name = "my-dataset"

        [scenarios.s1]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        assert config.dataset_name == "my-dataset"

    def test_defaults_applied_to_scenario(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [defaults]
        max_turns = 32
        effort = "low"

        [scenarios.s1]
        description = "scenario"

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        scenario = config.scenarios[0]
        assert scenario.max_turns == 32
        assert scenario.effort == "low"

    def test_scenario_overrides_defaults(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [defaults]
        max_turns = 32
        effort = "low"

        [scenarios.s1]
        max_turns = 64
        effort = "high"

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        assert config.scenarios[0].max_turns == 64
        assert config.scenarios[0].effort == "high"

    def test_mcp_http_server_parsed(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [mcp_servers.apm]
        url = "http://localhost:8000/mcp"
        headers = { source = "evals" }
        tool_names = ["search_apm"]

        [scenarios.s1]
        mcp_servers = ["apm"]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        server = config.scenarios[0].mcp_servers[0]
        assert server.name == "apm"
        assert server.type == "http"
        assert server.url == "http://localhost:8000/mcp"
        assert server.headers == {"source": "evals"}
        assert server.tool_names == ("search_apm",)
        assert not server.is_managed

    def test_mcp_stdio_server_parsed(self, tmp_path):
        toml = """
        project = "p"
        models = ["openai/gpt-4o"]

        [mcp_servers.tools]
        command = "python"
        args = ["-m", "my_server"]
        env = { FOO = "bar" }
        tool_names = ["do_thing"]

        [scenarios.local]
        mcp_servers = ["tools"]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        server = config.scenarios[0].mcp_servers[0]
        assert server.type == "stdio"
        assert server.command == "python"
        assert server.args == ("-m", "my_server")
        assert server.env == {"FOO": "bar"}
        assert server.tool_names == ("do_thing",)
        assert not server.is_managed

    def test_multiple_models(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307", "openai/gpt-4o"]

        [scenarios.s1]
        description = "s"

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        assert len(config.models) == 2
        assert "anthropic/claude-3-haiku-20240307" in config.models
        assert "openai/gpt-4o" in config.models

    def test_task_with_context(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [scenarios.s1]

        [tasks.t1]
        prompt = "What is X?"
        context = "Context goes here"
        criteria = ["c1", "c2"]
        latency_threshold_ms = 5000
        """
        config = load_experiment(write_toml(tmp_path, toml))
        task = config.tasks[0]
        assert task.id == "t1"  # id comes from the [tasks.<id>] table key
        assert task.context == "Context goes here"
        assert task.criteria == ("c1", "c2")
        assert task.latency_threshold_ms == 5000

    def test_scenario_with_skills_and_tools(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [skills]
        apm = "./skills/apm"

        [scenarios.s1]
        skills = ["apm"]
        allowed_builtin_tools = ["Read", "Grep"]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        scenario = config.scenarios[0]
        assert scenario.skills == (str((tmp_path / "skills" / "apm").resolve()),)
        assert scenario.allowed_builtin_tools == ("Read", "Grep")

    def test_shared_registry_referenced_by_multiple_scenarios(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [skills]
        apm = "./skills/apm"

        [mcp_servers.apm]
        url = "http://localhost:8000/mcp"
        tool_names = ["search_apm"]

        [scenarios.a]
        mcp_servers = ["apm"]
        skills = ["apm"]

        [scenarios.b]
        mcp_servers = ["apm"]
        skills = ["apm"]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        a, b = config.scenarios
        assert a.mcp_servers[0].name == "apm"
        assert b.mcp_servers[0].name == "apm"
        apm_dir = str((tmp_path / "skills" / "apm").resolve())
        assert a.skills == (apm_dir,) == b.skills

    def test_allowed_builtin_tools_unset_is_none(self, tmp_path):
        config = load_experiment(write_toml(tmp_path, MINIMAL))
        # Omitted -> None sentinel meaning "all built-in tools allowed".
        assert config.scenarios[0].allowed_builtin_tools is None

    def test_allowed_builtin_tools_empty_list_is_empty_tuple(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [scenarios.s1]
        allowed_builtin_tools = []

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        # Explicit empty list -> no built-in tools (distinct from unset).
        assert config.scenarios[0].allowed_builtin_tools == ()

    def test_defaults_apply_extended_fields(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [skills]
        apm = "./skills/apm"

        [mcp_servers.apm]
        url = "http://localhost:8000/mcp"

        [defaults]
        system_prompt = "base prompt"
        skills = ["apm"]
        allowed_builtin_tools = ["Read"]
        mcp_servers = ["apm"]

        [scenarios.inherits]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        s = config.scenarios[0]
        assert s.system_prompt == "base prompt"
        assert s.skills == (str((tmp_path / "skills" / "apm").resolve()),)
        assert s.allowed_builtin_tools == ("Read",)
        assert s.mcp_servers[0].name == "apm"

    def test_scenario_replaces_defaults_entirely(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [skills]
        apm = "./skills/apm"
        k8s = "./skills/k8s"

        [defaults]
        skills = ["apm"]

        [scenarios.override]
        skills = ["k8s"]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        # Scenario value wins entirely; no union with defaults.
        assert config.scenarios[0].skills == (str((tmp_path / "skills" / "k8s").resolve()),)

    def test_skill_paths_resolved_relative_to_config_dir(self, tmp_path, monkeypatch):
        """A relative [skills] path resolves against the config dir, not the CWD."""
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]

        [skills]
        apm = "./skills/apm"

        [scenarios.s1]
        skills = ["apm"]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config_file = write_toml(tmp_path, toml)
        # Run the loader from an unrelated CWD to prove resolution is config-relative.
        other_cwd = tmp_path / "elsewhere"
        other_cwd.mkdir()
        monkeypatch.chdir(other_cwd)
        config = load_experiment(config_file)
        assert config.scenarios[0].skills == (str((tmp_path / "skills" / "apm").resolve()),)
        assert config.config_dir == tmp_path.resolve()


# ---------------------------------------------------------------------------
# workdir
# ---------------------------------------------------------------------------


def _init_git_repo(path: Path) -> None:
    """Initialize a throwaway local git repo (offline; harness mechanism)."""
    import os
    import subprocess

    path.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, env=env)


class TestWorkdir:
    def test_repo_self_resolves_in_git_repo(self, tmp_path):
        _init_git_repo(tmp_path)
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        repo = "self"
        ref = "main"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        wd = config.scenarios[0].workdir
        assert wd is not None
        assert wd.repo == "self"
        assert wd.ref == "main"
        assert wd.steps == ()

    def test_repo_self_outside_git_repo_errors(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        repo = "self"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        # tmp_path is not a git repo (and pytest tmp dirs are outside this repo).
        with pytest.raises(ConfigError, match="not inside a git repository"):
            load_experiment(write_toml(tmp_path, toml))

    def test_repo_url_kept_verbatim(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        repo = "https://github.com/example/repo.git"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        workdir = config.scenarios[0].workdir
        assert workdir is not None
        assert workdir.repo == "https://github.com/example/repo.git"

    def test_repo_local_path_resolved_against_config_dir(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        repo = "./fixture-repo"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        workdir = config.scenarios[0].workdir
        assert workdir is not None
        assert workdir.repo == str((tmp_path / "fixture-repo").resolve())

    def test_no_repo_starts_empty(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "write"
        path = "main.py"
        content = "print('hi')\\n"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        wd = config.scenarios[0].workdir
        assert wd is not None
        assert wd.repo is None
        assert len(wd.steps) == 1

    def test_all_step_types_parsed(self, tmp_path):
        _init_git_repo(tmp_path)
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        repo = "self"
        ref = "v2.3.0"
        [[scenarios.s1.workdir.steps]]
        op = "restore"
        from = "v2.2.0"
        paths = ["src/api/**", "README.md"]
        [[scenarios.s1.workdir.steps]]
        op = "remove"
        paths = ["secrets/**"]
        [[scenarios.s1.workdir.steps]]
        op = "write"
        path = "NOTES.md"
        content = "evaluate"
        [[scenarios.s1.workdir.steps]]
        op = "write"
        path = "fixtures/input.json"
        source = "./fixtures/input.json"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        from airedale.config.experiment import RemoveStep, RestoreStep, WriteStep

        config = load_experiment(write_toml(tmp_path, toml))
        workdir = config.scenarios[0].workdir
        assert workdir is not None
        steps = workdir.steps
        assert isinstance(steps[0], RestoreStep)
        assert steps[0].from_ref == "v2.2.0"
        assert steps[0].paths == ("src/api/**", "README.md")
        assert isinstance(steps[1], RemoveStep)
        assert steps[1].paths == ("secrets/**",)
        assert isinstance(steps[2], WriteStep)
        assert steps[2].content == "evaluate"
        assert steps[2].source_path is None
        assert isinstance(steps[3], WriteStep)
        assert steps[3].content is None
        assert steps[3].source_path == str((tmp_path / "fixtures" / "input.json").resolve())

    def test_workdir_defaultable_and_override_entirely(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [defaults.workdir]
        repo = "https://github.com/example/base.git"
        [scenarios.inherits]
        [scenarios.override.workdir]
        repo = "https://github.com/example/other.git"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        by_name = {s.name: s for s in config.scenarios}
        inherited, overridden = by_name["inherits"].workdir, by_name["override"].workdir
        assert inherited is not None
        assert overridden is not None
        assert inherited.repo == "https://github.com/example/base.git"
        assert overridden.repo == "https://github.com/example/other.git"

    def test_restore_without_repo_errors(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "restore"
        from = "main"
        paths = ["x"]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="no 'repo' to restore from"):
            load_experiment(write_toml(tmp_path, toml))

    def test_write_path_absolute_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "write"
        path = "/etc/passwd"
        content = "x"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="absolute"):
            load_experiment(write_toml(tmp_path, toml))

    def test_write_path_dotdot_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "write"
        path = "../escape.txt"
        content = "x"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="escape"):
            load_experiment(write_toml(tmp_path, toml))

    def test_write_both_content_and_source_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "write"
        path = "f.txt"
        content = "x"
        source = "./f.txt"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="exactly one of 'content' or 'source'"):
            load_experiment(write_toml(tmp_path, toml))

    def test_write_neither_content_nor_source_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "write"
        path = "f.txt"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="exactly one of 'content' or 'source'"):
            load_experiment(write_toml(tmp_path, toml))

    def test_unknown_op_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "frobnicate"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="unknown op"):
            load_experiment(write_toml(tmp_path, toml))

    def test_unknown_step_key_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        [[scenarios.s1.workdir.steps]]
        op = "remove"
        paths = ["x"]
        bogus = 1
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="unknown keys"):
            load_experiment(write_toml(tmp_path, toml))

    def test_unknown_workdir_key_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.workdir]
        bogus = "x"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="workdir has unknown keys"):
            load_experiment(write_toml(tmp_path, toml))


# ---------------------------------------------------------------------------
# Error cases
# ---------------------------------------------------------------------------


class TestLoadExperimentErrors:
    def test_unknown_top_level_key(self, tmp_path):
        # extra_key must appear BEFORE [tasks.<id>] to land at the top level in TOML
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        extra_key = "boom"

        [scenarios.s1]

        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="Unknown top-level keys"):
            load_experiment(write_toml(tmp_path, toml))

    def test_missing_project(self, tmp_path):
        toml = """
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="project"):
            load_experiment(write_toml(tmp_path, toml))

    def test_missing_models(self, tmp_path):
        toml = """
        project = "p"
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="models"):
            load_experiment(write_toml(tmp_path, toml))

    def test_missing_scenarios(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="scenarios"):
            load_experiment(write_toml(tmp_path, toml))

    def test_missing_tasks(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        """
        with pytest.raises(ConfigError, match="tasks"):
            load_experiment(write_toml(tmp_path, toml))

    def test_bad_model_string_no_slash(self, tmp_path):
        toml = """
        project = "p"
        models = ["gpt-4"]
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="Invalid model"):
            load_experiment(write_toml(tmp_path, toml))

    def test_unknown_provider(self, tmp_path):
        toml = """
        project = "p"
        models = ["gemini/pro"]
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="Invalid model"):
            load_experiment(write_toml(tmp_path, toml))

    def test_mcp_server_managed_localhost_url_valid(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [mcp_servers.managed]
        url = "http://localhost:8000/mcp"
        command = "my-server"
        args = ["--port", "8000"]
        [scenarios.s1]
        mcp_servers = ["managed"]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        server = config.scenarios[0].mcp_servers[0]
        assert server.type == "http"
        assert server.is_managed
        assert server.command == "my-server"
        assert server.args == ("--port", "8000")

    def test_mcp_server_managed_non_localhost_url_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [mcp_servers.bad]
        url = "http://example.com:8000/mcp"
        command = "my-server"
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="not localhost"):
            load_experiment(write_toml(tmp_path, toml))

    def test_mcp_server_managed_loopback_ipv4_valid(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [mcp_servers.managed]
        url = "http://127.0.0.5:8000/mcp"
        command = "my-server"
        [scenarios.s1]
        mcp_servers = ["managed"]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        assert config.scenarios[0].mcp_servers[0].is_managed

    def test_mcp_server_managed_loopback_ipv6_valid(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [mcp_servers.managed]
        url = "http://[::1]:8000/mcp"
        command = "my-server"
        [scenarios.s1]
        mcp_servers = ["managed"]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        config = load_experiment(write_toml(tmp_path, toml))
        assert config.scenarios[0].mcp_servers[0].is_managed

    def test_mcp_server_neither_url_nor_command(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [mcp_servers.bad]
        tool_names = ["tool"]
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="must define 'url'"):
            load_experiment(write_toml(tmp_path, toml))

    def test_mcp_server_unsupported_type_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [mcp_servers.bad]
        type = "sse"
        url = "http://localhost:8000/mcp"
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="unsupported type") as error:
            load_experiment(write_toml(tmp_path, toml))
        assert "sse" not in str(error.value)  # The value of the type is not echoed.
        assert "'bad'" in str(error.value)

    def test_task_empty_criteria(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = []
        """
        with pytest.raises(ConfigError, match="criterion"):
            load_experiment(write_toml(tmp_path, toml))

    def test_file_not_found(self, tmp_path):
        with pytest.raises(ConfigError, match="not found"):
            load_experiment(tmp_path / "nonexistent.toml")

    def test_scenario_references_unknown_mcp_server(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        mcp_servers = ["missing"]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="unknown MCP server 'missing'"):
            load_experiment(write_toml(tmp_path, toml))

    def test_scenario_references_unknown_skill(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        skills = ["./skills/apm"]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="unknown skill"):
            load_experiment(write_toml(tmp_path, toml))

    def test_inline_mcp_server_table_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1.mcp_servers.apm]
        url = "http://localhost:8000/mcp"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="not an inline table"):
            load_experiment(write_toml(tmp_path, toml))

    def test_unknown_scenario_key_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        bogus = "x"
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="unknown keys"):
            load_experiment(write_toml(tmp_path, toml))

    def test_unknown_defaults_key_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [defaults]
        bogus = "x"
        [scenarios.s1]
        [tasks.t1]
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="Unknown \\[defaults\\] keys"):
            load_experiment(write_toml(tmp_path, toml))

    def test_tasks_array_of_tables_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        [[tasks]]
        id = "t1"
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="must be a table keyed by id"):
            load_experiment(write_toml(tmp_path, toml))

    def test_duplicate_task_id_rejected(self, tmp_path):
        # TOML forbids duplicate keys, so a repeated [tasks.<id>] is a parse error.
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        [tasks.dup]
        prompt = "a"
        criteria = ["c"]
        [tasks.dup]
        prompt = "b"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="Invalid TOML"):
            load_experiment(write_toml(tmp_path, toml))

    def test_unknown_task_key_rejected(self, tmp_path):
        # An in-body `id` is now an unknown key (the id comes from the table key).
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        [tasks.t1]
        id = "t1"
        prompt = "p"
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="unknown keys"):
            load_experiment(write_toml(tmp_path, toml))

    def test_task_missing_prompt_rejected(self, tmp_path):
        toml = """
        project = "p"
        models = ["anthropic/claude-3-haiku-20240307"]
        [scenarios.s1]
        [tasks.t1]
        criteria = ["c"]
        """
        with pytest.raises(ConfigError, match="missing required 'prompt'"):
            load_experiment(write_toml(tmp_path, toml))


# ---------------------------------------------------------------------------
# harness selection
# ---------------------------------------------------------------------------


class TestHarness:
    def test_default_is_native(self, tmp_path):
        config = load_experiment(write_toml(tmp_path, MINIMAL))
        assert config.scenarios[0].harness == "native"

    def test_scenario_sets_pi(self, tmp_path):
        content = MINIMAL.replace('description = "Default scenario"', 'description = "x"\nharness = "pi"')
        config = load_experiment(write_toml(tmp_path, content))
        assert config.scenarios[0].harness == "pi"

    def test_defaults_harness_and_scenario_override(self, tmp_path):
        content = (
            MINIMAL.replace("[scenarios.default]", '[defaults]\nharness = "pi"\n\n[scenarios.default]')
            + '\n[scenarios.native]\nharness = "native"\n'
        )
        config = load_experiment(write_toml(tmp_path, content))
        by_name = {scenario.name: scenario.harness for scenario in config.scenarios}
        assert by_name == {"default": "pi", "native": "native"}

    def test_unknown_harness_rejected(self, tmp_path):
        content = MINIMAL.replace('description = "Default scenario"', 'harness = "opencode"')
        with pytest.raises(ConfigError, match="unknown harness 'opencode'"):
            load_experiment(write_toml(tmp_path, content))


# ---------------------------------------------------------------------------
# Codex sandbox
# ---------------------------------------------------------------------------


def _with_defaults(defaults: str, scenario: str = "") -> str:
    return MINIMAL.replace("[scenarios.default]", f"[defaults]\n{defaults}\n\n[scenarios.default]\n{scenario}")


def _with_scenario(scenario: str) -> str:
    return MINIMAL.replace("[scenarios.default]", f"[scenarios.default]\n{scenario}")


class TestCodexSandbox:
    def test_default_is_read_only_without_network(self, tmp_path):
        scenario = load_experiment(write_toml(tmp_path, MINIMAL)).scenarios[0]
        assert scenario.codex_sandbox == "read-only"
        assert scenario.codex_network_access is False

    @pytest.mark.parametrize("sandbox", ["read-only", "workspace-write", "danger-full-access"])
    def test_scenario_value_accepted(self, tmp_path, sandbox):
        scenario = load_experiment(write_toml(tmp_path, _with_scenario(f'codex_sandbox = "{sandbox}"'))).scenarios[0]
        assert scenario.codex_sandbox == sandbox

    def test_workspace_write_with_network(self, tmp_path):
        content = _with_scenario('codex_sandbox = "workspace-write"\ncodex_network_access = true')
        scenario = load_experiment(write_toml(tmp_path, content)).scenarios[0]
        assert (scenario.codex_sandbox, scenario.codex_network_access) == ("workspace-write", True)

    def test_defaults_apply(self, tmp_path):
        content = _with_defaults('codex_sandbox = "workspace-write"\ncodex_network_access = true')
        scenario = load_experiment(write_toml(tmp_path, content)).scenarios[0]
        assert (scenario.codex_sandbox, scenario.codex_network_access) == ("workspace-write", True)

    def test_scenario_overrides_each_default(self, tmp_path):
        content = _with_defaults(
            'codex_sandbox = "workspace-write"\ncodex_network_access = true', "codex_network_access = false"
        )
        scenario = load_experiment(write_toml(tmp_path, content)).scenarios[0]
        assert (scenario.codex_sandbox, scenario.codex_network_access) == ("workspace-write", False)

    def test_sandbox_and_environment_defaults_apply_together(self, tmp_path):
        content = _with_defaults(
            'codex_sandbox = "workspace-write"\ncodex_network_access = true\n'
            'env = { deny = ["AWS_*"], set = { TZ = "UTC" } }'
        )
        scenario = load_experiment(write_toml(tmp_path, content)).scenarios[0]
        assert (scenario.codex_sandbox, scenario.codex_network_access) == ("workspace-write", True)
        assert scenario.env.deny == ("AWS_*",)
        assert scenario.env.set == {"TZ": "UTC"}

    @pytest.mark.parametrize("value", ['"full-access"', '"workspace_write"', '"READ-ONLY"', '""', "1", "true"])
    def test_invalid_sandbox_in_scenario_rejected(self, tmp_path, value):
        with pytest.raises(ConfigError, match="Scenario 'default' codex_sandbox must be one of"):
            load_experiment(write_toml(tmp_path, _with_scenario(f"codex_sandbox = {value}")))

    @pytest.mark.parametrize("value", ['"full-access"', "1"])
    def test_invalid_sandbox_in_defaults_rejected(self, tmp_path, value):
        with pytest.raises(ConfigError, match=r"\[defaults\] codex_sandbox must be one of"):
            load_experiment(write_toml(tmp_path, _with_defaults(f"codex_sandbox = {value}")))

    @pytest.mark.parametrize("value", ['"true"', "1", "0"])
    def test_invalid_network_access_in_scenario_rejected(self, tmp_path, value):
        content = _with_scenario(f'codex_sandbox = "workspace-write"\ncodex_network_access = {value}')
        with pytest.raises(ConfigError, match="Scenario 'default' codex_network_access must be true or false"):
            load_experiment(write_toml(tmp_path, content))

    def test_invalid_network_access_in_defaults_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match=r"\[defaults\] codex_network_access must be true or false"):
            load_experiment(write_toml(tmp_path, _with_defaults('codex_network_access = "yes"')))

    @pytest.mark.parametrize("sandbox", [None, "read-only", "danger-full-access"])
    def test_network_access_needs_workspace_write(self, tmp_path, sandbox):
        lines = "codex_network_access = true" + ("" if sandbox is None else f'\ncodex_sandbox = "{sandbox}"')
        with pytest.raises(ConfigError, match='requires codex_sandbox = "workspace-write"'):
            load_experiment(write_toml(tmp_path, _with_scenario(lines)))

    def test_network_default_with_scenario_sandbox_override_rejected(self, tmp_path):
        content = _with_defaults(
            'codex_sandbox = "workspace-write"\ncodex_network_access = true', 'codex_sandbox = "read-only"'
        )
        with pytest.raises(ConfigError, match="Scenario 'default' sets codex_network_access = true"):
            load_experiment(write_toml(tmp_path, content))

    @pytest.mark.parametrize("sandbox", ["read-only", "workspace-write", "danger-full-access"])
    def test_network_access_false_accepted_with_any_sandbox(self, tmp_path, sandbox):
        content = _with_scenario(f'codex_sandbox = "{sandbox}"\ncodex_network_access = false')
        assert load_experiment(write_toml(tmp_path, content)).scenarios[0].codex_network_access is False


class TestCodexKeepSession:
    def test_keep_session_is_off_by_default(self, tmp_path):
        assert load_experiment(write_toml(tmp_path, MINIMAL)).scenarios[0].codex_keep_session is False

    @pytest.mark.parametrize(("value", "expected"), [("true", True), ("false", False)])
    def test_keep_session_scenario_value(self, tmp_path, value, expected):
        content = _with_scenario(f"codex_keep_session = {value}")
        assert load_experiment(write_toml(tmp_path, content)).scenarios[0].codex_keep_session is expected

    def test_keep_session_default_applies(self, tmp_path):
        content = _with_defaults("codex_keep_session = true")
        assert load_experiment(write_toml(tmp_path, content)).scenarios[0].codex_keep_session is True

    def test_scenario_overrides_keep_session_default(self, tmp_path):
        content = _with_defaults("codex_keep_session = true", "codex_keep_session = false")
        assert load_experiment(write_toml(tmp_path, content)).scenarios[0].codex_keep_session is False

    @pytest.mark.parametrize("value", ['"true"', "1", "0"])
    def test_invalid_keep_session_in_scenario_rejected(self, tmp_path, value):
        with pytest.raises(ConfigError, match="Scenario 'default' codex_keep_session must be true or false"):
            load_experiment(write_toml(tmp_path, _with_scenario(f"codex_keep_session = {value}")))

    def test_invalid_keep_session_in_defaults_rejected(self, tmp_path):
        # The scenario value replaces the default, so only the check of [defaults] sees the wrong value.
        content = _with_defaults('codex_keep_session = "yes"', "codex_keep_session = true")
        with pytest.raises(ConfigError, match=r"\[defaults\] codex_keep_session must be true or false"):
            load_experiment(write_toml(tmp_path, content))


class TestTaskEvaluators:
    def test_example_loads_evaluator_labels(self):
        from pathlib import Path

        task = load_experiment(Path(__file__).resolve().parents[1] / "examples" / "experiment.toml").tasks[0]
        assert [entry.name for entry in task.evaluators] == ["json_match", "tool_calls"]

    def test_no_entries_keeps_task(self, tmp_path):
        from airedale.config.experiment import TaskConfig

        task = load_experiment(write_toml(tmp_path, MINIMAL)).tasks[0]
        assert task == TaskConfig(id="task1", prompt="What is X?", criteria=("Defines X correctly",))

    @pytest.mark.parametrize("criteria", ["", "criteria = []", "criteria = false"])
    def test_no_evaluators_keeps_empty_criteria_error(self, tmp_path, criteria):
        content = MINIMAL.replace('criteria = ["Defines X correctly"]', criteria)
        with pytest.raises(ConfigError) as exc:
            load_experiment(write_toml(tmp_path, content))
        assert str(exc.value) == "Task 'task1' must have at least one criterion"

    @pytest.mark.parametrize("criteria", ["false", "1", '"text"', "[1]"])
    def test_invalid_criteria_with_evaluator(self, tmp_path, criteria):
        content = MINIMAL.replace('criteria = ["Defines X correctly"]', f"criteria = {criteria}")
        content += '\nevaluators = [{type = "regex", pattern = "x"}]\n'
        with pytest.raises(ConfigError, match="criteria must be a list of strings"):
            load_experiment(write_toml(tmp_path, content))

    def test_criteria_free_with_regex(self, tmp_path):
        content = MINIMAL.replace(
            'criteria = ["Defines X correctly"]', 'evaluators = [{type = "regex", pattern = "ok"}]'
        )
        task = load_experiment(write_toml(tmp_path, content)).tasks[0]
        assert task.criteria == ()
        assert task.evaluators[0].to_safe_dict() == {
            "type": "regex",
            "name": "regex",
            "pass_threshold": 1.0,
            "report_only": False,
            "pattern": "ok",
        }

    def test_defaults_inherited_and_replaced(self, tmp_path):
        content = MINIMAL.replace(
            "[scenarios.default]", '[defaults]\nevaluators = [{type = "latency"}]\n\n[scenarios.default]'
        )
        content = content.replace(
            'criteria = ["Defines X correctly"]', 'criteria = ["Defines X correctly"]\nlatency_threshold_ms = 100'
        )
        task = load_experiment(write_toml(tmp_path, content)).tasks[0]
        assert task.evaluators[0].to_safe_dict()["max_ms"] == 100
        task = load_experiment(write_toml(tmp_path, content + "\nevaluators = []\n")).tasks[0]
        assert task.evaluators == ()
        task = load_experiment(
            write_toml(tmp_path, content + '\nevaluators = [{type = "regex", pattern = "x"}]\n')
        ).tasks[0]
        assert [entry.name for entry in task.evaluators] == ["regex"]

    @pytest.mark.parametrize(
        "entry, message",
        [
            ('{type = "command"}', "run"),
            ('{type = "python"}', "file"),
            ('{type = "command", run = "cmd"}', "run"),
            ('{type = "command", run = []}', "run"),
            ('{type = "command", run = [""]}', "run"),
            ('{type = "command", run = ["\\u0000"]}', "run"),
            ('{type = "command", run = [1]}', "run"),
            ('{type = "command", run = ["x"], timeout_seconds = 0}', "timeout_seconds"),
            ('{type = "command", run = ["x"], timeout_seconds = -1}', "timeout_seconds"),
            ('{type = "command", run = ["x"], timeout_seconds = 3601}', "timeout_seconds"),
            ('{type = "command", run = ["x"], timeout_seconds = true}', "timeout_seconds"),
            ('{type = "command", run = ["x"], timeout_seconds = nan}', "timeout_seconds"),
            ('{type = "command", run = ["x"], timeout_seconds = "10"}', "timeout_seconds"),
            ('{type = "command", run = ["x"], output_tail_bytes = -1}', "output_tail_bytes"),
            ('{type = "command", run = ["x"], output_tail_bytes = 16385}', "output_tail_bytes"),
            ('{type = "command", run = ["x"], output_tail_bytes = 1.5}', "output_tail_bytes"),
            ('{type = "command", run = ["x"], output_tail_bytes = true}', "output_tail_bytes"),
            ('{type = "command", run = ["x"], extra = true}', "unknown keys"),
            ('{type = "unknown"}', "unknown evaluator type"),
            ('{type = "regex", pattern = "x", extra = true}', "unknown keys"),
            ('{type = "regex", pattern = "["}', "pattern"),
            ('{type = "regex", pattern = "a{99999999999999999999}"}', "pattern"),
            ('{type = "regex", name = "bad.name", pattern = "x"}', "name"),
            ('{type = "regex", name = "rubric_score", pattern = "x"}', "name"),
            ('{type = "regex", pattern = "x", pass_threshold = 1.1}', "pass_threshold"),
            ('{type = "regex", pattern = "x", report_only = 1}', "report_only"),
            ('{type = "json_match", expected = {}}', "expected"),
            ('{type = "json_match", expected = 2026-01-01}', "expected"),
            ('{type = "json_match", expected = inf}', "expected"),
            ('{type = "json_match", expected = nan}', "expected"),
            ('{type = "json_match", expected = 1, mode = "bad"}', "mode"),
            ('{type = "tool_calls", forbid = []}', "forbid"),
            ('{type = "tool_calls", require = ["a*b"]}', "require"),
            ('{type = "tool_calls", forbid = ["tool.file_write"]}', "not a canonical tool name"),
            ('{type = "tool_calls", require = ["tool.x*"]}', "not a canonical tool name"),
            ('{type = "latency"}', "max_ms"),
            ('{type = "latency", max_ms = true}', "max_ms"),
        ],
    )
    def test_invalid_entry(self, tmp_path, entry, message):
        content = MINIMAL + f"\nevaluators = [{entry}]\n"
        with pytest.raises(ConfigError, match=message) as exc:
            load_experiment(write_toml(tmp_path, content))
        assert "Task 'task1' evaluator 1" in str(exc.value)

    def test_canonical_tool_rule_error_text(self, tmp_path):
        content = MINIMAL + '\nevaluators = [{type = "tool_calls", forbid = ["tool.file_write"]}]\n'
        with pytest.raises(ConfigError) as exc:
            load_experiment(write_toml(tmp_path, content))
        assert str(exc.value) == (
            "Task 'task1' evaluator 1 ('tool_calls'): forbid entry 'tool.file_write' is not a canonical tool name "
            "(canonical names: tool.file_change, tool.file_read, tool.file_search, tool.shell, tool.subagent, tool.web)"
        )

    def test_tool_rules_accept_raw_and_canonical_names(self, tmp_path):
        content = MINIMAL + (
            '\nevaluators = [{type = "tool_calls", require = '
            '["tool.shell", "tool.*", "tool.file_*", "Write", "mcp__*", "t*", "*"]}]\n'
        )
        entry = load_experiment(write_toml(tmp_path, content)).tasks[0].evaluators[0]
        assert entry.to_safe_dict()["require"] == ["tool.shell", "tool.*", "tool.file_*", "Write", "mcp__*", "t*", "*"]

    def test_command_entry_defaults_and_safe_dict(self, tmp_path):
        entry = (
            load_experiment(
                write_toml(tmp_path, MINIMAL + '\nevaluators = [{type = "command", run = ["python", "-V"]}]')
            )
            .tasks[0]
            .evaluators[0]
        )
        assert entry.to_safe_dict() == {
            "type": "command",
            "name": "command",
            "pass_threshold": 1.0,
            "report_only": False,
            "run": ["python", "-V"],
            "timeout_seconds": 300.0,
            "output_tail_bytes": 0,
        }

    def test_python_entry_paths(self, tmp_path):
        from airedale.config.experiment import PythonEvaluatorConfig

        script = tmp_path / "check.py"
        script.touch()
        for file in ("check.py", script.as_posix()):
            entry = (
                load_experiment(
                    write_toml(
                        tmp_path, MINIMAL + f'\nevaluators = [{{type = "python", file = "{file}", function = "check"}}]'
                    )
                )
                .tasks[0]
                .evaluators[0]
            )
            assert isinstance(entry, PythonEvaluatorConfig)
            assert entry.path == script.resolve()
            assert entry.to_safe_dict()["file"] == file
            assert "path" not in entry.to_safe_dict()

    @pytest.mark.parametrize(
        "file,function,key",
        [
            ("", "check", "file"),
            ("missing.py", "check", "file"),
            ("check.txt", "check", "file"),
            ("directory.py", "check", "file"),
            ("check.py", "1x", "function"),
            ("check.py", "a.b", "function"),
            ("check.py", "class", "function"),
        ],
    )
    def test_invalid_python_entry(self, tmp_path, file, function, key):
        (tmp_path / "check.py").touch()
        (tmp_path / "check.txt").touch()
        (tmp_path / "directory.py").mkdir()
        content = MINIMAL + f'\nevaluators = [{{type = "python", file = "{file}", function = "{function}"}}]'
        with pytest.raises(ConfigError, match=key):
            load_experiment(write_toml(tmp_path, content))

    def test_python_defaults_checked(self, tmp_path):
        content = _with_defaults('evaluators = [{type = "python", file = "missing.py", function = "f"}]')
        with pytest.raises(ConfigError, match=r"\[defaults\].*file"):
            load_experiment(write_toml(tmp_path, content))

    def test_duplicate_and_report_only_refused(self, tmp_path):
        entry = '{type = "regex", pattern = "x"}'
        with pytest.raises(ConfigError, match="duplicate name"):
            load_experiment(write_toml(tmp_path, MINIMAL + f"\nevaluators = [{entry}, {entry}]\n"))
        content = MINIMAL.replace(
            'criteria = ["Defines X correctly"]', 'evaluators = [{type = "regex", pattern = "x", report_only = true}]'
        )
        with pytest.raises(ConfigError, match="scored evaluator"):
            load_experiment(write_toml(tmp_path, content))

    def test_all_types_and_labels(self, tmp_path):
        content = (
            MINIMAL
            + """
        evaluators = [
          {type = "regex", name = "r", pattern = "x", pass_threshold = 0.5},
          {type = "json_match", expected = {a = 1}, mode = "exact"},
          {type = "tool_calls", forbid = ["Write"], require = ["mcp.*"]},
          {type = "latency", max_ms = 30, report_only = true},
        ]
        """
        )
        task = load_experiment(write_toml(tmp_path, content)).tasks[0]
        assert [entry.name for entry in task.evaluators] == ["r", "json_match", "tool_calls", "latency"]
        assert task.evaluators[2].to_safe_dict()["require"] == ["mcp.*"]
