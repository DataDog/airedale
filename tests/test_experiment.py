# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Tests for airedale.experiment — pure helper functions."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace

import pytest

from airedale import experiment as exp
from airedale.config import ConfigError
from airedale.config.experiment import ExperimentConfig, McpServerConfig, ScenarioConfig, TaskConfig
from airedale.experiment import _experiment_name, _managed_server_specs, _normalize_filter
from airedale.harness.codex import CODEX_EFFORTS
from airedale.types import ModelSpec

# ---------------------------------------------------------------------------
# _normalize_filter
# ---------------------------------------------------------------------------


def test_missing_launcher_fails_before_observability(monkeypatch):
    config = ExperimentConfig(
        project="p",
        models=("anthropic/claude-sonnet-4-6",),
        scenarios=(ScenarioConfig(name="s"),),
        tasks=(TaskConfig(id="t", prompt="p", criteria=("c",)),),
    )
    monkeypatch.setattr(exp, "find_launcher", lambda: None)
    monkeypatch.setattr(exp, "enable_llmobs", lambda *args, **kwargs: pytest.fail("observability started"))
    monkeypatch.setattr(exp, "create_runner", lambda *args, **kwargs: pytest.fail("runner started"))
    assert asyncio.run(exp.run_experiments(config, gateway=None, dry_run=True)) == []
    with pytest.raises(RuntimeError, match="agent environment launcher not found"):
        asyncio.run(exp.run_experiments(config, gateway=None))


def test_dry_run_evaluator_labels(capsys):
    from airedale.config.experiment import RegexEvaluatorConfig

    model = ModelSpec.parse("anthropic/claude-sonnet-4-6")
    scenario = ScenarioConfig(name="s")
    entry = RegexEvaluatorConfig(type="regex", name="regex", pattern="ok")
    tasks = [
        TaskConfig(id="judge", prompt="p", criteria=("c",)),
        TaskConfig(id="both", prompt="p", criteria=("c",), evaluators=(entry,)),
        TaskConfig(id="only", prompt="p", evaluators=(entry,)),
    ]
    exp._print_matrix([(model, scenario, task) for task in tasks])
    assert capsys.readouterr().out.splitlines() == [
        "Matrix: 3 cell(s)",
        "  anthropic/claude-sonnet-4-6 | s | judge",
        "  anthropic/claude-sonnet-4-6 | s | both [evaluators=rubric_score,regex]",
        "  anthropic/claude-sonnet-4-6 | s | only [evaluators=regex]",
    ]


def test_gateway_set_conflict_is_checked_on_dry_run():
    from airedale.config.experiment import EnvConfig
    from airedale.config.gateway import GatewayConfig, ProviderGatewayConfig

    config = ExperimentConfig(
        project="p",
        models=("anthropic/claude-sonnet-4-6",),
        scenarios=(ScenarioConfig(name="s", env=EnvConfig(set={"secret_key": "value"})),),
        tasks=(TaskConfig(id="t", prompt="p", criteria=("c",)),),
    )
    gateway = GatewayConfig(
        providers={"anthropic": ProviderGatewayConfig(provider="anthropic", api_key_env="SECRET_KEY")}
    )
    with pytest.raises(ConfigError, match="secret_key"):
        asyncio.run(exp.run_experiments(config, gateway=gateway, dry_run=True))


class TestNormalizeFilter:
    def test_none_returns_empty_set(self):
        assert _normalize_filter(None) == set()

    def test_empty_list_returns_empty_set(self):
        assert _normalize_filter([]) == set()

    def test_single_value(self):
        assert _normalize_filter(["alpha"]) == {"alpha"}

    def test_multiple_values(self):
        assert _normalize_filter(["alpha", "beta"]) == {"alpha", "beta"}

    def test_comma_separated_split(self):
        assert _normalize_filter(["alpha,beta"]) == {"alpha", "beta"}

    def test_comma_and_repeat_deduped(self):
        assert _normalize_filter(["alpha,beta", "alpha"]) == {"alpha", "beta"}

    def test_whitespace_stripped(self):
        assert _normalize_filter([" alpha , beta "]) == {"alpha", "beta"}

    def test_empty_parts_ignored(self):
        assert _normalize_filter(["alpha,,beta"]) == {"alpha", "beta"}


# ---------------------------------------------------------------------------
# _experiment_name
# ---------------------------------------------------------------------------


class TestExperimentName:
    def _make(self, scenario_name: str, model_label: str, task_id: str) -> str:
        scenario = ScenarioConfig(name=scenario_name)
        model = ModelSpec.parse(model_label)
        task = TaskConfig(id=task_id, prompt="Q", criteria=("c",))
        return _experiment_name(scenario, model, task)

    def test_basic_format(self):
        name = self._make("fat-mcp", "anthropic/claude-sonnet-4-6", "ssi_overview")
        # slugify turns "/" to "-"
        assert "fat-mcp" in name
        assert "anthropic-claude-sonnet-4-6" in name
        assert "ssi_overview" in name
        assert name.count("|") == 2

    def test_length_at_most_180(self):
        long_scenario = "s" * 90
        long_task = "t" * 90
        name = self._make(long_scenario, "anthropic/claude-3-haiku-20240307", long_task)
        assert len(name) <= 180

    def test_special_chars_slugified(self):
        name = self._make("my scenario!", "openai/gpt-4o", "task/one")
        # Spaces and special chars become dashes; pipes in parts become dashes
        assert "!" not in name
        assert " " not in name


