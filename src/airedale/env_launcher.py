# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Start an agent CLI with a filtered environment."""

from __future__ import annotations

import importlib.metadata
import json
import os
import sys

from airedale.agent_env import LAUNCH_VARIABLE, EnvRules, identity, inherited, valid_entry


def _strings(value: object, *, patterns: bool = False) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not valid_entry(item, pattern=patterns) for item in value
    ):
        raise ValueError
    return value


def _read_spec(raw: str) -> tuple[list[str], set[str], EnvRules]:
    if len(raw) > 32000:
        raise ValueError
    spec = json.loads(raw)
    if not isinstance(spec, dict) or set(spec) != {"version", "target", "keep", "rules"}:
        raise ValueError
    if spec["version"] != importlib.metadata.version("airedale"):
        raise ValueError
    target = spec["target"]
    if (
        not isinstance(target, list)
        or not target
        or any(not isinstance(item, str) or "\x00" in item for item in target)
    ):
        raise ValueError
    if not os.path.isabs(target[0]):
        raise ValueError
    rules = spec["rules"]
    if not isinstance(rules, dict) or set(rules) != {"allow", "deny", "always_remove"}:
        raise ValueError
    allow = _strings(rules["allow"], patterns=True)
    deny = _strings(rules["deny"], patterns=True)
    removed = _strings(rules["always_remove"])
    keep = _strings(spec["keep"])
    windows = os.name == "nt"
    return (
        target,
        {identity(name, windows=windows) for name in keep},
        EnvRules(tuple(allow), tuple(deny), tuple(n.upper() for n in removed)),
    )


def main() -> int:
    try:
        raw = os.environ.get(LAUNCH_VARIABLE)
        if raw is None:
            raise ValueError
        target, keep, rules = _read_spec(raw)
        windows = os.name == "nt"
        env = {
            name: value
            for name, value in os.environ.items()
            if name != LAUNCH_VARIABLE
            and (identity(name, windows=windows) in keep or inherited(name, rules, windows=windows))
        }
        os.execve(target[0], [*target, *sys.argv[1:]], env)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        print("agent environment launcher: invalid spec or target", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
