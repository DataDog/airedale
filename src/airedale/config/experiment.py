# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Experiment configuration parsing and validation."""

from __future__ import annotations

import json
import keyword
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from airedale.agent_env import DATADOG_PREFIXES, RESERVED_SET_NAMES, valid_entry
from airedale.config import ConfigError, read_toml_file
from airedale.config.gateway import _check_json_value
from airedale.tool_names import CANONICAL_TOOL_NAMES, is_valid_tool_rule
from airedale.types import ModelSpec


def _is_localhost_url(url: str) -> bool:
    """Return True if the URL's host is localhost or any loopback IP (v4/v6)."""
    import ipaddress
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


#: Scenario ``harness`` values. ``native`` selects the engine from the model
#: provider (Claude Agent SDK for ``anthropic``, Codex for ``openai``); ``pi``
#: runs every model of the scenario through the pi coding agent.
HARNESS_NATIVE = "native"
HARNESS_PI = "pi"
HARNESSES = (HARNESS_NATIVE, HARNESS_PI)

#: Scenario ``codex_sandbox`` values: the sandbox modes of the Codex CLI
#: (``--sandbox`` / ``sandbox_mode``). Only the Codex engine uses them.
CODEX_SANDBOX_READ_ONLY = "read-only"
CODEX_SANDBOX_WORKSPACE_WRITE = "workspace-write"
CODEX_SANDBOX_DANGER_FULL_ACCESS = "danger-full-access"
CODEX_SANDBOXES = (CODEX_SANDBOX_READ_ONLY, CODEX_SANDBOX_WORKSPACE_WRITE, CODEX_SANDBOX_DANGER_FULL_ACCESS)


