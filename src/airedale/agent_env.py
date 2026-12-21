# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Shared rules for agent subprocess environments."""

from __future__ import annotations

import importlib.metadata
import json
import os
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

NATIVE_API_KEY_ENVS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
PROVIDER_CREDENTIALS = {
    "anthropic": frozenset(
        {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"}
    ),
    "openai": frozenset({"OPENAI_API_KEY", "CODEX_API_KEY"}),
}
DATADOG_PREFIXES = ("DD_", "DATADOG_", "_DD_")
PI_SESSION_NAMES = frozenset(
    {
        "PI_CODING_AGENT_DIR",
        "PI_CODING_AGENT_SESSION_DIR",
        "PI_SESSION_ID",
        "PI_SESSION_FILE",
        "PI_PROVIDER",
        "PI_MODEL",
        "PI_REASONING_LEVEL",
        "PI_CODING_AGENT",
        "PI_OFFLINE",
        "PI_TELEMETRY",
        "PI_SKIP_VERSION_CHECK",
    }
)
CLAUDE_RUNTIME_NAMES = frozenset({"CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION", "PWD"})
WINDOWS_REQUIRED_NAMES = frozenset({"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"})
SHELL_START_NAMES = frozenset({"PWD", "SHLVL"})
LAUNCH_VARIABLE = "AIREDALE_ENV_LAUNCH"
RESERVED_SET_NAMES = frozenset().union(
    *PROVIDER_CREDENTIALS.values(),
    PI_SESSION_NAMES,
    CLAUDE_RUNTIME_NAMES,
    {
        LAUNCH_VARIABLE,
        "CODEX_HOME",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_CUSTOM_HEADERS",
        "OPENAI_BASE_URL",
        "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE",
    },
)


def identity(name: str, *, windows: bool) -> str:
    return name.upper() if windows else name


def sdk_environment(
    set_values: Mapping[str, str], runner_values: Mapping[str, str], *, windows: bool
) -> dict[str, str]:
    return {
        identity(name, windows=windows): value
        for values in (set_values, runner_values)
        for name, value in values.items()
    }


def valid_entry(entry: str, *, pattern: bool = True) -> bool:
    return (
        bool(entry)
        and "=" not in entry
        and "\x00" not in entry
        and ("*" not in entry or (pattern and entry.count("*") == 1 and entry.endswith("*")))
    )


def matches(name: str, entry: str) -> bool:
    name, entry = name.upper(), entry.upper()
    return name.startswith(entry[:-1]) if entry.endswith("*") else name == entry


@dataclass(frozen=True)
class EnvRules:
    allow: tuple[str, ...] = ("*",)
    deny: tuple[str, ...] = ()
    always_remove: tuple[str, ...] = ()


def inherited(name: str, rules: EnvRules, *, windows: bool) -> bool:
    upper = name.upper()
    if upper in rules.always_remove:
        return False
    if windows and upper in WINDOWS_REQUIRED_NAMES:
        return True
    if any(matches(name, entry) for entry in rules.deny):
        return False
    if upper.startswith(DATADOG_PREFIXES):
        return any("*" not in entry and matches(name, entry) for entry in rules.allow)
    return any(matches(name, entry) for entry in rules.allow)


def rules_for_run(
    *,
    provider: str,
    gateway_credential: bool,
    gateway_names: Sequence[str],
    pi: bool,
    allow: Sequence[str] = ("*",),
    deny: Sequence[str] = (),
) -> EnvRules:
    credentials = set().union(*PROVIDER_CREDENTIALS.values())
    own = PROVIDER_CREDENTIALS.get(provider, frozenset())
    removed = credentials if gateway_credential else credentials - own
    removed.update(name.upper() for name in gateway_names if gateway_credential or name.upper() not in own)
    if pi:
        removed.update(PI_SESSION_NAMES)
    return EnvRules(tuple(allow), tuple(deny), tuple(sorted(removed)))


@dataclass(frozen=True)
class EnvReport:
    passed: tuple[str, ...]
    removed: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedEnv:
    env: dict[str, str]
    rules: EnvRules
    keep: tuple[str, ...]
    report: EnvReport


def resolve(
    parent: Mapping[str, str],
    *,
    provider: str,
    gateway_credential: bool = False,
    gateway_names: Sequence[str] = (),
    pi: bool = False,
    allow: Sequence[str] = ("*",),
    deny: Sequence[str] = (),
    set_values: Mapping[str, str] | None = None,
    runner_values: Mapping[str, str] | None = None,
    windows: bool | None = None,
    runtime_names: Sequence[str] = (),
) -> ResolvedEnv:
    windows = os.name == "nt" if windows is None else windows
    set_values = set_values or {}
    if {name.upper() for name in set_values} & {name.upper() for name in gateway_names}:
        raise ValueError("environment set name conflicts with a gateway key name")
    rules = rules_for_run(
        provider=provider,
        gateway_credential=gateway_credential,
        gateway_names=gateway_names,
        pi=pi,
        allow=allow,
        deny=deny,
    )
    # Shell wrappers for long or spaced interpreter paths add environment names.
    absent = SHELL_START_NAMES - {name.upper() for name in parent}
    rules = EnvRules(rules.allow, rules.deny, tuple(sorted({*rules.always_remove, *absent})))
    env = {
        identity(name, windows=windows): value
        for name, value in parent.items()
        if inherited(name, rules, windows=windows)
    }
    for values in (set_values, runner_values or {}):
        env.update((identity(name, windows=windows), value) for name, value in values.items())
    keep = {identity(name, windows=windows) for values in (set_values, runner_values or {}) for name in values}
    keep.update(identity(name, windows=windows) for name in runtime_names)
    removed = {identity(name, windows=windows) for name in parent} - env.keys() - keep
    return ResolvedEnv(env, rules, tuple(sorted(keep)), EnvReport(tuple(sorted(env)), tuple(sorted(removed))))


def find_launcher(*, windows: bool | None = None) -> tuple[Path, str] | None:
    windows = os.name == "nt" if windows is None else windows
    filename = "airedale-env-launcher.exe" if windows else "airedale-env-launcher"
    try:
        files = importlib.metadata.distribution("airedale").files or ()
        for entry in files:
            if entry.name.lower() == filename.lower():
                candidate = Path(entry.locate())
                if candidate.is_file():
                    return candidate.resolve(), "distribution"
    except importlib.metadata.PackageNotFoundError:
        pass
    candidates = [(Path(sys.executable).parent / filename, "executable")]
    scripts = sysconfig.get_path("scripts")
    if scripts:
        candidates.append((Path(scripts) / filename, "scripts"))
    try:
        user_scripts = sysconfig.get_path("scripts", scheme="nt_user" if windows else "posix_user")
    except KeyError:
        user_scripts = None
    if user_scripts:
        candidates.append((Path(user_scripts) / filename, "user"))
    for candidate, source in candidates:
        if candidate.is_file():
            return candidate.resolve(), source
    return None


def launch_spec(*, version: str, target: Sequence[str], keep: Sequence[str], rules: EnvRules) -> str:
    result = json.dumps(
        {
            "version": version,
            "target": list(target),
            "keep": list(keep),
            "rules": {"allow": rules.allow, "deny": rules.deny, "always_remove": rules.always_remove},
        },
        separators=(",", ":"),
    )
    if len(result) > 32000:
        raise ValueError("agent environment launch spec exceeds the size limit")
    return result