# ---------------------------------------------------------------------------
# _managed_server_specs
# ---------------------------------------------------------------------------


class TestManagedServerSpecs:
    def _make_server(
        self, name: str, *, url: str = "http://localhost/mcp", command: str | None = None
    ) -> McpServerConfig:
        return McpServerConfig(name=name, url=url, command=command)

    def test_empty_scenarios_returns_empty(self):
        assert _managed_server_specs([]) == []

    def test_servers_without_command_excluded(self):
        scenario = ScenarioConfig(
            name="s1",
            mcp_servers=(self._make_server("s1", url="http://localhost:8000/mcp"),),
        )
        specs = _managed_server_specs([scenario])
        assert specs == []

    def test_server_with_command_included(self):
        scenario = ScenarioConfig(
            name="s1",
            mcp_servers=(self._make_server("managed", command="my-server"),),
        )
        specs = _managed_server_specs([scenario])
        assert len(specs) == 1
        assert specs[0].name == "managed"

    def test_deduplication_by_name_and_url(self):
        server = self._make_server("managed", url="http://localhost:8000/mcp", command="my-server")
        s1 = ScenarioConfig(name="s1", mcp_servers=(server,))
        s2 = ScenarioConfig(name="s2", mcp_servers=(server,))
        specs = _managed_server_specs([s1, s2])
        assert len(specs) == 1

    def test_different_servers_not_deduped(self):
        s1_server = self._make_server("s1-srv", url="http://localhost:8001/mcp", command="start-s1")
        s2_server = self._make_server("s2-srv", url="http://localhost:8002/mcp", command="start-s2")
        sc1 = ScenarioConfig(name="sc1", mcp_servers=(s1_server,))
        sc2 = ScenarioConfig(name="sc2", mcp_servers=(s2_server,))
        specs = _managed_server_specs([sc1, sc2])
        assert len(specs) == 2

    def test_mix_of_managed_and_unmanaged(self):
        managed = self._make_server("mgd", command="start")
        unmanaged = self._make_server("nope")
        scenario = ScenarioConfig(name="s", mcp_servers=(managed, unmanaged))
        specs = _managed_server_specs([scenario])
        assert len(specs) == 1
        assert specs[0].name == "mgd"


# ---------------------------------------------------------------------------
# per-run workspaces (_run_cell)
# ---------------------------------------------------------------------------


class TestPerRunWorkspaces:
    def test_fresh_workspace_and_runner_per_run(self, tmp_path, monkeypatch):
        from airedale import experiment as exp_mod
        from airedale.progress import ProgressReporter
        from airedale.types import HarnessResult, UsageMetrics
        from airedale.workdir import WorkspaceManager

        runs = 3

        class FakeExperiment:
            url = "http://example/exp"

            def __init__(self, task, n):
                self._task = task
                self._n = n

            async def run(self, jobs=1, raise_errors=False):
                # LLMObs invokes the task once per (record x run).
                for _ in range(self._n):
                    await self._task({"prompt": "hi"})
                return {"runs": [{"rows": [{"idx": i}]} for i in range(self._n)]}

        captured_experiment_kwargs: dict = {}

        class FakeLLMObs:
            enabled = False

            @staticmethod
            def async_experiment(*, task, runs, **kwargs):
                captured_experiment_kwargs.update(kwargs)
                return FakeExperiment(task, runs)

            @staticmethod
            def flush():
                pass

            @staticmethod
            def annotate(**kwargs):
                pass

        monkeypatch.setattr(exp_mod, "LLMObs", FakeLLMObs)
        monkeypatch.setattr(exp_mod.dataset_module, "dataset_for_task", lambda ds, task: None)

        constructed_cwds: list[str] = []

        class FakeRunner:
            def __init__(self, cwd):
                self.cwd = cwd

            async def run(self, **kwargs):
                return HarnessResult(
                    answer="a",
                    usage=UsageMetrics(input_tokens=1, output_tokens=1, total_tokens=2),
                    tool_calls=[],
                    harness="s1",
                )

        def fake_create_runner(model, *, scenario, gateway, cwd):
            constructed_cwds.append(cwd)
            return FakeRunner(cwd)

        monkeypatch.setattr(exp_mod, "create_runner", fake_create_runner)

        model = ModelSpec.parse("anthropic/claude-3-haiku-20240307")
        scenario = ScenarioConfig(name="s1")  # workdir=None -> empty temp dirs
        task = TaskConfig(id="t1", prompt="Q", criteria=("c",))
        config = ExperimentConfig(
            project="p", models=("anthropic/claude-3-haiku-20240307",), scenarios=(scenario,), tasks=(task,)
        )

        workspace_entries = 0

        async def run():
            nonlocal workspace_entries
            async with WorkspaceManager(config_dir=tmp_path) as wm:
                original = wm.workspace

                def counting_workspace(workdir):
                    nonlocal workspace_entries
                    workspace_entries += 1
                    return original(workdir)

                wm.workspace = counting_workspace
                summary = await exp_mod._run_cell(
                    (model, scenario, task),
                    config=config,
                    gateway=None,
                    dataset=None,
                    judge_model="anthropic/claude-3-haiku-20240307",
                    runs=runs,
                    fail_fast=False,
                    progress=ProgressReporter(enabled=False),
                    workspace_manager=wm,
                )
                assert len(summary.rows) == 3

        asyncio.run(run())

        # The experiment must carry prompt_version (= scenario name) so LLMObs
        # Experiments can compare scenarios against each other.
        assert captured_experiment_kwargs["tags"]["prompt_version"] == "s1"
        assert captured_experiment_kwargs["config"]["prompt_version"] == "s1"
        # The harness (native / pi) is part of the experiment data.
        assert captured_experiment_kwargs["tags"]["harness"] == "native"
        assert captured_experiment_kwargs["config"]["harness"] == "native"

        assert workspace_entries == runs
        assert len(constructed_cwds) == runs
        # Each run gets a distinct, fresh workspace.
        assert len(set(constructed_cwds)) == runs


