# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for airedale.cli — argument parser and main entry point."""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from airedale.cli import build_arg_parser, main


def write_experiment_toml(tmp_path: Path) -> Path:
    content = textwrap.dedent("""
    project = "test-project"
    models = ["anthropic/claude-3-haiku-20240307"]

    [scenarios.default]
    description = "Default scenario"

    [tasks.task1]
    prompt = "What is X?"
    criteria = ["Defines X correctly"]
    """)
    p = tmp_path / "experiment.toml"
    p.write_text(content)
    return p


def test_invalid_criteria_with_evaluator_exits_config_error(tmp_path, capsys):
    config = write_experiment_toml(tmp_path)
    content = config.read_text().replace('criteria = ["Defines X correctly"]', "criteria = false")
    config.write_text(content + '\nevaluators = [{type = "regex", pattern = "ok"}]\n')
    assert main([str(config), "--dry-run"]) == 2
    assert "criteria must be a list of strings" in capsys.readouterr().err


def test_oversized_regex_exits_config_error(tmp_path, capsys):
    config = write_experiment_toml(tmp_path)
    config.write_text(config.read_text() + '\nevaluators = [{type = "regex", pattern = "a{99999999999999999999}"}]\n')
    assert main([str(config), "--dry-run"]) == 2
    assert "Task 'task1' evaluator 1 ('regex'): pattern is not a valid regular expression" in capsys.readouterr().err


@pytest.mark.parametrize("two_labels", [False, True])
@pytest.mark.parametrize("fail", [False, True])
def test_cli_deterministic_gate(tmp_path, monkeypatch, capsys, ddtrace_experiment, two_labels, fail):
    from airedale import experiment as exp
    from airedale.types import HarnessResult

    class Managed:
        def __init__(self, specs):
            pass

        async def __aenter__(self):
            pass

        async def __aexit__(self, *args):
            pass

    class Runner:
        calls = 0

        async def run(self, **kwargs):
            self.calls += 1
            return HarnessResult(answer="no" if fail and self.calls == 2 else "ok")

    runner = Runner()
    ddtrace_experiment.use_cell_evaluators = True
    ddtrace_experiment.max_retries = 0
    monkeypatch.setattr(exp, "enable_llmobs", lambda *args, **kwargs: None)
    monkeypatch.setattr(exp.dataset_module, "get_or_create_dataset", lambda *args, **kwargs: ddtrace_experiment.dataset)
    monkeypatch.setattr(exp, "find_launcher", lambda: "launcher")
    monkeypatch.setattr(exp, "managed_servers", Managed)
    monkeypatch.setattr(exp, "create_runner", lambda *args, **kwargs: runner)
    checks = '{type = "regex", pattern = "ok"}'
    if two_labels:
        checks += ', {type = "tool_calls", forbid = ["Write"]}'
    config = tmp_path / "experiment.toml"
    config.write_text(
        'project = "p"\nmodels = ["anthropic/claude-3-haiku-20240307"]\nruns = 2\n'
        '[scenarios.s]\n[tasks.t]\nprompt = "Q"\n'
        f"evaluators = [{checks}]\n"
    )
    code = main([str(config), "--min-score", "0.8", "--no-progress"])
    stderr = capsys.readouterr().err
    assert code == (3 if fail else 0)
    if fail:
        line = next(line for line in stderr.splitlines() if line.startswith("score gate: FAIL"))
        assert "mean 0.50 < 0.80 (2 scored)" in line
        if two_labels:
            assert "below 0.80: regex in 1 of 2 runs" in line
            assert "tool_calls" not in line
        else:
            assert line == "score gate: FAIL anthropic/claude-3-haiku-20240307 / s / t: mean 0.50 < 0.80 (2 scored)"


def test_python_import_failure_exits_2_before_llmobs(tmp_path, monkeypatch, capsys):
    from airedale import experiment as exp

    path = tmp_path / "check.py"
    path.write_text("raise ValueError('private-marker')\n")
    config = write_experiment_toml(tmp_path)
    config.write_text(
        config.read_text() + '\nevaluators = [{type = "python", file = "check.py", function = "score"}]\n'
    )
    enable = Mock()
    monkeypatch.setattr(exp, "find_launcher", lambda: "launcher")
    monkeypatch.setattr(exp, "enable_llmobs", enable)
    assert main([str(config), "--no-progress"]) == 2
    assert "cannot load" in capsys.readouterr().err
    enable.assert_not_called()


