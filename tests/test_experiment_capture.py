# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Workspace capture during a real ddtrace experiment."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from airedale import experiment as experiment_module
from airedale import workspace_capture as capture
from airedale.config.experiment import RemoveStep, ScenarioConfig, WorkdirCaptureConfig, WorkdirConfig, WriteStep
from airedale.types import HarnessResult

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def capture_test_environment(ddtrace_experiment, monkeypatch, tmp_path):
    ddtrace_experiment.max_retries = 0
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "operator-codex"))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "operator-pi"))
    monkeypatch.setattr(experiment_module.LLMObs, "enabled", True)
    annotations = []
    state = {"returned": False}

    def annotate(**kwargs):
        assert not state["returned"]
        annotations.append(kwargs)

    monkeypatch.setattr(experiment_module.LLMObs, "annotate", staticmethod(annotate))
    return annotations, state


@pytest.fixture
def capture_scenario():
    return ScenarioConfig(name="s1", workdir=WorkdirConfig(capture=WorkdirCaptureConfig()))


def workspace_summary(annotations):
    summaries = [
        item["metadata"]["workspace_capture"] for item in annotations if "workspace_capture" in item.get("metadata", {})
    ]
    assert len(summaries) == 1
    summary = summaries[0]
    assert set(summary) in (
        {"mode", "status", "reason", "truncated", "total_files", "omitted_files", "run_failed"},
        {"mode", "status", "reason", "truncated", "total_files", "omitted_files", "run_failed", "report"},
    )
    return summary