@pytest.mark.parametrize("outcome", ["success", "error", "timeout"])
async def test_agent_env_metadata_on_every_outcome(tmp_path, monkeypatch, caplog, outcome):
    import os

    from airedale.agent_env import resolve
    from airedale.config.experiment import EnvConfig
    from airedale.progress import ProgressReporter
    from airedale.types import HarnessResult, UsageMetrics
    from airedale.workdir import WorkspaceManager

    parent_secret = "parent-value-marker"
    set_secret = "set-value-marker"
    monkeypatch.setenv("REPLACED", parent_secret)
    monkeypatch.setenv("DD_API_KEY", parent_secret)
    env_policy = EnvConfig(allow=("*",), deny=("EXCLUDED",), set={"REPLACED": set_secret})
    scenario = ScenarioConfig(name="s", env=env_policy)
    model = ModelSpec.parse("anthropic/test")
    task = TaskConfig(id="t", prompt="Q", criteria=("c",))
    config = ExperimentConfig(project="p", models=(model.label,), scenarios=(scenario,), tasks=(task,))
    annotations = []
    captured = {}
    errors = []
    messages = []

    class FakeExperiment:
        async def run(self, **kwargs):
            try:
                await captured["task"]({"prompt": "hi"})
            except Exception as error:
                errors.append(error)
            return {"rows": []}

    class FakeLLMObs:
        enabled = True

        @staticmethod
        def async_experiment(**kwargs):
            captured.update(kwargs)
            return FakeExperiment()

        @staticmethod
        def annotate(**kwargs):
            annotations.append(kwargs)

        @staticmethod
        def flush():
            pass

    class FakeRunner:
        agent_env_report = None

        async def run(self, **kwargs):
            self.agent_env_report = resolve(
                os.environ,
                provider="anthropic",
                allow=env_policy.allow,
                deny=env_policy.deny,
                set_values=env_policy.set,
            ).report
            if outcome == "error":
                raise RuntimeError("runner failed")
            if outcome == "timeout":
                await asyncio.Event().wait()
            return HarnessResult(answer="a", usage=UsageMetrics(input_tokens=1, output_tokens=1, total_tokens=2))

    async def message(self, text):
        messages.append(text)

    monkeypatch.setattr(exp, "LLMObs", FakeLLMObs)
    monkeypatch.setattr(exp.dataset_module, "dataset_for_task", lambda dataset, task: None)
    monkeypatch.setattr(exp, "create_runner", lambda *args, **kwargs: FakeRunner())
    monkeypatch.setattr(ProgressReporter, "message", message)
    async with WorkspaceManager(config_dir=tmp_path) as wm:
        await exp._run_cell(
            (model, scenario, task),
            config=config,
            gateway=None,
            dataset=None,
            judge_model="anthropic/test",
            runs=1,
            fail_fast=False,
            progress=ProgressReporter(enabled=False),
            workspace_manager=wm,
            timeout_seconds=0.01 if outcome == "timeout" else None,
        )

    assert captured["config"]["agent_env"] == {"allow": ["*"], "deny": ["EXCLUDED"], "set": ["REPLACED"]}
    [metadata] = [entry["metadata"]["agent_env"] for entry in annotations if "metadata" in entry]
    assert "REPLACED" in metadata["passed"] and "REPLACED" not in metadata["removed"]
    assert "DD_API_KEY" in metadata["removed"]
    assert len(errors) == (0 if outcome == "success" else 1)
    if outcome == "timeout":
        assert isinstance(errors[0], exp.RunTimeoutError)
    output = repr((captured["config"], annotations, messages, caplog.text))
    assert parent_secret not in output and set_secret not in output