def test_python_lazy_lookup_failure_exits_2_before_llmobs(tmp_path, monkeypatch, capsys):
    from airedale import experiment as exp

    path = tmp_path / "check.py"
    path.write_text("def __getattr__(name): raise RuntimeError('private-marker')\n")
    config = write_experiment_toml(tmp_path)
    config.write_text(
        config.read_text() + '\nevaluators = [{type = "python", file = "check.py", function = "score"}]\n'
    )
    enable = Mock()
    monkeypatch.setattr(exp, "find_launcher", lambda: "launcher")
    monkeypatch.setattr(exp, "enable_llmobs", enable)
    assert main([str(config), "--no-progress"]) == 2
    output = capsys.readouterr()
    assert "cannot load 'check.py' (RuntimeError at check.py:" in output.err
    assert "private-marker" not in output.err + output.out
    enable.assert_not_called()


def test_dry_run_does_not_import_python_file(tmp_path):
    path = tmp_path / "check.py"
    marker = tmp_path / "marker"
    path.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\ndef score(ctx): return True\n")
    config = write_experiment_toml(tmp_path)
    config.write_text(
        config.read_text() + '\nevaluators = [{type = "python", file = "check.py", function = "score"}]\n'
    )
    assert main([str(config), "--dry-run"]) == 0
    assert not marker.exists()


# ---------------------------------------------------------------------------
# build_arg_parser
# ---------------------------------------------------------------------------


class TestBuildArgParser:
    def setup_method(self):
        self.parser = build_arg_parser()

    def test_config_required(self):
        with pytest.raises(SystemExit):
            self.parser.parse_args([])

    def test_config_positional(self):
        args = self.parser.parse_args(["exp.toml"])
        assert args.config == "exp.toml"

    def test_gateway_config_optional(self):
        args = self.parser.parse_args(["e.toml"])
        assert args.gateway_config is None

    def test_gateway_config_path(self):
        args = self.parser.parse_args(["e.toml", "--gateway-config", "gw.toml"])
        assert args.gateway_config == "gw.toml"

    def test_model_filter(self):
        args = self.parser.parse_args(["e.toml", "--model", "anthropic/claude-3-haiku-20240307"])
        assert args.model == ["anthropic/claude-3-haiku-20240307"]

    def test_model_repeatable(self):
        args = self.parser.parse_args(
            [
                "e.toml",
                "--model",
                "anthropic/claude-3-haiku-20240307",
                "--model",
                "openai/gpt-4o",
            ]
        )
        assert len(args.model) == 2

    def test_scenario_filter(self):
        args = self.parser.parse_args(["e.toml", "--scenario", "default"])
        assert args.scenario == ["default"]

    def test_task_filter(self):
        args = self.parser.parse_args(["e.toml", "--task", "task1"])
        assert args.task == ["task1"]

    def test_runs_override(self):
        args = self.parser.parse_args(["e.toml", "--runs", "3"])
        assert args.runs == 3

    def test_judge_model_override(self):
        args = self.parser.parse_args(["e.toml", "--judge-model", "openai/gpt-4o"])
        assert args.judge_model == "openai/gpt-4o"

    def test_jobs_default(self):
        args = self.parser.parse_args(["e.toml"])
        assert args.jobs == 1

    def test_jobs_override(self):
        args = self.parser.parse_args(["e.toml", "--jobs", "4"])
        assert args.jobs == 4

    def test_run_timeout_flag(self):
        assert self.parser.parse_args(["e.toml", "--run-timeout", "30"]).run_timeout == 30.0

    def test_run_timeout_default_none(self):
        assert self.parser.parse_args(["e.toml"]).run_timeout is None

    @pytest.mark.parametrize("value", ["0", "-1", "abc", "inf", "nan"])
    def test_run_timeout_invalid_exits_2(self, value):
        with pytest.raises(SystemExit) as exc:
            self.parser.parse_args(["e.toml", "--run-timeout", value])
        assert exc.value.code == 2

    def test_fail_fast_flag(self):
        args = self.parser.parse_args(["e.toml", "--fail-fast"])
        assert args.fail_fast is True

    def test_fail_fast_default_false(self):
        args = self.parser.parse_args(["e.toml"])
        assert args.fail_fast is False

    def test_dry_run_flag(self):
        args = self.parser.parse_args(["e.toml", "--dry-run"])
        assert args.dry_run is True

    def test_dry_run_default_false(self):
        args = self.parser.parse_args(["e.toml"])
        assert args.dry_run is False

    def test_agentless_default_true(self):
        args = self.parser.parse_args(["e.toml"])
        assert args.agentless is True

    def test_no_agentless_flag(self):
        args = self.parser.parse_args(["e.toml", "--no-agentless"])
        assert args.agentless is False

    def test_no_progress_flag(self):
        args = self.parser.parse_args(["e.toml", "--no-progress"])
        assert args.no_progress is True