class WritingRunner:
    def __init__(self, cwd: Path, *, error: Exception | None = None):
        self.cwd = cwd
        self.error = error

    async def run(self, **kwargs):
        (self.cwd / "result.txt").write_text("workspace content\n")
        if self.error is not None:
            raise self.error
        return HarnessResult(answer="answer")


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor operations required")
class TestCaptureSuccessPath:
    async def test_success_output_has_workspace(self, run_cell, capture_scenario, capture_test_environment):
        annotations, state = capture_test_environment
        result = await run_cell(lambda cwd: WritingRunner(cwd), scenario=capture_scenario)
        state["returned"] = True
        output = result.rows[0]["output"]
        assert set(output) == {"answer", "usage", "tool_calls", "harness", "workspace"}
        workspace = output["workspace"]
        assert workspace["status"] == "ok" and workspace["mode"] == "files"
        assert workspace["files"][0]["path"] == "result.txt"
        assert workspace["files"][0]["content"] == "workspace content\n"
        summary = workspace_summary(annotations)
        assert summary["status"] == "ok" and summary["run_failed"] is False and summary["total_files"] == 1
        assert "result.txt" not in json.dumps(summary) and "workspace content" not in json.dumps(summary)

    async def test_agent_env_metadata_with_capture(self, run_cell, capture_scenario, capture_test_environment):
        from types import SimpleNamespace

        annotations, _ = capture_test_environment

        class EnvRunner(WritingRunner):
            def __init__(self, cwd):
                super().__init__(cwd)
                self.agent_env_report = SimpleNamespace(passed=("PATH",), removed=("SECRET",))

        result = await run_cell(lambda cwd: EnvRunner(cwd), scenario=capture_scenario)
        assert result.rows[0]["output"]["workspace"]["status"] == "ok"
        assert workspace_summary(annotations)["run_failed"] is False
        assert {"metadata": {"agent_env": {"passed": ["PATH"], "removed": ["SECRET"]}}} in annotations

    async def test_no_capture_four_keys(self, run_cell, capture_test_environment):
        annotations, state = capture_test_environment
        result = await run_cell(lambda cwd: WritingRunner(cwd))
        state["returned"] = True
        assert set(result.rows[0]["output"]) == {"answer", "usage", "tool_calls", "harness"}
        assert not any("metadata" in item for item in annotations)

    async def test_setup_write_target_guard_and_exclusions(self, run_cell, tmp_path, monkeypatch):
        operator = tmp_path / "operator-codex"
        operator.mkdir()
        (operator / "auth.json").write_text("synthetic credential")
        scenario = ScenarioConfig(
            name="s1",
            workdir=WorkdirConfig(
                steps=(
                    WriteStep(path="copy", source_path=str(operator / "auth.json")),
                    WriteStep(path="excluded/secret", content="ignored"),
                ),
                capture=WorkdirCaptureConfig(exclude=("excluded",)),
            ),
        )
        reads = []
        original = capture.WorkspaceReader.read

        def spy(reader, parts, **kwargs):
            reads.append(parts)
            return original(reader, parts, **kwargs)

        monkeypatch.setattr(capture.WorkspaceReader, "read", spy)

        class Runner:
            async def run(self, **kwargs):
                (cwd / "copy").write_text("replacement")
                (cwd / "excluded" / "secret").write_text("new")
                return HarnessResult(answer="answer")

        def make_runner(path):
            nonlocal cwd
            cwd = path
            return Runner()

        cwd = tmp_path
        result = await run_cell(make_runner, scenario=scenario)
        workspace = result.rows[0]["output"]["workspace"]
        assert workspace["status"] == "ok"
        (entry,) = workspace["files"]
        assert entry["path"] == "copy" and entry["text_omitted"] == "credential_copy"
        assert entry["size"] is entry["sha256"] is entry["binary"] is None
        assert ("copy",) in reads and ("excluded", "secret") not in reads
        assert "synthetic credential" not in json.dumps(workspace)

    async def test_removed_setup_write_does_not_disable_capture(self, run_cell):
        scenario = ScenarioConfig(
            name="s1",
            workdir=WorkdirConfig(
                steps=(WriteStep(path="scratch/file", content="temporary"), RemoveStep(paths=("scratch",))),
                capture=WorkdirCaptureConfig(),
            ),
        )
        result = await run_cell(lambda cwd: WritingRunner(cwd), scenario=scenario)
        workspace = result.rows[0]["output"]["workspace"]
        assert workspace["status"] == "ok"
        assert workspace["files"][0]["path"] == "result.txt"

    @pytest.mark.parametrize("mode", ["files", "git"])
    @pytest.mark.parametrize("replacement", ["file-to-directory", "directory-to-file"])
    async def test_replaced_setup_write_target_still_captures(self, run_cell, tmp_path, monkeypatch, mode, replacement):
        if replacement == "file-to-directory":
            steps = (
                WriteStep(path="item", content="old"),
                RemoveStep(paths=("item",)),
                WriteStep(path="item/child", content="new"),
            )
        else:
            steps = (
                WriteStep(path="item/child", content="old"),
                RemoveStep(paths=("item",)),
                WriteStep(path="item", content="new"),
            )
        repo = None
        if mode == "git":
            source = tmp_path / "source"
            source.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=source, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=source, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=source, check=True)
            (source / "tracked").write_text("baseline")
            subprocess.run(["git", "add", "tracked"], cwd=source, check=True)
            subprocess.run(["git", "commit", "-qm", "baseline"], cwd=source, check=True)
            monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "safe-cache"))
            monkeypatch.setattr(capture, "refused_storage_roots", lambda workspace, cache: (str(workspace), str(cache)))
            repo = str(source)
        scenario = ScenarioConfig(
            name="s1", workdir=WorkdirConfig(repo=repo, steps=steps, capture=WorkdirCaptureConfig())
        )
        result = await run_cell(lambda cwd: WritingRunner(cwd), scenario=scenario)
        workspace = result.rows[0]["output"]["workspace"]
        assert workspace["status"] == "ok" and workspace["mode"] == mode
        (entry,) = workspace["files"]
        assert entry["path"] == "result.txt" and entry["change"] == "added"
        if mode == "git":
            assert "+workspace content" in entry["patch"]
        else:
            assert entry["content"] == "workspace content\n"

    async def test_incomplete_operator_guard_still_runs(self, run_cell, capture_scenario, tmp_path):
        operator = tmp_path / "operator-codex"
        operator.mkdir()
        (operator / "auth.json").write_bytes(b"x" * (capture.FINGERPRINT_LIMIT + 1))
        result = await run_cell(lambda cwd: WritingRunner(cwd), scenario=capture_scenario)
        workspace = result.rows[0]["output"]["workspace"]
        assert result.rows[0]["output"]["answer"] == "answer"
        assert workspace["status"] == "error" and workspace["reason"] == "guard_incomplete" and not workspace["files"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX private reports required")
class TestCaptureRunnerErrorPath:
    async def test_runner_error_same_object(self, run_cell, capture_scenario, monkeypatch):
        raised = ValueError("private marker")
        original = experiment_module.safe_error
        seen = []

        def spy(error, cls):
            seen.append(error)
            return original(error, cls)

        monkeypatch.setattr(experiment_module, "safe_error", spy)
        without = await run_cell(lambda cwd: WritingRunner(cwd, error=raised))
        with_capture = await run_cell(lambda cwd: WritingRunner(cwd, error=raised), scenario=capture_scenario)
        assert seen == [raised, raised]
        assert without.rows[0]["error"]["message"] == with_capture.rows[0]["error"]["message"]
        assert "private marker" not in str(with_capture.rows)
        assert with_capture.rows[0]["output"] is None

    async def test_runner_error_report(
        self, run_cell, capture_scenario, capture_test_environment, private_report_dir, caplog
    ):
        caplog.set_level(logging.INFO, logger="airedale.workspace_capture")
        annotations, state = capture_test_environment
        result = await run_cell(lambda cwd: WritingRunner(cwd, error=ValueError("private")), scenario=capture_scenario)
        state["returned"] = True
        assert result.rows[0]["output"] is None
        (report,) = list(private_report_dir.glob("workspace-run-*.json"))
        assert report.stat().st_mode & 0o777 == 0o600
        contents = json.loads(report.read_text())
        assert contents["files"][0]["path"] == "result.txt"
        summary = workspace_summary(annotations)
        assert summary["run_failed"] is True and summary["report"] == "written"
        assert "result.txt" not in json.dumps(summary) and "workspace content" not in json.dumps(summary)
        lines = [record.getMessage() for record in caplog.records if record.name == "airedale.workspace_capture"]
        assert len([line for line in lines if line.startswith("Workspace capture report written to ")]) == 1

    async def test_runner_error_report_not_written(
        self, run_cell, capture_scenario, capture_test_environment, private_report_dir, monkeypatch, caplog
    ):
        def fail(*args):
            raise OSError("private report error")

        monkeypatch.setattr(capture, "open_private_report", fail)
        annotations, _ = capture_test_environment
        result = await run_cell(lambda cwd: WritingRunner(cwd, error=ValueError("private")), scenario=capture_scenario)
        assert result.rows[0]["output"] is None
        assert not list(private_report_dir.iterdir())
        assert workspace_summary(annotations)["report"] == "not_written"
        assert (
            "Workspace capture report could not be written" in caplog.text and "private report error" not in caplog.text
        )


@pytest.mark.skipif(os.name == "nt", reason="POSIX private reports required")
class TestCaptureTimeoutPath:
    async def test_timeout_capture_after_cancel(self, run_cell, capture_scenario, private_report_dir, monkeypatch):
        cancelled = []
        original = capture.FilesCapture.capture

        async def spy(recorder):
            assert cancelled == [True]
            return await original(recorder)

        monkeypatch.setattr(capture.FilesCapture, "capture", spy)

        class Runner:
            def __init__(self, cwd):
                self.cwd = cwd

            async def run(self, **kwargs):
                (self.cwd / "result.txt").write_text("partial")
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.append(True)

        result = await run_cell(lambda cwd: Runner(cwd), scenario=capture_scenario, timeout_seconds=0.2)
        error = result.rows[0]["error"]
        assert error["type"] == "airedale.experiment.RunTimeoutError"
        assert re.fullmatch(r"run timed out: limit 0\.2s, runner elapsed \d+\.\ds", error["message"])
        assert cancelled == [True] and result.timeouts == 1
        (report,) = list(private_report_dir.glob("workspace-run-*.json"))
        assert json.loads(report.read_text())["files"][0]["path"] == "result.txt"


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor operations required")
class TestCaptureCancellation:
    async def test_outside_cancel_no_capture(self, run_cell, capture_scenario, monkeypatch, private_report_dir):
        cancellation = asyncio.CancelledError("cancelled")
        calls = []
        outcome = []

        async def unexpected(recorder):
            calls.append("capture")
            raise AssertionError("capture on cancellation")

        monkeypatch.setattr(capture.FilesCapture, "capture", unexpected)

        class DirectExperiment:
            url = ""

            def __init__(self, task):
                self.task = task

            async def run(self, **kwargs):
                try:
                    await self.task({"prompt": "hi"}, {})
                except BaseException as error:
                    outcome.append(error)
                return {"rows": []}

        monkeypatch.setattr(
            experiment_module.LLMObs, "async_experiment", staticmethod(lambda **kw: DirectExperiment(kw["task"]))
        )

        class Runner:
            async def run(self, **kwargs):
                raise cancellation

        await run_cell(lambda cwd: Runner(), scenario=capture_scenario)
        assert outcome == [cancellation] and outcome[0] is cancellation
        assert calls == [] and not list(private_report_dir.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor operations required")
class TestCaptureFailure:
    async def test_clone_objects_deleted(self, run_cell, tmp_path, monkeypatch, caplog):
        source = tmp_path / "source"
        source.mkdir()

        def git(*args):
            return subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (source / "file").write_text("old\n")
        git("add", "file")
        git("commit", "-qm", "baseline")
        monkeypatch.setattr(capture, "refused_storage_roots", lambda workspace, cache: (str(workspace), str(cache)))
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "safe-cache"))
        commands = []
        original = capture.PrivateGitDirectory._command

        async def spy(private, args, **kwargs):
            commands.append(args)
            return await original(private, args, **kwargs)

        monkeypatch.setattr(capture.PrivateGitDirectory, "_command", spy)
        after_delete = []

        class Runner:
            def __init__(self, cwd):
                self.cwd = cwd

            async def run(self, **kwargs):
                (self.cwd / "file").write_text("new\n")
                objects = subprocess.run(
                    ["git", "rev-parse", "--path-format=absolute", "--git-path", "objects"],
                    cwd=self.cwd,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                shutil.rmtree(objects)
                after_delete.append(len(commands))
                return HarnessResult(answer="answer")

        scenario = ScenarioConfig(name="s1", workdir=WorkdirConfig(repo=str(source), capture=WorkdirCaptureConfig()))
        result = await run_cell(lambda cwd: Runner(cwd), scenario=scenario)
        workspace = result.rows[0]["output"]["workspace"]
        assert workspace["status"] == "error" and workspace["reason"] == "git_failed" and not workspace["files"]
        assert len(commands) == after_delete[0]
        assert "fatal" not in str(result.rows).lower() and "fatal" not in caplog.text.lower()

    @pytest.mark.parametrize("failed", [False, True], ids=["success", "runner-error"])
    async def test_git_cleanup_removal_failure_keeps_outcome(self, run_cell, tmp_path, monkeypatch, caplog, failed):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        source = tmp_path / "source"
        source.mkdir()

        def git(*args):
            return subprocess.run(["git", *args], cwd=source, check=True, capture_output=True)

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (source / "file").write_text("old\n")
        git("add", "file")
        git("commit", "-qm", "baseline")
        monkeypatch.setattr(capture, "refused_storage_roots", lambda workspace, cache: (str(workspace), str(cache)))
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "safe-cache"))
        original = shutil.rmtree
        removals = []

        def fail_private_removal(path, *args, **kwargs):
            if kwargs.get("dir_fd") is not None and str(path).startswith("capture-"):
                removals.append(path)
                raise PermissionError("private removal failed")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", fail_private_removal)
        error = ValueError("runner error") if failed else None
        seen_errors = []
        original_safe_error = experiment_module.safe_error

        def spy(error, cls):
            seen_errors.append(error)
            return original_safe_error(error, cls)

        monkeypatch.setattr(experiment_module, "safe_error", spy)
        scenario = ScenarioConfig(name="s1", workdir=WorkdirConfig(repo=str(source), capture=WorkdirCaptureConfig()))
        result = await run_cell(lambda cwd: WritingRunner(cwd, error=error), scenario=scenario)
        row = result.rows[0]
        assert len(removals) == 1 and "Workspace capture cleanup failed" in caplog.text
        assert "private removal failed" not in caplog.text and "private removal failed" not in str(result.rows)
        if failed:
            assert row["output"] is None and seen_errors == [error]
        else:
            assert row["output"]["answer"] == "answer" and row["output"]["workspace"]["status"] == "ok"
            assert not row["error"]["message"]

    async def test_baseline_failure_still_runs_runner(self, run_cell, capture_scenario, monkeypatch):
        async def fail(recorder):
            raise ValueError("private baseline error")

        monkeypatch.setattr(capture.FilesCapture, "baseline", fail)
        result = await run_cell(lambda cwd: WritingRunner(cwd), scenario=capture_scenario)
        assert result.rows[0]["output"]["answer"] == "answer"
        assert result.rows[0]["output"]["workspace"]["reason"] == "baseline_failed"

    @pytest.mark.parametrize("stage", ["capture", "report", "annotation", "cleanup"])
    @pytest.mark.parametrize("failed", [False, True], ids=["success", "runner-error"])
    async def test_injected_failures_keep_outcome(self, run_cell, capture_scenario, monkeypatch, stage, failed, caplog):
        marker = "private injected failure"

        def fail(*args, **kwargs):
            raise RuntimeError(marker)

        async def async_fail(*args, **kwargs):
            raise RuntimeError(marker)

        if stage == "capture":
            monkeypatch.setattr(capture.FilesCapture, "capture", async_fail)
        elif stage == "report":
            monkeypatch.setattr(experiment_module, "write_failed_run_report", fail)
        elif stage == "annotation":
            monkeypatch.setattr(experiment_module.LLMObs, "annotate", staticmethod(fail))
        else:
            original = capture.FilesCapture.close

            def close(recorder):
                original(recorder)
                fail()

            monkeypatch.setattr(capture.FilesCapture, "close", close)
        error = ValueError("runner error") if failed else None
        result = await run_cell(lambda cwd: WritingRunner(cwd, error=error), scenario=capture_scenario)
        row = result.rows[0]
        if failed:
            assert row["output"] is None and row["error"]["type"] == "airedale.experiment.ExperimentTaskError"
        else:
            assert row["output"]["answer"] == "answer" and not row["error"]["message"]
            if stage == "capture":
                assert row["output"]["workspace"]["reason"] == "internal_error"
        assert marker not in str(result.rows) and marker not in caplog.text