class TestCollectRows:
    @pytest.mark.parametrize("runs", ["absent", None, []], ids=["absent", "none", "empty"])
    def test_fallback_to_top_level_rows(self, runs):
        from airedale.experiment import _collect_rows

        result = {"rows": [{"idx": 1}]}
        if runs != "absent":
            result["runs"] = runs
        assert _collect_rows(result) == ([{"idx": 1}], None)

    @pytest.mark.parametrize("fallback", [None, 3, "bad", b"bad"])
    def test_invalid_fallback_reports_warning(self, fallback):
        from airedale.experiment import _collect_rows

        assert _collect_rows({"rows": fallback}) == (
            [],
            "the top-level rows value is not a sequence, so no rows were counted",
        )

    def test_fallback_keeps_readable_rows_and_warns_about_invalid_rows(self):
        from airedale.experiment import _collect_rows

        assert _collect_rows({"rows": ({"idx": 1}, 1, {"idx": 3})}) == (
            [{"idx": 1}, {"idx": 3}],
            "1 of 3 top-level rows was not counted",
        )

    def test_non_empty_runs_ignore_top_level_rows(self):
        from airedale.experiment import _collect_rows

        assert _collect_rows({"runs": [{"rows": [{"idx": 2}]}], "rows": [{"idx": 1}]}) == ([{"idx": 2}], None)

    def test_attribute_and_mapping_runs_give_same_rows(self):
        from types import SimpleNamespace

        from airedale.experiment import _collect_rows

        row = {"idx": 1}
        assert _collect_rows({"runs": [SimpleNamespace(rows=[row]), {"rows": [row]}]}) == ([row, row], None)

    @pytest.mark.parametrize("bad_run", [{}, {"rows": None}, {"rows": [1]}])
    def test_unsupported_run_is_skipped_with_warning(self, bad_run):
        from airedale.experiment import _collect_rows

        result = {"runs": [{"rows": [{"idx": 1}]}, bad_run, {"rows": [{"idx": 3}]}], "rows": [{"idx": 1}]}
        assert _collect_rows(result) == (
            [{"idx": 1}, {"idx": 3}],
            "1 of 3 runs has an unsupported shape and was not counted",
        )

    def test_runs_not_a_list_reads_no_rows(self):
        from airedale.experiment import _collect_rows

        assert _collect_rows({"runs": {}, "rows": [{"idx": 1}]}) == (
            [],
            "the runs value is not a list, so no runs were counted",
        )

    def test_run_cell_passes_warning_to_cell_summary(self, tmp_path, monkeypatch):
        from airedale import experiment as exp_mod
        from airedale.progress import ProgressReporter
        from airedale.workdir import WorkspaceManager

        class FakeExperiment:
            url = ""

            async def run(self, **kwargs):
                return {"runs": [{"rows": [{}]}, {}, {"rows": [{}]}], "rows": [{}]}

        class FakeLLMObs:
            @staticmethod
            def async_experiment(**kwargs):
                return FakeExperiment()

            @staticmethod
            def flush():
                pass

        monkeypatch.setattr(exp_mod, "LLMObs", FakeLLMObs)
        monkeypatch.setattr(exp_mod.dataset_module, "dataset_for_task", lambda ds, task: None)
        model = ModelSpec.parse("openai/gpt-4o")
        scenario = ScenarioConfig(name="s")
        task = TaskConfig(id="t", prompt="Q", criteria=("c",))
        config = ExperimentConfig(project="p", models=(model.label,), scenarios=(scenario,), tasks=(task,))

        async def run():
            async with WorkspaceManager(config_dir=tmp_path) as wm:
                return await exp_mod._run_cell(
                    (model, scenario, task),
                    config=config,
                    gateway=None,
                    dataset=None,
                    judge_model=model.label,
                    runs=3,
                    fail_fast=False,
                    progress=ProgressReporter(enabled=False),
                    workspace_manager=wm,
                )

        result = asyncio.run(run())
        warning = "1 of 3 runs has an unsupported shape and was not counted"
        assert result.row_warning == warning
        cell = exp_mod._to_experiment_summaries([result])[0]
        assert cell.num_runs == 2
        assert cell.warning == warning


# ---------------------------------------------------------------------------
# A pi scenario that cannot run is refused before anything starts
# ---------------------------------------------------------------------------


def _spy_on_start(monkeypatch) -> list[str]:
    import airedale.experiment as experiment_module

    calls: list[str] = []

    class _Managed:
        def __init__(self, specs):
            calls.append(f"managed_servers({[spec.name for spec in specs]})")

        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr(experiment_module, "managed_servers", _Managed)
    monkeypatch.setattr(experiment_module, "enable_llmobs", lambda *a, **k: calls.append("enable_llmobs"))
    monkeypatch.setattr(
        experiment_module.dataset_module, "get_or_create_dataset", lambda *a, **k: calls.append("dataset")
    )
    return calls