# ---------------------------------------------------------------------------
# main — dry-run and error paths
# ---------------------------------------------------------------------------


def test_main_passes_run_timeout(tmp_path, monkeypatch):
    captured = {}

    async def run(config, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("airedale.experiment.run_experiments", run)
    assert main([str(write_experiment_toml(tmp_path)), "--run-timeout", "30"]) == 0
    assert captured["run_timeout"] == 30.0


class TestMainDryRun:
    def test_cli_invalid_capture_exit_2(self, tmp_path):
        config = write_experiment_toml(tmp_path)
        config.write_text(
            config.read_text().replace("[scenarios.default]", "[scenarios.default]\nworkdir = { capture = 1 }")
        )
        assert main([str(config), "--dry-run"]) == 2

    def test_rejects_inherit_and_gateway_key_in_set(self, tmp_path, capsys):
        config = write_experiment_toml(tmp_path)
        original = config.read_text()
        config.write_text(
            original.replace("[scenarios.default]", '[defaults.env]\ninherit = "all"\n\n[scenarios.default]')
        )
        assert main([str(config), "--dry-run"]) == 2
        config.write_text(
            original.replace("[scenarios.default]", '[defaults.env.set]\nmy_key = "literal"\n\n[scenarios.default]')
        )
        gateway = tmp_path / "gateway.toml"
        gateway.write_text('[providers.anthropic]\nbase_url = "https://example.test"\napi_key_env = "MY_KEY"\n')
        assert main([str(config), "--gateway-config", str(gateway), "--dry-run"]) == 2
        error = capsys.readouterr().err
        assert "conflicts with a gateway key" in error
        assert "literal" not in error

    def test_dry_run_shows_timeout_tag(self, tmp_path, capsys):
        config = write_experiment_toml(tmp_path)
        config.write_text(
            config.read_text()
            .replace("[scenarios.default]", "[scenarios.default]\ntimeout_seconds = 600")
            .replace("[tasks.task1]", '[scenarios.unlimited]\ndescription = "No limit"\n\n[tasks.task1]')
        )
        assert main([str(config), "--dry-run"]) == 0
        lines = [line for line in capsys.readouterr().out.splitlines() if " | " in line]
        assert len(lines) == 2
        assert "[timeout=600s]" in next(line for line in lines if " | default" in line)
        assert "[timeout=" not in next(line for line in lines if " | unlimited" in line)

    def test_dry_run_cli_timeout_overrides(self, tmp_path, capsys):
        config = write_experiment_toml(tmp_path)
        config.write_text(
            config.read_text()
            .replace("[scenarios.default]", "[scenarios.default]\ntimeout_seconds = 600")
            .replace("[tasks.task1]", '[scenarios.unlimited]\ndescription = "No limit"\n\n[tasks.task1]')
        )
        assert main([str(config), "--dry-run", "--run-timeout", "5"]) == 0
        lines = [line for line in capsys.readouterr().out.splitlines() if " | " in line]
        assert len(lines) == 2
        assert all("[timeout=5s]" in line for line in lines)

    def test_dry_run_returns_zero(self, tmp_path, capsys):
        config = write_experiment_toml(tmp_path)
        exit_code = main([str(config), "--dry-run"])
        assert exit_code == 0

    def test_dry_run_prints_matrix(self, tmp_path, capsys):
        config = write_experiment_toml(tmp_path)
        main([str(config), "--dry-run"])
        out = capsys.readouterr().out
        assert "Matrix:" in out
        assert "task1" in out

    def test_dry_run_without_gateway(self, tmp_path, capsys):
        config = write_experiment_toml(tmp_path)
        exit_code = main([str(config), "--dry-run"])
        assert exit_code == 0

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_decisions_rejects_judge_model_override(self, tmp_path, capsys, monkeypatch, dry_run):
        config = write_experiment_toml(tmp_path)
        config.write_text('judge_type = "decisions"\n' + config.read_text())
        enable_llmobs = Mock()
        monkeypatch.setattr("airedale.experiment.enable_llmobs", enable_llmobs)
        dataset = Mock(side_effect=AssertionError("dataset creation must not run"))
        monkeypatch.setattr("airedale.experiment.dataset_module.get_or_create_dataset", dataset)
        args = [str(config), "--judge-model", "openai/gpt-4o"]
        if dry_run:
            args.append("--dry-run")

        assert main(args) == 2
        captured = capsys.readouterr()
        assert "--judge-model" in captured.err
        assert "decisions" in captured.err.lower()
        assert "Matrix:" not in captured.out
        enable_llmobs.assert_not_called()
        dataset.assert_not_called()

    @pytest.mark.parametrize("extra", ['judge_type = "decisions"\njudge_model = "openai/gpt-4o"\n', ""])
    def test_dry_run_accepts_compatible_judge_settings(self, tmp_path, extra):
        config = write_experiment_toml(tmp_path)
        config.write_text(extra + config.read_text())
        args = [str(config), "--dry-run"]
        if not extra:
            args.extend(["--judge-model", "openai/gpt-4o"])
        assert main(args) == 0

    def test_bad_config_returns_exit_2(self, tmp_path):
        bad_config = tmp_path / "bad.toml"
        bad_config.write_text('project = "p"\n')  # missing models/scenarios/tasks
        exit_code = main([str(bad_config), "--dry-run"])
        assert exit_code == 2

    def test_missing_config_file_returns_exit_2(self, tmp_path):
        exit_code = main([str(tmp_path / "nonexistent.toml"), "--dry-run"])
        assert exit_code == 2

    def test_invalid_toml_returns_exit_2(self, tmp_path):
        bad = tmp_path / "bad.toml"
        bad.write_text("this is not [ valid toml !!!")
        exit_code = main([str(bad), "--dry-run"])
        assert exit_code == 2

    def test_unsupported_codex_effort_returns_exit_2(self, tmp_path, capsys):
        config = write_experiment_toml(tmp_path)
        config.write_text(
            config.read_text()
            .replace("anthropic/claude-3-haiku-20240307", "openai/gpt-5.5")
            .replace("[scenarios.default]", '[scenarios.default]\neffort = "bogus"')
        )
        assert main([str(config), "--dry-run"]) == 2
        assert capsys.readouterr().err.startswith("error: Scenario 'default' cannot run with Codex")

    def _write_invalid_pi_config(self, tmp_path):
        config = write_experiment_toml(tmp_path)
        pi_scenario = '[scenarios.pi_bad]\nharness = "pi"\nallowed_builtin_tools = ["read,bash"]'
        config.write_text(config.read_text().replace("[scenarios.default]", pi_scenario))
        return config

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_invalid_pi_scenario_exits_2_but_not_on_dry_run(self, tmp_path, capsys, monkeypatch, dry_run):
        config = self._write_invalid_pi_config(tmp_path)
        enable_llmobs = Mock()
        monkeypatch.setattr("airedale.experiment.enable_llmobs", enable_llmobs)
        dataset = Mock(side_effect=AssertionError("dataset creation must not run"))
        monkeypatch.setattr("airedale.experiment.dataset_module.get_or_create_dataset", dataset)
        args = [str(config), "--no-progress"]
        if dry_run:
            args.append("--dry-run")

        exit_code = main(args)

        captured = capsys.readouterr()
        if dry_run:
            assert exit_code == 0
            assert "Matrix:" in captured.out
        else:
            assert exit_code == 2
            assert captured.err.startswith("error: Scenario 'pi_bad' cannot run with pi:")
        enable_llmobs.assert_not_called()
        dataset.assert_not_called()


class TestMinScoreParser:
    def test_default_is_none(self):
        assert build_arg_parser().parse_args(["e.toml"]).min_score is None

    @pytest.mark.parametrize("value", ["0", "0.8", "1"])
    def test_accepts_bounds(self, value):
        assert build_arg_parser().parse_args(["e.toml", "--min-score", value]).min_score == float(value)

    @pytest.mark.parametrize("value", ["-0.1", "1.1", "nan", "inf", "abc"])
    def test_rejects_values(self, value):
        with pytest.raises(SystemExit) as error:
            build_arg_parser().parse_args(["e.toml", "--min-score", value])
        assert error.value.code == 2


class TestMinScoreGate:
    @pytest.mark.parametrize(
        ("values", "expected_rows", "expected"),
        [
            ([0.9, 0.3], 2, 3),
            ([1.0, 0.6], 2, 0),
            ([0.8, 0.8, 0.8], 3, 0),
            ([0.9, None], 2, 3),
            ([0.9], 2, 3),
        ],
    )
    def test_scores(self, values, expected_rows, expected, tmp_path, monkeypatch, capsys):
        from airedale.experiment import ExperimentRunSummary

        rows = [{"evaluations": {"rubric_score": {"value": value}}} for value in values]
        summaries = [
            ExperimentRunSummary("exp", "url", "model", "scenario", "task", rows=rows, expected_rows=expected_rows)
        ]

        async def run(*args, **kwargs):
            return summaries

        monkeypatch.setattr("airedale.experiment.run_experiments", run)
        assert main([str(write_experiment_toml(tmp_path)), "--min-score", "0.8"]) == expected
        captured = capsys.readouterr()
        assert "exp: model / scenario / task -> url" in captured.out
        assert "score gate:" in captured.err

    def test_no_flag_keeps_exit_0(self, tmp_path, monkeypatch):
        async def run(*args, **kwargs):
            return []

        monkeypatch.setattr("airedale.experiment.run_experiments", run)
        assert main([str(write_experiment_toml(tmp_path))]) == 0

    def test_runtime_error_without_gate_exits_1(self, tmp_path, monkeypatch):
        async def run(*args, **kwargs):
            raise RuntimeError("failure")

        monkeypatch.setattr("airedale.experiment.run_experiments", run)
        assert main([str(write_experiment_toml(tmp_path))]) == 1

    @pytest.mark.parametrize(
        ("bad_row", "warning"),
        [
            ({"error": {"message": "task failed"}}, None),
            ({}, None),
            ({"evaluations": {"rubric_score": {"error": "judge failed"}}}, None),
            ({"evaluations": {"rubric_score": {"value": 2}}}, None),
            ({"evaluations": {"rubric_score": {"value": 0.9}}}, "unreadable"),
        ],
    )
    def test_error_or_warning_exits_3(self, bad_row, warning, tmp_path, monkeypatch):
        from airedale.experiment import ExperimentRunSummary

        async def run(*args, **kwargs):
            return [
                ExperimentRunSummary("e", "url", "m", "s", "t", rows=[bad_row], row_warning=warning, expected_rows=1)
            ]

        monkeypatch.setattr("airedale.experiment.run_experiments", run)
        assert main([str(write_experiment_toml(tmp_path)), "--min-score", "0.8"]) == 3

    def test_no_cell_fails(self, tmp_path, monkeypatch):
        async def run(*args, **kwargs):
            return []

        monkeypatch.setattr("airedale.experiment.run_experiments", run)
        assert main([str(write_experiment_toml(tmp_path)), "--min-score", "0.8"]) == 3

    def test_one_cell_below(self, tmp_path, monkeypatch):
        from airedale.experiment import ExperimentRunSummary

        async def run(*args, **kwargs):
            return [
                ExperimentRunSummary(
                    "a",
                    "url",
                    "m",
                    "s",
                    "t",
                    rows=[{"evaluations": {"rubric_score": {"value": score}}}],
                    expected_rows=1,
                )
                for score in (1.0, 0.2)
            ]

        monkeypatch.setattr("airedale.experiment.run_experiments", run)
        assert main([str(write_experiment_toml(tmp_path)), "--min-score", "0.8"]) == 3

    def test_dry_run_skips_the_gate(self, tmp_path):
        assert main([str(write_experiment_toml(tmp_path)), "--dry-run", "--min-score", "0.8"]) == 0

    @pytest.mark.parametrize("stage", ["llmobs", "dataset"])
    @pytest.mark.parametrize("raises", [False, True])
    def test_interrupt_during_synchronous_setup(self, stage, raises, tmp_path, monkeypatch, capsys):
        import signal

        calls = []
        previous = signal.getsignal(signal.SIGINT)

        def setup(name):
            calls.append(name)
            if name == stage:
                signal.raise_signal(signal.SIGINT)
                if raises:
                    raise RuntimeError("private setup marker")

        monkeypatch.setattr("airedale.experiment.enable_llmobs", lambda *args, **kwargs: setup("llmobs"))
        monkeypatch.setattr(
            "airedale.experiment.dataset_module.get_or_create_dataset", lambda *args, **kwargs: setup("dataset")
        )
        assert main([str(write_experiment_toml(tmp_path)), "--no-progress"]) == 130
        stderr = capsys.readouterr().err
        assert "private setup marker" not in stderr
        if raises:
            assert "RuntimeError" in stderr
        assert calls == (["llmobs"] if stage == "llmobs" else ["llmobs", "dataset"])
        assert signal.getsignal(signal.SIGINT) == previous

    @pytest.mark.parametrize("use_gate", [False, True])
    def test_interrupt_exits_130(self, use_gate, tmp_path, monkeypatch):
        from airedale.experiment import EvaluationInterrupted

        async def run(*args, **kwargs):
            raise EvaluationInterrupted

        monkeypatch.setattr("airedale.experiment.run_experiments", run)
        args = [str(write_experiment_toml(tmp_path))]
        if use_gate:
            args += ["--min-score", "0.8"]
        assert main(args) == 130
