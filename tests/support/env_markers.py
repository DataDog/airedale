# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json

GATEWAY_NAME = "AIREDALE_TEST_GATEWAY_KEY"
MARKER_PREFIX = "airedale-test-credential-"
DATADOG_NAMES = ("DD_API_KEY", "DD_APP_KEY", "dd_test_key", "DATADOG_MARKER", "_DD_MARKER")
PROVIDER_NAMES = {
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"),
    "openai": ("OPENAI_API_KEY", "CODEX_API_KEY"),
}


def markers(provider: str) -> dict[str, str]:
    other = "openai" if provider == "anthropic" else "anthropic"
    return {name: MARKER_PREFIX + name for name in (*DATADOG_NAMES, GATEWAY_NAME, *PROVIDER_NAMES[other])}


def seed(monkeypatch, provider: str) -> dict[str, str]:
    values = markers(provider)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


def assert_hidden(record, values: dict[str, str]) -> None:
    serialized = json.dumps(record)
    for name, value in values.items():
        assert name.upper() not in serialized.upper()
        assert value not in serialized