class TestPiScenarioRefusedBeforeStart:
    def _config(self, scenario: ScenarioConfig) -> ExperimentConfig:
        return ExperimentConfig(
            project="p",
            models=("anthropic/claude-sonnet-4-6",),
            scenarios=(scenario,),
            tasks=(TaskConfig(id="t", prompt="p", criteria=("c",)),),
        )

    @pytest.mark.parametrize(
        ("servers", "skills", "message"),
        [
            # A name that pi does not accept: the managed server would be started for nothing.
            ((McpServerConfig(name="bad.name", url="http://localhost:8000/mcp", command="serve"),), (), "bad.name"),
            (
                (McpServerConfig(name="ok", url="http://localhost:8000/mcp", command="serve", tool_names=("a*",)),),
                (),
                "ok",
            ),
            (
                (
                    McpServerConfig(name="docs-api", url="http://localhost:8000/mcp", command="serve"),
                    McpServerConfig(name="docs_api", url="http://localhost:8001/mcp"),
                ),
                (),
                "same name for pi",
            ),
            (
                (McpServerConfig(name="ok", url="http://localhost:8000/mcp", command="serve"),),
                ("/does/not/exist",),
                "does not exist",
            ),
        ],
    )
    def test_run_experiments_starts_nothing(self, monkeypatch, servers, skills, message):
        from airedale.experiment import run_experiments

        calls = _spy_on_start(monkeypatch)
        scenario = ScenarioConfig(name="s", harness="pi", mcp_servers=servers, skills=skills)
        with pytest.raises(ConfigError, match=message) as error:
            asyncio.run(run_experiments(self._config(scenario), gateway=None, show_progress=False))
        assert "Scenario 's' cannot run with pi" in str(error.value)
        assert calls == []

    @pytest.mark.parametrize(
        "entry", ["read,bash", "*", "+bash", " read", "\ufeff+ls", "\ufeff+bash", "\ufeffread", "read\ufeff"]
    )
    def test_builtin_tool_entry_with_pi_cli_syntax_starts_nothing(self, monkeypatch, entry):
        from airedale.experiment import run_experiments

        calls = _spy_on_start(monkeypatch)
        servers = (McpServerConfig(name="ok", url="http://localhost:8000/mcp", command="serve"),)
        scenario = ScenarioConfig(name="s", harness="pi", mcp_servers=servers, allowed_builtin_tools=("read", entry))
        with pytest.raises(ConfigError, match="not an exact tool name"):
            asyncio.run(run_experiments(self._config(scenario), gateway=None, show_progress=False))
        assert calls == []

    def test_possible_tool_name_collision_starts_nothing(self, monkeypatch):
        from airedale.experiment import run_experiments

        calls = _spy_on_start(monkeypatch)
        servers = (
            McpServerConfig(name="a", url="http://localhost:8000/mcp", command="serve", tool_names=("b__c",)),
            McpServerConfig(name="a__b", url="http://localhost:8001/mcp", tool_names=("c",)),
        )
        scenario = ScenarioConfig(name="s", harness="pi", mcp_servers=servers)
        with pytest.raises(ConfigError, match="collision"):
            asyncio.run(run_experiments(self._config(scenario), gateway=None, show_progress=False))
        assert calls == []

    def test_other_harness_is_not_checked(self):
        from airedale.harness import check_scenario_for_pi

        servers = (McpServerConfig(name="bad.name", url="http://localhost:8000/mcp", command="serve"),)
        check_scenario_for_pi(ScenarioConfig(name="s", harness="native", mcp_servers=servers))

    def test_a_valid_pi_scenario_passes(self):
        from airedale.harness import check_scenario_for_pi

        servers = (McpServerConfig(name="ok", url="http://localhost:8000/mcp", command="serve"),)
        check_scenario_for_pi(ScenarioConfig(name="s", harness="pi", mcp_servers=servers))

    def test_the_error_is_a_config_error_caused_by_the_runner_error(self):
        from airedale.harness import check_scenario_for_pi

        scenario = ScenarioConfig(name="s", harness="pi", allowed_builtin_tools=("read,bash",))
        with pytest.raises(ConfigError, match="^Scenario 's' cannot run with pi: allowed_builtin_tools entry") as error:
            check_scenario_for_pi(scenario)
        cause = error.value.__cause__
        assert isinstance(cause, ValueError)
        assert not isinstance(cause, ConfigError)