@dataclass(frozen=True)
class McpServerConfig:
    """Configuration for an MCP server in a scenario.

    Mirrors the ``.mcp.json`` field model: ``type``/``command``/``args``/``env``/
    ``url``/``headers``. ``type`` is optional and inferred when omitted.

    - ``stdio`` transport: ``command`` (+ optional ``args``/``env``), launched
      directly by the agent SDK. ``url`` must not be set.
    - ``http`` transport: ``url`` (+ optional ``headers``). ``command``
      (+ optional ``args``/``env``) may additionally name a command used to
      auto-start the server when it is unreachable; in that case ``url`` MUST
      point at localhost.
    """

    name: str
    type: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    tool_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Resolve and validate the transport type from the provided fields."""
        object.__setattr__(self, "type", self._resolve_type())

    def _resolve_type(self) -> str:
        has_url = self.url is not None
        has_command = self.command is not None

        if self.type is not None and self.type not in ("stdio", "http"):
            raise ConfigError(f"MCP server '{self.name}' has unsupported type (expected 'stdio' or 'http')")

        if self.type is not None:
            resolved = self.type
        elif has_url:
            resolved = "http"
        elif has_command:
            resolved = "stdio"
        else:
            raise ConfigError(f"MCP server '{self.name}' must define 'url' (http) or 'command' (stdio)")

        if resolved == "stdio":
            if not has_command:
                raise ConfigError(f"MCP server '{self.name}' of type 'stdio' must define 'command'")
            if has_url:
                raise ConfigError(f"MCP server '{self.name}' of type 'stdio' must not define 'url'")
        else:  # http
            if self.url is None:
                raise ConfigError(f"MCP server '{self.name}' of type 'http' must define 'url'")
            if has_command and not _is_localhost_url(self.url):
                raise ConfigError(
                    f"MCP server '{self.name}' defines a managed start 'command' but 'url' "
                    f"'{self.url}' is not localhost"
                )

        if (self.args or self.env) and not has_command:
            raise ConfigError(f"MCP server '{self.name}' sets 'args'/'env' without a 'command'")

        return resolved

    @property
    def is_managed(self) -> bool:
        """True for http servers that carry a command used to auto-start them."""
        return self.type == "http" and self.command is not None


@dataclass(frozen=True)
class RestoreStep:
    """`git restore --source=<from_ref> -- <paths...>` inside the workspace."""

    from_ref: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class RemoveStep:
    """Delete files/dirs matching glob ``paths`` from the workspace."""

    paths: tuple[str, ...]


@dataclass(frozen=True)
class WriteStep:
    """Create/overwrite a file in the workspace.

    Exactly one of ``content`` (inline) or ``source_path`` (a file copied in,
    already resolved to an absolute path at load time) is set.
    """

    path: str
    content: str | None = None
    source_path: str | None = None


WorkdirStep = RestoreStep | RemoveStep | WriteStep


@dataclass(frozen=True)
class WorkdirCaptureConfig:
    """Limits for opt-in workspace capture."""

    max_bytes: int = 262144
    max_files: int = 200
    max_file_bytes: int = 65536
    exclude: tuple[str, ...] = ()


CAPTURE_STATUSES = ("ok", "partial", "error")
CAPTURE_REASONS = (
    "unsafe_platform",
    "unsafe_storage",
    "baseline_failed",
    "guard_incomplete",
    "git_unsafe",
    "git_failed",
    "changed_during_capture",
    "unreadable_paths",
    "timeout",
    "internal_error",
)
CAPTURE_TEXT_OMISSIONS = (
    "binary",
    "not_utf8",
    "too_large",
    "too_slow",
    "budget",
    "timeout",
    "credential_copy",
    "changed_during_capture",
    "unreadable",
    "no_text_change",
    "control_name",
    "deleted",
    "not_a_file",
)


def capture_envelope(
    capture: WorkdirCaptureConfig,
    *,
    mode: str,
    status: str,
    reason: str | None,
    truncated: bool,
    total_files: int,
    omitted_files: int,
) -> dict[str, Any]:
    """Build the fixed fields of a workspace capture."""
    return {
        "schema_version": 1,
        "mode": mode,
        "status": status,
        "reason": reason,
        "truncated": truncated,
        "total_files": total_files,
        "omitted_files": omitted_files,
        "limits": {
            "max_bytes": capture.max_bytes,
            "max_files": capture.max_files,
            "max_file_bytes": capture.max_file_bytes,
            "exclude": list(capture.exclude),
        },
    }


def capture_envelope_bound(capture: WorkdirCaptureConfig) -> int:
    """Return the reserved serialized size of an empty capture."""
    envelope = capture_envelope(
        capture,
        mode="files",
        status=max(CAPTURE_STATUSES, key=len),
        reason=max(CAPTURE_REASONS, key=len),
        truncated=False,
        total_files=10**20 - 1,
        omitted_files=10**20 - 1,
    )
    envelope["files"] = []
    return len(json.dumps(envelope, ensure_ascii=True))


@dataclass(frozen=True)
class WorkdirConfig:
    """Scenario working-directory configuration.

    ``repo`` is ``"self"`` (the git repo containing ``experiment.toml``), a git
    URL, or an absolute local path (local paths are resolved against the config
    dir at load time). ``None`` means start from an empty directory.
    """

    repo: str | None = None
    ref: str | None = None
    steps: tuple[WorkdirStep, ...] = ()
    capture: WorkdirCaptureConfig | None = None


@dataclass(frozen=True)
class EnvConfig:
    """Environment policy for an agent run."""

    allow: tuple[str, ...] = ("*",)
    deny: tuple[str, ...] = ()
    set: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ScenarioConfig:
    """Configuration for a scenario runtime.

    ``skills`` and ``mcp_servers`` hold values resolved from the top-level
    ``[skills]`` / ``[mcp_servers.<name>]`` registries (scenarios reference them
    by name). ``allowed_builtin_tools`` is ``None`` when the field is omitted,
    which means *all* built-in tools are allowed; an explicit empty tuple means
    no built-in tools are exposed.

    ``codex_sandbox``, ``codex_network_access`` and ``codex_keep_session`` apply
    to the Codex engine only; the Claude and pi engines ignore them.
    """

    name: str
    description: str | None = None
    system_prompt: str | None = None
    skills: tuple[str, ...] = ()
    allowed_builtin_tools: tuple[str, ...] | None = None
    max_turns: int | None = None
    effort: str | None = None
    mcp_servers: tuple[McpServerConfig, ...] = ()
    workdir: WorkdirConfig | None = None
    harness: str = HARNESS_NATIVE
    timeout_seconds: float | None = None
    env: EnvConfig = field(default_factory=EnvConfig)
    codex_sandbox: str = CODEX_SANDBOX_READ_ONLY
    codex_network_access: bool = False
    codex_keep_session: bool = False


@dataclass(frozen=True, kw_only=True)
class EvaluatorConfig:
    type: str
    name: str
    pass_threshold: float = 1.0
    report_only: bool = False

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "name": self.name,
            "pass_threshold": self.pass_threshold,
            "report_only": self.report_only,
        }


@dataclass(frozen=True, kw_only=True)
class RegexEvaluatorConfig(EvaluatorConfig):
    pattern: str

    def to_safe_dict(self) -> dict[str, Any]:
        return {**super().to_safe_dict(), "pattern": self.pattern}


@dataclass(frozen=True, kw_only=True)
class JsonMatchEvaluatorConfig(EvaluatorConfig):
    expected: Any
    mode: str = "subset"

    def to_safe_dict(self) -> dict[str, Any]:
        return {**super().to_safe_dict(), "expected": self.expected, "mode": self.mode}


@dataclass(frozen=True, kw_only=True)
class ToolCallsEvaluatorConfig(EvaluatorConfig):
    forbid: tuple[str, ...] = ()
    require: tuple[str, ...] = ()

    def to_safe_dict(self) -> dict[str, Any]:
        return {**super().to_safe_dict(), "forbid": list(self.forbid), "require": list(self.require)}


@dataclass(frozen=True, kw_only=True)
class LatencyEvaluatorConfig(EvaluatorConfig):
    max_ms: int

    def to_safe_dict(self) -> dict[str, Any]:
        return {**super().to_safe_dict(), "max_ms": self.max_ms}


@dataclass(frozen=True, kw_only=True)
class CommandEvaluatorConfig(EvaluatorConfig):
    run: tuple[str, ...]
    timeout_seconds: float = 300.0
    output_tail_bytes: int = 0

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            **super().to_safe_dict(),
            "run": list(self.run),
            "timeout_seconds": self.timeout_seconds,
            "output_tail_bytes": self.output_tail_bytes,
        }


@dataclass(frozen=True, kw_only=True)
class PythonEvaluatorConfig(EvaluatorConfig):
    file: str
    path: Path
    function: str

    def to_safe_dict(self) -> dict[str, Any]:
        return {**super().to_safe_dict(), "file": self.file, "function": self.function}


@dataclass(frozen=True)
class TaskConfig:
    """Configuration for an evaluation task."""

    id: str
    prompt: str
    criteria: tuple[str, ...] = ()
    description: str | None = None
    context: str | None = None
    latency_threshold_ms: int | None = None
    evaluators: tuple[EvaluatorConfig, ...] = ()

    def __post_init__(self) -> None:
        if not self.criteria and not any(not entry.report_only for entry in self.evaluators):
            if not self.evaluators:
                raise ConfigError(f"Task '{self.id}' must have at least one criterion")
            raise ConfigError(f"Task '{self.id}' must have at least one criterion or scored evaluator")
        seen: set[str] = set()
        for index, entry in enumerate(self.evaluators, 1):
            if not re.fullmatch(r"[A-Za-z0-9_-]+", entry.name) or entry.name in {
                "rubric_score",
                "decisions_rubric_score",
            }:
                raise ConfigError(f"Task '{self.id}' evaluator {index}: invalid or reserved name")
            if entry.name in seen:
                raise ConfigError(
                    f"Task '{self.id}' evaluator {index}: duplicate name '{entry.name}'; set a name on each"
                )
            seen.add(entry.name)


@dataclass(frozen=True)
class ExperimentConfig:
    """Complete experiment configuration."""

    project: str
    models: tuple[str, ...]
    scenarios: tuple[ScenarioConfig, ...]
    tasks: tuple[TaskConfig, ...]
    description: str | None = None
    judge_model: str = "anthropic/claude-sonnet-4-6"
    judge_type: str = "rubric"
    decisions_threshold: float | None = None
    runs: int = 1
    dataset_name: str | None = None
    defaults: dict[str, Any] | None = None
    config_path: Path | None = None

    @property
    def config_dir(self) -> Path:
        """Directory containing ``experiment.toml``; filesystem paths resolve here.

        Falls back to the current working directory when the config was not
        loaded from a file (e.g. synthesized in tests).
        """
        return self.config_path.parent if self.config_path is not None else Path.cwd()

    def __post_init__(self) -> None:
        """Validate configuration integrity."""
        if not self.models:
            raise ConfigError("Experiment must have at least one model")
        if not self.scenarios:
            raise ConfigError("Experiment must have at least one scenario")
        if not self.tasks:
            raise ConfigError("Experiment must have at least one task")

        # Validate all model specs can be parsed
        for model in self.models:
            try:
                ModelSpec.parse(model)
            except ValueError as e:
                raise ConfigError(f"Invalid model '{model}': {e}") from e

        # Validate judge configuration.
        try:
            ModelSpec.parse(self.judge_model)
        except ValueError as e:
            raise ConfigError(f"Invalid judge model '{self.judge_model}': {e}") from e
        if not isinstance(self.judge_type, str) or self.judge_type not in {"rubric", "decisions"}:
            raise ConfigError("judge_type must be 'rubric' or 'decisions'")
        if self.decisions_threshold is not None:
            if isinstance(self.decisions_threshold, bool) or not isinstance(self.decisions_threshold, (int, float)):
                raise ConfigError("decisions_threshold must be a number")
            if self.judge_type != "decisions":
                raise ConfigError("decisions_threshold requires judge_type = 'decisions'")
            if not 0 <= self.decisions_threshold <= 1:
                raise ConfigError("decisions_threshold must be between 0 and 1")


_SCENARIO_KEYS = {
    "env",
    "harness",
    "timeout_seconds",
    "description",
    "system_prompt",
    "skills",
    "allowed_builtin_tools",
    "max_turns",
    "effort",
    "mcp_servers",
    "workdir",
    "codex_sandbox",
    "codex_network_access",
    "codex_keep_session",
}
_DEFAULTS_KEYS = {
    "evaluators",
    "env",
    "harness",
    "timeout_seconds",
    "max_turns",
    "effort",
    "system_prompt",
    "skills",
    "allowed_builtin_tools",
    "mcp_servers",
    "workdir",
    "codex_sandbox",
    "codex_network_access",
    "codex_keep_session",
}
_WORKDIR_KEYS = {"repo", "ref", "steps", "capture"}
_RESTORE_STEP_KEYS = {"op", "from", "paths"}
_REMOVE_STEP_KEYS = {"op", "paths"}
_WRITE_STEP_KEYS = {"op", "path", "content", "source"}


def _looks_like_git_url(value: str) -> bool:
    """Return True for remote git sources (``scheme://...`` or ``user@host:path``)."""
    if "://" in value:
        return True
    return bool(re.match(r"^[\w.+-]+@[\w.-]+:", value))


def _git_toplevel(config_dir: Path) -> str | None:
    """Return the git toplevel containing ``config_dir``, or None if not a repo."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(config_dir), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    toplevel = result.stdout.strip()
    return toplevel or None


def _require_str_paths(value: Any, *, where: str) -> tuple[str, ...]:
    """Validate a non-empty list of string pathspecs."""
    if not isinstance(value, (list, tuple)) or not value:
        raise ConfigError(f"{where} 'paths' must be a non-empty list of strings")
    paths: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ConfigError(f"{where} 'paths' entries must be strings")
        paths.append(item)
    return tuple(paths)


def _validate_workspace_relative_path(path: str, *, where: str) -> None:
    """Reject absolute paths and ``..`` escapes for a workspace-relative path."""
    from pathlib import PurePosixPath

    if not path:
        raise ConfigError(f"{where} 'path' must be a non-empty string")
    pure = PurePosixPath(path)
    if pure.is_absolute() or Path(path).is_absolute():
        raise ConfigError(f"{where} 'path' must be relative to the workspace, got absolute '{path}'")
    if ".." in pure.parts:
        raise ConfigError(f"{where} 'path' must not escape the workspace with '..': '{path}'")


def _parse_workdir_step(name: str, index: int, raw: Any, *, config_dir: Path, has_repo: bool) -> WorkdirStep:
    """Parse and validate a single workdir step table."""
    where = f"Scenario '{name}' workdir step #{index + 1}"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a table")
    op = raw.get("op")
    if not isinstance(op, str):
        raise ConfigError(f"{where} must define a string 'op'")

    if op == "restore":
        unknown = set(raw.keys()) - _RESTORE_STEP_KEYS
        if unknown:
            raise ConfigError(f"{where} (restore) has unknown keys: {', '.join(sorted(unknown))}")
        if not has_repo:
            raise ConfigError(f"{where} uses 'restore' but the workdir has no 'repo' to restore from")
        from_ref = raw.get("from")
        if not isinstance(from_ref, str) or not from_ref:
            raise ConfigError(f"{where} (restore) must define a non-empty 'from' ref")
        paths = _require_str_paths(raw.get("paths"), where=f"{where} (restore)")
        return RestoreStep(from_ref=from_ref, paths=paths)

    if op == "remove":
        unknown = set(raw.keys()) - _REMOVE_STEP_KEYS
        if unknown:
            raise ConfigError(f"{where} (remove) has unknown keys: {', '.join(sorted(unknown))}")
        paths = _require_str_paths(raw.get("paths"), where=f"{where} (remove)")
        return RemoveStep(paths=paths)

    if op == "write":
        unknown = set(raw.keys()) - _WRITE_STEP_KEYS
        if unknown:
            raise ConfigError(f"{where} (write) has unknown keys: {', '.join(sorted(unknown))}")
        path = raw.get("path")
        if not isinstance(path, str):
            raise ConfigError(f"{where} (write) must define a string 'path'")
        _validate_workspace_relative_path(path, where=f"{where} (write)")
        has_content = "content" in raw
        has_source = "source" in raw
        if has_content == has_source:
            raise ConfigError(f"{where} (write) must define exactly one of 'content' or 'source'")
        if has_content:
            content = raw.get("content")
            if not isinstance(content, str):
                raise ConfigError(f"{where} (write) 'content' must be a string")
            return WriteStep(path=path, content=content, source_path=None)
        source = raw.get("source")
        if not isinstance(source, str):
            raise ConfigError(f"{where} (write) 'source' must be a string")
        source_path = str((config_dir / source).resolve())
        return WriteStep(path=path, content=None, source_path=source_path)

    raise ConfigError(f"{where} has unknown op '{op}' (expected 'restore', 'remove', or 'write')")


def _parse_capture(raw: Any, *, where: str) -> WorkdirCaptureConfig | None:
    if raw is None or raw is False:
        return None
    if raw is True:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} 'capture' must be a boolean or table")
    unknown = set(raw) - {"max_bytes", "max_files", "max_file_bytes", "exclude"}
    if unknown:
        raise ConfigError(f"{where} 'capture' has unknown keys: {', '.join(sorted(unknown))}")

    def limit(key: str, default: int, minimum: int, maximum: int) -> int:
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ConfigError(f"{where} 'capture.{key}' must be an integer from {minimum} to {maximum}")
        return value

    max_bytes = limit("max_bytes", 262144, 4096, 2000000)
    max_files = limit("max_files", 200, 1, 10000)
    max_file_bytes = limit("max_file_bytes", 65536, 1, max_bytes)
    raw_exclude = raw.get("exclude", [])
    if not isinstance(raw_exclude, list) or len(raw_exclude) > 64:
        raise ConfigError(f"{where} 'capture.exclude' must be a list of at most 64 paths")
    exclude: list[str] = []
    for item in raw_exclude:
        if not isinstance(item, str):
            raise ConfigError(f"{where} 'capture.exclude' entries must be paths")
        path = item.removeprefix("./").removesuffix("/")
        if (
            not path
            or path.startswith("/")
            or "\\" in path
            or "\0" in path
            or any(part in ("", ".", "..") for part in path.split("/"))
            or Path(path).is_absolute()
        ):
            raise ConfigError(f"{where} 'capture.exclude' contains an invalid path")
        try:
            path_bytes = path.encode("utf-8")
        except UnicodeEncodeError:
            raise ConfigError(f"{where} 'capture.exclude' contains an invalid path") from None
        if len(path_bytes) > 255:
            raise ConfigError(f"{where} 'capture.exclude' path exceeds 255 bytes")
        exclude.append(path)
    capture = WorkdirCaptureConfig(max_bytes, max_files, max_file_bytes, tuple(exclude))
    if capture_envelope_bound(capture) > max_bytes:
        raise ConfigError(f"{where} 'capture.exclude' exceeds the capture byte limit")
    return capture


def _parse_workdir(name: str, raw: Any, *, config_dir: Path) -> WorkdirConfig:
    """Parse and validate a scenario (or defaults) ``workdir`` block."""
    where = f"Scenario '{name}' workdir"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a table")
    unknown = set(raw.keys()) - _WORKDIR_KEYS
    if unknown:
        raise ConfigError(f"{where} has unknown keys: {', '.join(sorted(unknown))}")

    repo_raw = raw.get("repo")
    repo: str | None = None
    if repo_raw is not None:
        if not isinstance(repo_raw, str) or not repo_raw:
            raise ConfigError(f"{where} 'repo' must be a non-empty string")
        if repo_raw == "self":
            # Validate eagerly so dry-run also catches a config outside any repo.
            if _git_toplevel(config_dir) is None:
                raise ConfigError(f'{where} sets repo="self" but the config directory is not inside a git repository')
            repo = "self"
        elif _looks_like_git_url(repo_raw):
            repo = repo_raw
        else:
            repo = str((config_dir / repo_raw).resolve())

    ref = raw.get("ref")
    if ref is not None and not isinstance(ref, str):
        raise ConfigError(f"{where} 'ref' must be a string")

    raw_steps = raw.get("steps", [])
    if not isinstance(raw_steps, (list, tuple)):
        raise ConfigError(f"{where} 'steps' must be an array of tables")
    steps = tuple(
        _parse_workdir_step(name, index, step, config_dir=config_dir, has_repo=repo is not None)
        for index, step in enumerate(raw_steps)
    )

    capture = _parse_capture(raw.get("capture"), where=where)
    return WorkdirConfig(repo=repo, ref=ref, steps=steps, capture=capture)


def _parse_mcp_server(name: str, config: dict[str, Any]) -> McpServerConfig:
    """Parse MCP server config from TOML data."""
    return McpServerConfig(
        name=name,
        type=config.get("type"),
        command=config.get("command"),
        args=tuple(config.get("args", [])),
        env=config.get("env") or {},
        url=config.get("url"),
        headers=config.get("headers") or {},
        tool_names=tuple(config.get("tool_names", [])),
    )


def _resolve_skill_names(names: Any, registry: dict[str, str], *, where: str) -> tuple[str, ...]:
    """Resolve a list of skill names against the top-level ``[skills]`` registry."""
    if isinstance(names, dict):
        raise ConfigError(
            f"{where} 'skills' must be a list of names referencing the top-level [skills] table, not a table"
        )
    if not isinstance(names, (list, tuple)):
        raise ConfigError(f"{where} 'skills' must be a list of skill names")
    resolved: list[str] = []
    for name in names:
        if not isinstance(name, str):
            raise ConfigError(f"{where} 'skills' entries must be skill names (strings)")
        if name not in registry:
            raise ConfigError(
                f"{where} references unknown skill '{name}'; skills must be defined once under the "
                f"top-level [skills] table and referenced by name"
            )
        resolved.append(registry[name])
    return tuple(resolved)


def _resolve_mcp_server_names(
    names: Any, registry: dict[str, McpServerConfig], *, where: str
) -> tuple[McpServerConfig, ...]:
    """Resolve a list of server names against the top-level ``[mcp_servers]`` registry."""
    if isinstance(names, dict):
        raise ConfigError(
            f"{where} 'mcp_servers' must be a list of names referencing top-level "
            f"[mcp_servers.<name>] blocks, not an inline table"
        )
    if not isinstance(names, (list, tuple)):
        raise ConfigError(f"{where} 'mcp_servers' must be a list of MCP server names")
    resolved: list[McpServerConfig] = []
    for name in names:
        if not isinstance(name, str):
            raise ConfigError(f"{where} 'mcp_servers' entries must be server names (strings)")
        if name not in registry:
            raise ConfigError(
                f"{where} references unknown MCP server '{name}'; MCP servers must be defined once under "
                f"top-level [mcp_servers.<name>] blocks and referenced by name"
            )
        resolved.append(registry[name])
    return tuple(resolved)


def _parse_timeout_seconds(value: object, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where} timeout_seconds must be a finite number greater than 0")
    try:
        seconds = float(value)
    except OverflowError:
        raise ConfigError(f"{where} timeout_seconds must be a finite number greater than 0") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ConfigError(f"{where} timeout_seconds must be a finite number greater than 0")
    return seconds


def _parse_codex_sandbox(value: object, where: str) -> str:
    if not isinstance(value, str) or value not in CODEX_SANDBOXES:
        expected = ", ".join(f'"{name}"' for name in CODEX_SANDBOXES)
        raise ConfigError(f"{where} codex_sandbox must be one of: {expected}")
    return value


def _parse_codex_network_access(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} codex_network_access must be true or false")
    return value


def _parse_codex_keep_session(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} codex_keep_session must be true or false")
    return value


def _parse_env_table(raw: Any, where: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} env must be a table")
    unknown = set(raw) - {"allow", "deny", "set"}
    if unknown:
        raise ConfigError(f"{where} env has unknown keys: {', '.join(sorted(unknown))}")
    for key in ("allow", "deny"):
        if key not in raw:
            continue
        entries = raw[key]
        if not isinstance(entries, list) or any(
            not isinstance(entry, str) or not valid_entry(entry) for entry in entries
        ):
            raise ConfigError(f"{where} env {key} must contain valid names or prefixes")
        if key == "allow" and any(
            entry.endswith("*") and entry.upper().startswith(DATADOG_PREFIXES) for entry in entries
        ):
            raise ConfigError(f"{where} env allow cannot contain Datadog prefixes")
    values = raw.get("set", {})
    if not isinstance(values, dict):
        raise ConfigError(f"{where} env set must be a table")
    seen: set[str] = set()
    for name, value in values.items():
        if not valid_entry(name, pattern=False) or name.upper() in RESERVED_SET_NAMES or name.upper() in seen:
            raise ConfigError(f"{where} env set has an invalid or reserved name: {name}")
        if not isinstance(value, str) or "\x00" in value:
            raise ConfigError(f"{where} env set values must be strings without NUL")
        seen.add(name.upper())
    return raw


def _parse_scenario(
    name: str,
    config: dict[str, Any],
    defaults: dict[str, Any],
    skill_registry: dict[str, str],
    mcp_registry: dict[str, McpServerConfig],
    *,
    config_dir: Path,
) -> ScenarioConfig:
    """Parse scenario config from TOML data, applying defaults.

    A scenario that sets a list/table field (``skills``, ``allowed_builtin_tools``,
    ``mcp_servers``, ``system_prompt``) overrides the corresponding ``[defaults]``
    value entirely; values are never merged.
    """
    unknown = set(config.keys()) - _SCENARIO_KEYS
    if unknown:
        raise ConfigError(f"Scenario '{name}' has unknown keys: {', '.join(sorted(unknown))}")

    where = f"Scenario '{name}'"
    default_env = _parse_env_table(defaults.get("env", {}), "[defaults]")
    scenario_env = _parse_env_table(config.get("env", {}), where)
    env = EnvConfig(
        allow=tuple(scenario_env.get("allow", default_env.get("allow", ["*"]))),
        deny=tuple(scenario_env.get("deny", default_env.get("deny", []))),
        set=dict(scenario_env.get("set", default_env.get("set", {}))),
    )
    timeout_raw = config["timeout_seconds"] if "timeout_seconds" in config else defaults.get("timeout_seconds")
    timeout_seconds = _parse_timeout_seconds(timeout_raw, where) if timeout_raw is not None else None

    # Scenario value wins entirely when present; otherwise fall back to defaults.
    skill_names = config["skills"] if "skills" in config else defaults.get("skills", [])
    skills = _resolve_skill_names(skill_names, skill_registry, where=where)

    server_names = config["mcp_servers"] if "mcp_servers" in config else defaults.get("mcp_servers", [])
    mcp_servers = _resolve_mcp_server_names(server_names, mcp_registry, where=where)

    system_prompt = config["system_prompt"] if "system_prompt" in config else defaults.get("system_prompt")

    # ``None`` (omitted everywhere) means "all built-in tools allowed"; an explicit
    # list (including empty) is an exact allow-list.
    if "allowed_builtin_tools" in config:
        allowed = tuple(config["allowed_builtin_tools"])
    elif "allowed_builtin_tools" in defaults:
        allowed = tuple(defaults["allowed_builtin_tools"])
    else:
        allowed = None

    max_turns = config.get("max_turns") or defaults.get("max_turns")
    effort = config.get("effort") or defaults.get("effort")

    harness = config["harness"] if "harness" in config else defaults.get("harness", HARNESS_NATIVE)
    if harness not in HARNESSES:
        raise ConfigError(f"{where} has unknown harness {harness!r}; expected one of: {', '.join(HARNESSES)}")

    # Scenario workdir wins entirely over the [defaults] workdir (no merge).
    workdir_raw = config["workdir"] if "workdir" in config else defaults.get("workdir")
    workdir = _parse_workdir(name, workdir_raw, config_dir=config_dir) if workdir_raw is not None else None
    if workdir is not None and workdir.capture is not None:
        from airedale.skills import _derive_skill_name

        paths = (
            *workdir.capture.exclude,
            ".dd-ai-devx-codex-home",
            *(f".claude/skills/{_derive_skill_name(Path(skill).name)}" for skill in skills),
        )
        pathspec_bytes = sum(len(f":(exclude,icase,literal){path}".encode()) for path in paths)
        if pathspec_bytes > 16384:
            raise ConfigError(f"{where} workdir capture exclusion pathspecs exceed 16 KiB")

    codex_sandbox = _parse_codex_sandbox(
        config["codex_sandbox"]
        if "codex_sandbox" in config
        else defaults.get("codex_sandbox", CODEX_SANDBOX_READ_ONLY),
        where,
    )
    codex_network_access = _parse_codex_network_access(
        config["codex_network_access"]
        if "codex_network_access" in config
        else defaults.get("codex_network_access", False),
        where,
    )
    # Codex has a network switch only for the workspace-write sandbox
    # (`sandbox_workspace_write.network_access`); danger-full-access does not restrict the network.
    if codex_network_access and codex_sandbox != CODEX_SANDBOX_WORKSPACE_WRITE:
        raise ConfigError(
            f'{where} sets codex_network_access = true, which requires codex_sandbox = "{CODEX_SANDBOX_WORKSPACE_WRITE}" '
            f'(got "{codex_sandbox}")'
        )
    codex_keep_session = _parse_codex_keep_session(
        config["codex_keep_session"] if "codex_keep_session" in config else defaults.get("codex_keep_session", False),
        where,
    )

    return ScenarioConfig(
        name=name,
        description=config.get("description"),
        system_prompt=system_prompt,
        skills=skills,
        allowed_builtin_tools=allowed,
        max_turns=max_turns,
        effort=effort,
        mcp_servers=mcp_servers,
        workdir=workdir,
        harness=harness,
        timeout_seconds=timeout_seconds,
        codex_sandbox=codex_sandbox,
        codex_network_access=codex_network_access,
        codex_keep_session=codex_keep_session,
        env=env,
    )


_TASK_KEYS = {"prompt", "criteria", "description", "context", "latency_threshold_ms", "evaluators"}


def _parse_evaluators(
    raw: Any, where: str, *, config_dir: Path, latency_limit: Any = None, defaults: bool = False
) -> tuple[EvaluatorConfig, ...]:
    if not isinstance(raw, list):
        raise ConfigError(f"{where} evaluators must be an array of tables")
    entries: list[EvaluatorConfig] = []
    for index, item in enumerate(raw, 1):
        prefix = f"{where} evaluator {index}"
        if not isinstance(item, dict):
            raise ConfigError(f"{prefix}: entry must be a table")
        kind = item.get("type")
        kinds = {
            "regex": {"pattern"},
            "json_match": {"expected", "mode"},
            "tool_calls": {"forbid", "require"},
            "latency": {"max_ms"},
            "command": {"run", "timeout_seconds", "output_tail_bytes"},
            "python": {"file", "function"},
        }
        if not isinstance(kind, str) or kind not in kinds:
            raise ConfigError(
                f"{prefix}: unknown evaluator type {kind!r} "
                "(supported: command, json_match, latency, python, regex, tool_calls)"
            )
        label = item.get("name", kind)
        if (
            not isinstance(label, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", label)
            or label in {"rubric_score", "decisions_rubric_score"}
        ):
            raise ConfigError(f"{prefix}: name is invalid or reserved")
        prefix += f" ('{label}')"
        unknown = set(item) - {"type", "name", "pass_threshold", "report_only"} - kinds[kind]
        if unknown:
            raise ConfigError(f"{prefix}: unknown keys: {', '.join(sorted(unknown))}")
        threshold = item.get("pass_threshold", 1.0)
        if isinstance(threshold, bool) or not isinstance(threshold, int | float) or not 0 <= threshold <= 1:
            raise ConfigError(f"{prefix}: pass_threshold must be a number between 0 and 1")
        report_only = item.get("report_only", False)
        if not isinstance(report_only, bool):
            raise ConfigError(f"{prefix}: report_only must be a boolean")
        common: dict[str, Any] = {
            "type": kind,
            "name": label,
            "pass_threshold": float(threshold),
            "report_only": report_only,
        }
        if kind == "regex":
            pattern = item.get("pattern")
            if not isinstance(pattern, str):
                raise ConfigError(f"{prefix}: pattern must be a string")
            try:
                re.compile(pattern)
            except (re.error, OverflowError) as exc:
                raise ConfigError(f"{prefix}: pattern is not a valid regular expression") from exc
            entries.append(RegexEvaluatorConfig(**common, pattern=pattern))
        elif kind == "json_match":
            if "expected" not in item or item["expected"] == {}:
                raise ConfigError(f"{prefix}: expected must be present and not an empty table")
            _check_json_value(item["expected"], f"{prefix}: expected")
            mode = item.get("mode", "subset")
            if mode not in ("subset", "exact"):
                raise ConfigError(f"{prefix}: mode must be subset or exact")
            entries.append(JsonMatchEvaluatorConfig(**common, expected=item["expected"], mode=mode))
        elif kind == "tool_calls":
            rules = []
            for key in ("forbid", "require"):
                value = item.get(key, [])
                if not isinstance(value, list) or any(not isinstance(v, str) or not v or "*" in v[:-1] for v in value):
                    raise ConfigError(f"{prefix}: {key} must be a list of non-empty names with an optional trailing *")
                for rule in value:
                    if not is_valid_tool_rule(rule):
                        names = ", ".join(sorted(CANONICAL_TOOL_NAMES))
                        raise ConfigError(
                            f"{prefix}: {key} entry '{rule}' is not a canonical tool name (canonical names: {names})"
                        )
                rules.append(tuple(value))
            if not any(rules):
                raise ConfigError(f"{prefix}: forbid or require must be non-empty")
            entries.append(ToolCallsEvaluatorConfig(**common, forbid=rules[0], require=rules[1]))
        elif kind == "command":
            run = item.get("run")
            if not isinstance(run, list) or not run or any(not isinstance(v, str) or not v or "\0" in v for v in run):
                raise ConfigError(f"{prefix}: run must be a non-empty array of non-empty strings without NUL")
            timeout = item.get("timeout_seconds", 300.0)
            if isinstance(timeout, bool) or not isinstance(timeout, int | float) or not 0 < timeout <= 3600:
                raise ConfigError(f"{prefix}: timeout_seconds must be a number in (0, 3600]")
            tail = item.get("output_tail_bytes", 0)
            if isinstance(tail, bool) or not isinstance(tail, int) or not 0 <= tail <= 16384:
                raise ConfigError(f"{prefix}: output_tail_bytes must be an integer in [0, 16384]")
            entries.append(
                CommandEvaluatorConfig(**common, run=tuple(run), timeout_seconds=float(timeout), output_tail_bytes=tail)
            )
        elif kind == "python":
            file = item.get("file")
            if not isinstance(file, str) or not file or not file.endswith(".py"):
                raise ConfigError(f"{prefix}: file must name an existing .py file")
            try:
                path = (config_dir / file).resolve()
                valid_file = path.is_file()
            except (OSError, ValueError, RuntimeError):
                raise ConfigError(f"{prefix}: file must name an existing .py file") from None
            if not valid_file:
                raise ConfigError(f"{prefix}: file must name an existing .py file")
            function = item.get("function")
            if not isinstance(function, str) or not function.isidentifier() or keyword.iskeyword(function):
                raise ConfigError(f"{prefix}: function must be a Python identifier that is not a keyword")
            entries.append(PythonEvaluatorConfig(**common, file=file, path=path, function=function))
        else:
            limit = item.get("max_ms", latency_limit)
            if limit is None and defaults:
                continue
            if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
                raise ConfigError(f"{prefix}: max_ms must be a positive integer")
            entries.append(LatencyEvaluatorConfig(**common, max_ms=limit))
    return tuple(entries)


def _parse_task(task_id: str, config: dict[str, Any], defaults: dict[str, Any], *, config_dir: Path) -> TaskConfig:
    """Parse one ``[tasks.<id>]`` block; the table key supplies the task id."""
    unknown = set(config.keys()) - _TASK_KEYS
    if unknown:
        raise ConfigError(f"Task '{task_id}' has unknown keys: {', '.join(sorted(unknown))}")
    if "prompt" not in config:
        raise ConfigError(f"Task '{task_id}' missing required 'prompt' field")
    evaluators = _parse_evaluators(
        config.get("evaluators", defaults.get("evaluators", [])),
        f"Task '{task_id}'",
        config_dir=config_dir,
        latency_limit=config.get("latency_threshold_ms"),
    )
    if not config.get("criteria") and not evaluators:
        raise ConfigError(f"Task '{task_id}' must have at least one criterion")
    if evaluators and "criteria" in config:
        criteria = config["criteria"]
        if not isinstance(criteria, list) or any(not isinstance(value, str) for value in criteria):
            raise ConfigError(f"Task '{task_id}' criteria must be a list of strings")

    return TaskConfig(
        id=task_id,
        description=config.get("description"),
        prompt=config["prompt"],
        context=config.get("context"),
        criteria=tuple(config.get("criteria", ())),
        latency_threshold_ms=config.get("latency_threshold_ms"),
        evaluators=evaluators,
    )


def load_experiment(path: str | Path) -> ExperimentConfig:
    """Load and validate an experiment configuration from a TOML file."""
    config_path = Path(path).resolve()
    config_dir = config_path.parent
    data = read_toml_file(path)

    # Check for unknown top-level keys
    known_keys = {
        "project",
        "description",
        "models",
        "judge_model",
        "judge_type",
        "decisions_threshold",
        "runs",
        "dataset_name",
        "defaults",
        "skills",
        "mcp_servers",
        "scenarios",
        "tasks",
    }
    unknown_keys = set(data.keys()) - known_keys
    if unknown_keys:
        raise ConfigError(f"Unknown top-level keys: {', '.join(sorted(unknown_keys))}")

    # Required fields
    if "project" not in data:
        raise ConfigError("Missing required 'project' field")
    if "models" not in data:
        raise ConfigError("Missing required 'models' field")
    if "scenarios" not in data:
        raise ConfigError("Missing required 'scenarios' field")
    if "tasks" not in data:
        raise ConfigError("Missing required 'tasks' field")

    defaults = data.get("defaults", {})
    unknown_defaults = set(defaults.keys()) - _DEFAULTS_KEYS
    if unknown_defaults:
        raise ConfigError(f"Unknown [defaults] keys: {', '.join(sorted(unknown_defaults))}")
    _parse_env_table(defaults.get("env", {}), "[defaults]")
    _parse_evaluators(defaults.get("evaluators", []), "[defaults]", config_dir=config_dir, defaults=True)
    defaults.setdefault("max_turns", 64)
    defaults.setdefault("effort", "medium")
    if "timeout_seconds" in defaults:
        defaults["timeout_seconds"] = _parse_timeout_seconds(defaults["timeout_seconds"], "[defaults]")
    if "codex_sandbox" in defaults:
        _parse_codex_sandbox(defaults["codex_sandbox"], "[defaults]")
    if "codex_network_access" in defaults:
        _parse_codex_network_access(defaults["codex_network_access"], "[defaults]")
    if "codex_keep_session" in defaults:
        _parse_codex_keep_session(defaults["codex_keep_session"], "[defaults]")

    # Parse the top-level shared registries referenced by name from scenarios.
    # Filesystem paths in the config (skill dirs) resolve relative to the config
    # file's directory, never the process CWD, so a relative path like
    # "./skills/apm" works regardless of where the tool is invoked from.
    skill_registry: dict[str, str] = {}
    for skill_name, skill_path in data.get("skills", {}).items():
        if not isinstance(skill_path, str):
            raise ConfigError(f"Skill '{skill_name}' must map to a directory path (string)")
        skill_registry[skill_name] = str((config_dir / skill_path).resolve())

    mcp_registry: dict[str, McpServerConfig] = {}
    for server_name, server_config in data.get("mcp_servers", {}).items():
        mcp_registry[server_name] = _parse_mcp_server(server_name, server_config)

    # Parse scenarios
    scenarios = []
    for scenario_name, scenario_config in data["scenarios"].items():
        scenarios.append(
            _parse_scenario(
                scenario_name, scenario_config, defaults, skill_registry, mcp_registry, config_dir=config_dir
            )
        )

    # Parse tasks. The `tasks` table is keyed by task id ([tasks.<id>]); TOML
    # forbids duplicate keys, so ids are unique by construction.
    if not isinstance(data["tasks"], dict):
        raise ConfigError("'tasks' must be a table keyed by id ([tasks.<id>]), not an array of tables")
    tasks = []
    for task_id, task_config in data["tasks"].items():
        tasks.append(_parse_task(task_id, task_config, defaults, config_dir=config_dir))

    dataset_name = data.get("dataset_name")
    if dataset_name is None:
        dataset_name = data["project"]

    return ExperimentConfig(
        project=data["project"],
        description=data.get("description"),
        models=tuple(data["models"]),
        judge_model=data.get("judge_model", "anthropic/claude-sonnet-4-6"),
        judge_type=data.get("judge_type", "rubric"),
        decisions_threshold=data.get("decisions_threshold"),
        runs=data.get("runs", 1),
        dataset_name=dataset_name,
        defaults=defaults,
        scenarios=tuple(scenarios),
        tasks=tuple(tasks),
        config_path=config_path,
    )