class TestWindowsRefusal:
    @pytest.fixture(autouse=True)
    def refuse(self, monkeypatch):
        if os.name != "nt":
            monkeypatch.setattr(capture, "capture_supported", lambda: False)

        def no_reader(*args, **kwargs):
            raise AssertionError("workspace reader was called")

        monkeypatch.setattr(capture, "WorkspaceReader", no_reader)

    async def test_refused_success(self, run_cell, capture_scenario, capture_test_environment):
        annotations, _ = capture_test_environment
        result = await run_cell(lambda cwd: WritingRunner(cwd), scenario=capture_scenario)
        workspace = result.rows[0]["output"]["workspace"]
        assert workspace["status"] == "error" and workspace["reason"] == "unsafe_platform" and workspace["files"] == []
        assert workspace_summary(annotations)["run_failed"] is False

    async def test_refused_runner_error(self, run_cell, capture_scenario, capture_test_environment, private_report_dir):
        annotations, _ = capture_test_environment
        result = await run_cell(lambda cwd: WritingRunner(cwd, error=ValueError("private")), scenario=capture_scenario)
        assert (
            result.rows[0]["output"] is None
            and result.rows[0]["error"]["type"] == "airedale.experiment.ExperimentTaskError"
        )
        summary = workspace_summary(annotations)
        assert summary["reason"] == "unsafe_platform" and summary["report"] == "none" and summary["run_failed"]
        assert not list(private_report_dir.iterdir())

    async def test_refused_timeout(self, run_cell, capture_scenario, capture_test_environment, private_report_dir):
        annotations, _ = capture_test_environment
        cancelled = []

        class Runner:
            async def run(self, **kwargs):
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.append(True)

        result = await run_cell(lambda cwd: Runner(), scenario=capture_scenario, timeout_seconds=0.2)
        assert result.rows[0]["error"]["type"] == "airedale.experiment.RunTimeoutError" and cancelled == [True]
        summary = workspace_summary(annotations)
        assert summary["reason"] == "unsafe_platform" and summary["report"] == "none" and summary["run_failed"]
        assert not list(private_report_dir.iterdir())