class TestCodexEffortRefusedBeforeStart:
    def _config(self, models, scenario):
        return ExperimentConfig(
            project="p",
            models=tuple(models),
            scenarios=(scenario,),
            tasks=(TaskConfig(id="t", prompt="p", criteria=("c",)),),
        )

    def test_unsupported_effort_starts_nothing(self, monkeypatch):
        from airedale.experiment import run_experiments

        calls = _spy_on_start(monkeypatch)
        config = self._config(["openai/gpt-5.5"], ScenarioConfig(name="s", effort="bogus"))
        with pytest.raises(ConfigError) as error:
            asyncio.run(run_experiments(config, gateway=None, show_progress=False))
        assert "Scenario 's'" in str(error.value)
        assert "openai/gpt-5.5" in str(error.value)
        assert "unsupported Codex effort 'bogus'" in str(error.value)
        assert calls == []

    @pytest.mark.parametrize(
        ("sandbox", "network", "message"),
        [
            ("full-access", False, "unsupported Codex sandbox 'full-access'"),
            ("read-only", True, "requires the 'workspace-write' sandbox"),
        ],
    )
    def test_dry_run_refuses_invalid_sandbox(self, capsys, sandbox, network, message):
        from airedale.experiment import run_experiments

        scenario = ScenarioConfig(name="s", codex_sandbox=sandbox, codex_network_access=network)
        config = self._config(["openai/gpt-5.5"], scenario)
        with pytest.raises(ConfigError, match=message):
            asyncio.run(run_experiments(config, gateway=None, dry_run=True))
        assert "Matrix:" not in capsys.readouterr().out

    def test_invalid_sandbox_ignored_outside_codex(self):
        from airedale.experiment import run_experiments

        scenario = ScenarioConfig(name="s", codex_sandbox="full-access")
        config = self._config(["anthropic/claude-sonnet-4-6"], scenario)
        assert asyncio.run(run_experiments(config, gateway=None, dry_run=True)) == []

    def test_dry_run_refuses_unsupported_effort(self, capsys):
        from airedale.experiment import run_experiments

        config = self._config(["openai/gpt-5.5"], ScenarioConfig(name="s", effort="bogus"))
        with pytest.raises(ConfigError):
            asyncio.run(run_experiments(config, gateway=None, dry_run=True))
        assert "Matrix:" not in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("configured_models", "harness", "model_filter"),
        [
            (["anthropic/claude-sonnet-4-6"], "native", None),
            (["openai/gpt-5.5"], "pi", None),
            (["anthropic/claude-sonnet-4-6", "openai/gpt-5.5"], "native", ["anthropic/claude-sonnet-4-6"]),
        ],
    )
    def test_only_codex_cells_are_checked(self, configured_models, harness, model_filter):
        from airedale.experiment import run_experiments

        config = self._config(configured_models, ScenarioConfig(name="s", harness=harness, effort="bogus"))
        assert asyncio.run(run_experiments(config, gateway=None, dry_run=True, models=model_filter)) == []

    @pytest.mark.parametrize("effort", [*CODEX_EFFORTS, None])
    def test_supported_effort_passes(self, effort):
        from airedale.experiment import run_experiments

        config = self._config(["openai/gpt-5.5"], ScenarioConfig(name="s", effort=effort))
        assert asyncio.run(run_experiments(config, gateway=None, dry_run=True)) == []

    def test_mixed_models_refuse_codex_cell(self):
        from airedale.experiment import run_experiments

        config = self._config(
            ["anthropic/claude-sonnet-4-6", "openai/gpt-5.5"], ScenarioConfig(name="s", effort="bogus")
        )
        with pytest.raises(ConfigError, match="openai/gpt-5.5"):
            asyncio.run(run_experiments(config, gateway=None, dry_run=True))

    def test_empty_matrix_does_not_check_effort(self):
        from airedale.experiment import run_experiments

        config = self._config(["openai/gpt-5.5"], ScenarioConfig(name="s", effort="bogus"))
        assert asyncio.run(run_experiments(config, gateway=None, dry_run=True, tasks=["missing"])) == []


@pytest.fixture
def matrix_setup(monkeypatch):
    order = []

    class Managed:
        def __init__(self, specs):
            pass

        async def __aenter__(self):
            pass

        async def __aexit__(self, *args):
            order.append("teardown")

    monkeypatch.setattr(exp, "managed_servers", Managed)
    monkeypatch.setattr(exp, "enable_llmobs", lambda *args, **kwargs: None)
    monkeypatch.setattr(exp.dataset_module, "get_or_create_dataset", lambda *args, **kwargs: None)
    config = ExperimentConfig(
        project="p",
        models=("anthropic/claude-sonnet-4-6",),
        scenarios=(ScenarioConfig(name="s"),),
        tasks=(
            TaskConfig(id="first", prompt="p", criteria=("c",)),
            TaskConfig(id="second", prompt="p", criteria=("c",)),
        ),
    )
    return config, order


class TestCellCleanup:
    @pytest.mark.parametrize(("override", "expected"), [(None, 30.0), (5.0, 5.0)])
    async def test_timeout_reaches_each_cell(self, matrix_setup, monkeypatch, override, expected):
        config, _ = matrix_setup
        config = replace(config, scenarios=(ScenarioConfig(name="s", timeout_seconds=30.0),))
        limits = []

        async def run_cell(cell, **kwargs):
            limits.append(kwargs["timeout_seconds"])
            return exp.ExperimentRunSummary("name", "url", cell[0].label, cell[1].name, cell[2].id)

        monkeypatch.setattr(exp, "_run_cell", run_cell)
        await asyncio.wait_for(exp.run_experiments(config, gateway=None, run_timeout=override, show_progress=False), 20)
        assert limits == [expected, expected]

    async def test_already_cancelling_cell_keeps_its_grace_period(self, monkeypatch):
        cleanup_started = asyncio.Event()
        cleanup_finished = asyncio.Event()

        async def cell():
            try:
                await asyncio.Event().wait()
            finally:
                cleanup_started.set()
                await asyncio.sleep(0.02)
                cleanup_finished.set()
            return exp.ExperimentRunSummary("name", "url", "model", "scenario", "task")

        monkeypatch.setattr(exp, "CELL_CLEANUP_GRACE_SECONDS", 0.2)
        task = asyncio.create_task(cell())
        await asyncio.sleep(0)
        task.cancel()
        await cleanup_started.wait()
        await exp._stop_cells([task])
        assert cleanup_finished.is_set()
        assert task.cancelled()

    @pytest.mark.parametrize("mode", ["cancel", "fail", "one", "every"])
    async def test_cleanup_before_teardown(self, mode, matrix_setup, monkeypatch, capsys):
        config, order = matrix_setup
        started = asyncio.Event()
        release = asyncio.Event()
        remaining = []
        monkeypatch.setattr(exp, "CELL_CLEANUP_GRACE_SECONDS", 0.02)

        async def run_cell(cell, **kwargs):
            if cell[2].id == "first":
                await started.wait()
                if mode == "cancel":
                    raise asyncio.CancelledError
                raise exp.ExperimentTaskError("failed")
            remaining.append(asyncio.current_task())
            started.set()
            try:
                if mode in ("one", "every"):
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        if mode == "one":
                            await release.wait()
                        else:
                            while not release.is_set():
                                with contextlib.suppress(asyncio.CancelledError):
                                    await release.wait()
                else:
                    await release.wait()
            finally:
                order.append("cell 2 cleanup")

        monkeypatch.setattr(exp, "_run_cell", run_cell)
        try:
            if mode == "cancel":
                with pytest.raises(exp.EvaluationInterrupted):
                    await asyncio.wait_for(exp.run_experiments(config, gateway=None, jobs=2, show_progress=False), 2)
            else:
                with pytest.raises(exp.ExperimentTaskError, match="failed"):
                    await asyncio.wait_for(exp.run_experiments(config, gateway=None, jobs=2, show_progress=False), 2)
            if mode == "every":
                assert order == ["teardown"]
            else:
                assert order == ["cell 2 cleanup", "teardown"]
            stderr = capsys.readouterr().err
            if mode in ("one", "every"):
                assert "did not stop" in stderr and "cancelling again" in stderr
                assert "anthropic/claude-sonnet-4-6 / s / second" in stderr
            assert ("still run" in stderr) == (mode == "every")
        finally:
            release.set()
            if remaining:
                await asyncio.gather(*remaining, return_exceptions=True)


class TestInterrupts:
    async def test_sigint_during_startup_skips_the_matrix(self, matrix_setup, monkeypatch):
        import signal

        config, order = matrix_setup

        class Managed:
            def __init__(self, specs):
                pass

            async def __aenter__(self):
                signal.raise_signal(signal.SIGINT)

            async def __aexit__(self, *args):
                order.append("teardown")

        async def unexpected(*args, **kwargs):
            pytest.fail("a cell started")

        monkeypatch.setattr(exp, "managed_servers", Managed)
        monkeypatch.setattr(exp, "_run_cell", unexpected)
        previous = signal.getsignal(signal.SIGINT)
        with pytest.raises(exp.EvaluationInterrupted):
            await exp.run_experiments(config, gateway=None, show_progress=False)
        assert order == ["teardown"]
        assert signal.getsignal(signal.SIGINT) == previous

    @pytest.mark.parametrize("interrupted", [False, True])
    async def test_startup_error(self, interrupted, matrix_setup, monkeypatch, capsys):
        import signal

        config, _ = matrix_setup

        class Managed:
            def __init__(self, specs):
                pass

            async def __aenter__(self):
                if interrupted:
                    signal.raise_signal(signal.SIGINT)
                raise RuntimeError("private marker")

            async def __aexit__(self, *args):
                pytest.fail("startup did not finish")

        monkeypatch.setattr(exp, "managed_servers", Managed)
        with pytest.raises(exp.EvaluationInterrupted if interrupted else RuntimeError):
            await exp.run_experiments(config, gateway=None, show_progress=False)
        if interrupted:
            stderr = capsys.readouterr().err
            assert "RuntimeError" in stderr and "private marker" not in stderr

    @pytest.mark.parametrize("mode", ["wait", "last", "group"])
    async def test_sigint_in_matrix(self, mode, matrix_setup, monkeypatch, capsys):
        import signal
        from dataclasses import replace

        config, order = matrix_setup
        config = replace(config, tasks=config.tasks[:1])

        async def run_cell(cell, **kwargs):
            signal.raise_signal(signal.SIGINT)
            if mode == "group":
                raise BaseExceptionGroup("private marker", [ValueError("private marker"), asyncio.CancelledError()])
            if mode == "wait":
                await asyncio.Event().wait()
            return exp.ExperimentRunSummary("name", "url", "model", "s", "task")

        monkeypatch.setattr(exp, "_run_cell", run_cell)
        with pytest.raises(exp.EvaluationInterrupted):
            await asyncio.wait_for(exp.run_experiments(config, gateway=None, show_progress=False), 2)
        assert order == ["teardown"]
        assert "private marker" not in capsys.readouterr().err

    async def test_no_new_cell_after_a_request(self, matrix_setup, monkeypatch):
        import signal

        config, order = matrix_setup
        calls = []

        async def run_cell(cell, **kwargs):
            calls.append(cell[2].id)
            signal.raise_signal(signal.SIGINT)
            return exp.ExperimentRunSummary("name", "url", "model", "s", "task")

        monkeypatch.setattr(exp, "_run_cell", run_cell)
        with pytest.raises(exp.EvaluationInterrupted):
            await exp.run_experiments(config, gateway=None, jobs=1, show_progress=False)
        assert calls == ["first"]
        assert order == ["teardown"]

    async def test_sigint_during_cleanup(self, matrix_setup, monkeypatch):
        import signal

        config, order = matrix_setup

        class Managed:
            def __init__(self, specs):
                pass

            async def __aenter__(self):
                pass

            async def __aexit__(self, *args):
                order.append("teardown")
                signal.raise_signal(signal.SIGINT)

        async def run_cell(cell, **kwargs):
            return exp.ExperimentRunSummary("name", "url", "model", "s", "task")

        monkeypatch.setattr(exp, "managed_servers", Managed)
        monkeypatch.setattr(exp, "_run_cell", run_cell)
        with pytest.raises(exp.EvaluationInterrupted):
            await exp.run_experiments(config, gateway=None, show_progress=False)
        assert order == ["teardown"]

    async def test_awaited_cleanup_of_each_cell_completes(self, matrix_setup, monkeypatch, capsys):
        import signal

        config, order = matrix_setup
        started = asyncio.Event()

        async def run_cell(cell, **kwargs):
            try:
                if cell[2].id == "first":
                    await started.wait()
                    signal.raise_signal(signal.SIGINT)
                else:
                    started.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0.05)
                await asyncio.sleep(0.05)
                order.append(cell[2].id + " cleanup")

        monkeypatch.setattr(exp, "_run_cell", run_cell)
        with pytest.raises(exp.EvaluationInterrupted):
            await asyncio.wait_for(exp.run_experiments(config, gateway=None, jobs=2, show_progress=False), 2)
        assert set(order[:2]) == {"first cleanup", "second cleanup"}
        assert order[2] == "teardown"
        assert "warning:" not in capsys.readouterr().err

    @pytest.mark.parametrize("mode", ["one", "every"])
    async def test_sigint_with_one_cell_that_catches_cancel(self, mode, matrix_setup, monkeypatch, capsys):
        import signal
        from dataclasses import replace

        config, order = matrix_setup
        config = replace(config, tasks=config.tasks[:1])
        release = asyncio.Event()
        remaining = []
        monkeypatch.setattr(exp, "CELL_CLEANUP_GRACE_SECONDS", 0.2)

        async def run_cell(cell, **kwargs):
            remaining.append(asyncio.current_task())
            signal.raise_signal(signal.SIGINT)
            try:
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    if mode == "one":
                        await release.wait()
                    else:
                        while not release.is_set():
                            with contextlib.suppress(asyncio.CancelledError):
                                await release.wait()
            finally:
                order.append("cell cleanup")

        monkeypatch.setattr(exp, "_run_cell", run_cell)
        try:
            with pytest.raises(exp.EvaluationInterrupted):
                await asyncio.wait_for(exp.run_experiments(config, gateway=None, show_progress=False), 2)
            stderr = capsys.readouterr().err
            assert "did not stop" in stderr and "cancelling again" in stderr
            assert "anthropic/claude-sonnet-4-6 / s / first" in stderr
            assert ("still run" in stderr) == (mode == "every")
            assert order == (["cell cleanup", "teardown"] if mode == "one" else ["teardown"])
        finally:
            release.set()
            if remaining:
                await asyncio.gather(*remaining, return_exceptions=True)

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (KeyboardInterrupt(), True),
            (SystemExit(), True),
            (BaseExceptionGroup("x", [ValueError(), KeyboardInterrupt()]), True),
            (ValueError(), False),
            (asyncio.CancelledError(), False),
            (BaseExceptionGroup("x", [ValueError(), asyncio.CancelledError()]), False),
        ],
    )
    def test_is_force_quit(self, error, expected):
        assert exp._is_force_quit(error) is expected

    @pytest.mark.parametrize("group", [False, True])
    def test_force_quit_after_sigint_is_raised_again(self, group, matrix_setup, monkeypatch):
        import signal

        config, _ = matrix_setup

        class Managed:
            def __init__(self, specs):
                pass

            async def __aenter__(self):
                signal.raise_signal(signal.SIGINT)
                if group:
                    raise BaseExceptionGroup("x", [KeyboardInterrupt()])
                raise KeyboardInterrupt

            async def __aexit__(self, *args):
                pass

        monkeypatch.setattr(exp, "managed_servers", Managed)
        with pytest.raises(BaseExceptionGroup if group else KeyboardInterrupt):
            asyncio.run(exp.run_experiments(config, gateway=None, show_progress=False))
