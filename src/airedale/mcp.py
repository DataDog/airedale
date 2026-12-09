# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""MCP server specifications and runtime metadata for provider agent SDKs."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import selectors
import signal
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TextIO

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamablehttp_client

from airedale.safe_log import ensure_mcp_log_guard, exception_summary

if TYPE_CHECKING:
    from pathlib import Path

    from claude_agent_sdk.types import McpServerConfig

    from airedale.config.experiment import McpServerConfig as McpServerConfigExperiment

logger = logging.getLogger(__name__)

# The SDK logs data that servers sent (invalid output, the parameters of a request it does not support): hide it.
ensure_mcp_log_guard()

# Constants for managed MCP server start/health
MANAGED_MCP_HEALTH_TIMEOUT_SECONDS = 30.0
MANAGED_MCP_HEALTH_POLL_SECONDS = 0.5
MANAGED_MCP_HEALTH_PROBE_TIMEOUT_SECONDS = 2.0
# Grace period for a managed server to exit after SIGTERM before we SIGKILL it.
MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS = 3.0
MCP_TOOL_METADATA_TIMEOUT_SECONDS = 10.0
# How much of a managed server's stdout/stderr we retain for diagnostics. The
# pipes are drained continuously (see ``ManagedMcpServer._drain``) so the OS
# pipe buffer can never fill and wedge the child; we keep only a bounded tail
# of recent output for error reporting.
MANAGED_MCP_OUTPUT_TAIL_BYTES = 64 * 1024
MANAGED_MCP_DRAIN_CHUNK_BYTES = 4096


# Pi accepts only these characters in MCP server names (see pi docs/mcp.md).
PI_MCP_SERVER_NAME_RE = re.compile(r"[A-Za-z0-9_-]+")
_PI_TOOL_NAME_SAFE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")
PI_MAX_TOOL_NAME_LENGTH = 64


@dataclass(frozen=True)
class McpServerSpec:
    """MCP server configuration passed through to provider agent SDKs."""

    name: str
    type: str | None = None
    url: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    tool_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Infer the transport type from the fields when not given explicitly."""
        if not self.type:
            object.__setattr__(self, "type", "stdio" if self.command and not self.url else "http")

    @classmethod
    def from_config(cls, config: McpServerConfigExperiment) -> McpServerSpec:
        """Build a server spec from an experiment config."""
        return cls(
            name=config.name,
            type=config.type,
            url=config.url,
            command=config.command,
            args=config.args,
            env=config.env or {},
            headers=config.headers or {},
            tool_names=config.tool_names,
        )

    @property
    def is_managed(self) -> bool:
        """True for http servers that carry a command used to auto-start them."""
        return self.type == "http" and self.command is not None

    def _require_url(self) -> str:
        """Return the ``url`` of an http server, or raise when it is missing."""
        if self.url is None:
            raise ValueError(f"MCP server {self.name!r} of type 'http' has no 'url'")
        return self.url

    def _require_command(self) -> str:
        """Return the ``command`` of a stdio server, or raise when it is missing."""
        if self.command is None:
            raise ValueError(f"MCP server {self.name!r} of type 'stdio' has no 'command'")
        return self.command

    def merged_headers(self, trace_headers: Mapping[str, str]) -> dict[str, str]:
        """Merge static MCP headers with per-run distributed-tracing headers."""
        headers = dict(self.headers)
        headers.update(trace_headers)
        return headers

    def to_claude_config(self, trace_headers: Mapping[str, str]) -> McpServerConfig:
        """Render this spec as a Claude Agent SDK MCP server config."""
        if self.type == "http":
            from claude_agent_sdk.types import McpHttpServerConfig

            return McpHttpServerConfig(type="http", url=self._require_url(), headers=self.merged_headers(trace_headers))
        if self.type == "stdio":
            from claude_agent_sdk.types import McpStdioServerConfig

            return McpStdioServerConfig(
                type="stdio", command=self._require_command(), args=list[str](self.args), env=dict[str, str](self.env)
            )
        raise ValueError(f"MCP server {self.name!r} has unsupported type (expected 'stdio' or 'http')")

    def to_codex_config_overrides(self, trace_headers: Mapping[str, str]) -> list[str]:
        """Render Codex overrides that require the server to start."""
        key_prefix = _toml_key_path("mcp_servers", self.name)
        overrides: list[str] = []
        if self.type == "http":
            overrides.append(f"{key_prefix}.url={_toml_value(self.url)}")
            headers = self.merged_headers(trace_headers)
            if headers:
                overrides.append(f"{key_prefix}.http_headers={_toml_value(headers)}")
            overrides.append(f"{key_prefix}.required=true")
            return overrides
        if self.type == "stdio":
            overrides.append(f"{key_prefix}.command={_toml_value(self.command)}")
            if self.args:
                overrides.append(f"{key_prefix}.args={_toml_value(list(self.args))}")
            if self.env:
                overrides.append(f"{key_prefix}.env={_toml_value(dict(self.env))}")
            overrides.append(f"{key_prefix}.required=true")
            return overrides
        raise ValueError(f"MCP server {self.name!r} has unsupported type (expected 'stdio' or 'http')")

    def to_pi_config(self, trace_headers: Mapping[str, str]) -> dict[str, Any]:
        """Render this spec as a pi ``mcp.json`` ``mcpServers`` entry.

        Every tool gets ``direct`` exposure, so the model sees MCP tools as
        declared tools (the same as with Claude and Codex), not through pi's
        ``codemode`` scripts. When ``tool_names`` is set, all other tools of the
        server are ``hidden``. Pi resolves ``$NAME`` and ``!command`` in header
        and env values; :func:`pi_literal` escapes the values so they stay
        literal.
        """
        if not PI_MCP_SERVER_NAME_RE.fullmatch(self.name):
            raise ValueError(
                f"MCP server name {self.name!r} is not valid for pi; use only letters, digits, '_' and '-'"
            )
        entry: dict[str, Any]
        if self.type == "http":
            entry = {"type": "http", "url": self.url}
            headers = self.merged_headers(trace_headers)
            if headers:
                entry["headers"] = {name: pi_literal(value) for name, value in headers.items()}
        elif self.type == "stdio":
            entry = {"type": "stdio", "command": self.command, "args": list(self.args)}
            if self.env:
                entry["env"] = {name: pi_literal(value) for name, value in self.env.items()}
        else:
            raise ValueError(f"MCP server {self.name!r} has unsupported type (expected 'stdio' or 'http')")
        tool_names = configured_tool_names(self)
        if any("*" in tool_name for tool_name in tool_names):
            # Pi reads `*` in a `toolExposure` key as a pattern; `tool_names`
            # is a list of exact names.
            raise ValueError(f"MCP server {self.name!r} tool_names must be exact tool names; '*' is not allowed")
        if tool_names:
            entry["exposure"] = "hidden"
            entry["toolExposure"] = dict.fromkeys(tool_names, "direct")
        else:
            entry["exposure"] = "direct"
        return entry

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation for runtime config."""
        return {
            "name": self.name,
            "type": self.type,
            "url": self.url,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "headers": dict(self.headers),
            "tool_names": list(self.tool_names),
        }

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a non-secret representation for LLMObs metadata/config."""
        data = self.to_dict()
        data["headers"] = dict.fromkeys(self.headers, "<redacted>")
        # Environment values often hold credentials: keep the variable names only.
        data["env"] = dict.fromkeys(self.env, "<set>")
        return data


def discover_claude_project_mcp_servers(cwd: str | Path) -> list[McpServerSpec]:
    """Parse ``<cwd>/.mcp.json`` into MCP server specs (Claude project scope).

    Claude's project-level MCP convention is a ``.mcp.json`` file shaped like
    ``{"mcpServers": {<name>: {type/command/args/env/url/headers}}}``. Because we
    keep ``strict_mcp_config=True`` (hermetic), Claude won't read it itself, so we
    parse it and inject the servers as ordinary specs. A missing, empty, or
    malformed file yields an empty list.
    """
    from pathlib import Path

    return _parse_mcp_json(Path(cwd) / ".mcp.json")


#: Replaces a value that is not reported.
REDACTED = "<redacted>"


def url_without_secrets(url: str | None) -> str | None:
    """Keep only the scheme, host and port of ``url``: the user info, path, query
    and fragment can hold tokens (for example ``/s/<token>/mcp``).

    The URL is read like pi reads it (``airedale.whatwg_url``): ``\\`` ends the host as ``/`` does, and tabs and
    newlines inside the URL are ignored. A URL that cannot be read, or whose host the reader cannot decide in
    every detail, is replaced by ``<redacted>``.
    """
    if not url:
        return url
    from airedale.whatwg_url import parse_url

    try:
        parsed = parse_url(url)
    except Exception:  # noqa: BLE001 - a report must not abort a run: what cannot be read is not reported
        return REDACTED
    # A host that the reader is not sure about (``exact=False``: IDNA, odd IPv6) can hold what pi reads as a path
    # or as user info (full-width slashes, ``@``, brackets): it is not reported.
    if parsed is None or not parsed.exact or not parsed.hostname:
        return REDACTED
    return f"{parsed.scheme}://{parsed.hostname}" + (f":{parsed.port}" if parsed.port else "")


def _parse_mcp_json(path: Path) -> list[McpServerSpec]:
    """Parse an ``{"mcpServers": {...}}`` file; a missing or bad file gives ``[]``."""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        logger.warning("Ignoring unreadable project MCP config at %s (%s)", path, exception_summary(error))
        return []

    servers_raw = data.get("mcpServers") if isinstance(data, Mapping) else None
    if not isinstance(servers_raw, Mapping):
        return []

    specs: list[McpServerSpec] = []
    for name, cfg in servers_raw.items():
        if not isinstance(cfg, Mapping):
            continue
        args, env, headers = cfg.get("args") or [], cfg.get("env") or {}, cfg.get("headers") or {}
        if not (
            all(isinstance(cfg.get(key), str | None) for key in ("type", "url", "command"))
            and isinstance(args, list)
            and all(isinstance(arg, str) for arg in args)
            and _is_str_mapping(env)
            and _is_str_mapping(headers)
        ):
            # The value is not logged: it can hold a credential.
            logger.warning("Ignoring MCP server %r in %s: a field has the wrong type", str(name), path)
            continue
        specs.append(
            McpServerSpec(
                name=str(name),
                type=cfg.get("type"),
                url=cfg.get("url"),
                command=cfg.get("command"),
                args=tuple(args),
                env=dict(env),
                headers=dict(headers),
            )
        )
    return specs


def _is_str_mapping(value: Any) -> bool:
    return isinstance(value, Mapping) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())


def configured_tool_names(spec: McpServerSpec) -> list[str]:
    """Return the configured tool names for a server spec (empty means all)."""
    return list(spec.tool_names)


def provider_mcp_tool_name(server_name: str, tool_name: str, *, sdk_name: str) -> str:
    """Return the provider-specific MCP tool name format."""
    if sdk_name == "claude-agent-sdk":
        return f"mcp__{server_name}__{tool_name}"
    if sdk_name == "pi":
        return pi_mcp_tool_name(server_name, tool_name)
    return f"mcp.{server_name}.{tool_name}"


def pi_mcp_tool_name(server_name: str, tool_name: str) -> str:
    """Return the name pi gives an MCP tool: ``mcp__<server>__<tool>``.

    Same rule as pi's ``createMcpToolName``: every character other than letters,
    digits and ``_`` becomes ``_``; a name longer than 64 characters is cut and
    gets ``_`` + the first 8 hex digits of ``sha256("<server>\0<tool>")``. Pi
    also adds that suffix when two tools of the server get the same name after
    sanitizing: use :func:`pi_mcp_tool_names` with the tool list of the server
    for that case.
    """
    name = _pi_plain_tool_name(server_name, tool_name)
    if len(name) <= PI_MAX_TOOL_NAME_LENGTH:
        return name
    return _pi_hashed_tool_name(server_name, tool_name)


def pi_mcp_tool_names(server_name: str, tool_names: Iterable[str]) -> dict[str, str]:
    """Return the pi name of each tool of one server (keys: MCP tool names).

    Same as pi's MCP extension: when two or more tools of the server get the
    same name after sanitizing (for example ``get-doc`` and ``get_doc``), all
    of them get the hash suffix, whatever their order. ``tool_names`` must be
    the complete tool list of the server for the result to match pi. As in
    pi, the names compared are the names after shortening (a long name with
    its hash suffix). Not reproduced: a collision with a tool of another
    server (``mcp__a__b__c`` from server ``a`` and from server ``a__b``),
    where pi's result depends on which server connects first; see
    :func:`pi_possible_tool_name_collisions`.
    """
    unique = list(dict.fromkeys(tool_names))
    plain = {tool: pi_mcp_tool_name(server_name, tool) for tool in unique}
    counts = Counter(plain.values())
    return {
        tool: pi_mcp_tool_name(server_name, tool)
        if counts[plain[tool]] == 1
        else _pi_hashed_tool_name(server_name, tool)
        for tool in unique
    }


def _pi_plain_tool_name(server_name: str, tool_name: str) -> str:
    """Return ``mcp__<server>__<tool>`` with every unsafe character replaced by ``_``, as pi does.

    Pi works with JavaScript strings (UTF-16): its regular expression replaces
    each UTF-16 code unit, so a character outside the Basic Multilingual Plane
    (for example an emoji) becomes two ``_``, and the length that pi limits is
    the number of UTF-16 code units.
    """
    return "".join(
        char if char in _PI_TOOL_NAME_SAFE_CHARS else ("__" if ord(char) > 0xFFFF else "_")
        for char in f"mcp__{server_name}__{tool_name}"
    )


def _pi_hashed_tool_name(server_name: str, tool_name: str) -> str:
    name = _pi_plain_tool_name(server_name, tool_name)
    # Node encodes a lone surrogate of a JavaScript string as U+FFFD.
    text = f"{server_name}\0{tool_name}".encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    digest = hashlib.sha256(text.encode()).hexdigest()[:8]
    return f"{name[: PI_MAX_TOOL_NAME_LENGTH - len(digest) - 1]}_{digest}"


def pi_registered_tool_names(
    servers: Sequence[tuple[str, Iterable[str]]],
) -> dict[tuple[str, str], str]:
    """Return the name that pi gives each ``(server, tool)`` when the servers connect in the order of ``servers``.

    This is the registration loop of pi's MCP extension (1.4.0, 1.5.0 and 1.5.1) with
    the one name map that all servers share: a tool takes the plain name
    ``mcp__<server>__<tool>`` unless it is longer than 64 characters, unless
    another tool of the same server has that name after shortening, or unless a
    tool of another server (or an earlier tool of this server) already has it.
    Then the tool gets the hash suffix. Pi does not check the name with the suffix
    again: it can be the name of another tool (that is rare, but it happens, for
    example for a tool called ``c_01b8a75b``).
    """
    owners: dict[str, tuple[str, str]] = {}
    names: dict[tuple[str, str], str] = {}
    for server, tools in servers:
        unique = list(dict.fromkeys(tools))
        plain = Counter(pi_mcp_tool_name(server, tool) for tool in unique)
        current: set[str] = set()
        for tool in unique:
            owner = (server, tool)
            sanitized = _pi_plain_tool_name(server, tool)
            taken = (sanitized in owners and owners[sanitized] != owner) or sanitized in current or plain[sanitized] > 1
            name = (
                sanitized
                if len(sanitized) <= PI_MAX_TOOL_NAME_LENGTH and not taken
                else _pi_hashed_tool_name(server, tool)
            )
            owners[name] = owner
            current.add(name)
            names[owner] = name
    return names


#: Most servers of one group (servers that can take the same tool name) for which every connection order is tried.
_PI_MAX_SERVERS_FOR_ALL_ORDERS = 6


class PiToolNameOrderError(ValueError):
    """Too many servers can take the same tool names for every connection order to be checked."""


def _pi_possible_names(catalog: Mapping[str, list[str]]) -> dict[tuple[str, str], set[str]]:
    """For each ``(server, tool)``, return every name that pi can give the tool, in some connection order.

    Pi gives the plain name ``mcp__<server>__<tool>`` unless it is longer than 64 characters (``createMcpToolName``:
    ``tools.js`` of pi 1.4.0 and 1.5.0, ``naming.js`` of pi-mcp in 1.5.1), unless another tool of the same server gets the
    same name after shortening, or unless an earlier tool already has the name. Then it gives the name with a hash suffix
    (see :func:`pi_registered_tool_names`). The sets are made like this:

    1. A tool whose plain name is too long, or that has the same shortened name as another tool of its server, always
       gets the hash name, in every order. The set of this tool has only its hash name.
    2. Every other tool starts with only its plain name.
    3. When the plain name of a tool is in the set of another ``(server, tool)`` (of this server or of another one), that
       tool can take the plain name first, so this tool can get its hash name: add it.
    4. Repeat 3 until no set changes (a hash name can be the plain name of a third tool, and so on).

    Invariant: for every connection order and every ``(server, tool)``, the name that
    :func:`pi_registered_tool_names` gives the tool is in its set. By induction on the registration steps: pi gives the
    plain name only when it has at most 64 characters and is not taken, and then the tool has no forced hash, so rule 2
    put the plain name in its set. Pi gives the hash name when the plain name is too long or is shared inside the server
    (rule 1 put it in the set), or when an earlier step gave the plain name to another tool (by induction that name is in
    the set of the other tool, so rule 3 added the hash name). The sets are an upper bound: an extra name can only
    join servers in a group (more orders to check, or a refusal), and it never hides a collision.
    """
    names: dict[tuple[str, str], set[str]] = {}
    plain: dict[tuple[str, str], str] = {}
    owners: dict[str, set[tuple[str, str]]] = {}
    for server, tools in catalog.items():
        unique = list(dict.fromkeys(tools))
        shortened = Counter(pi_mcp_tool_name(server, tool) for tool in unique)
        for tool in unique:
            key = (server, tool)
            sanitized = _pi_plain_tool_name(server, tool)
            if len(sanitized) > PI_MAX_TOOL_NAME_LENGTH or shortened[sanitized] > 1:
                name = _pi_hashed_tool_name(server, tool)
            else:
                name = sanitized
                plain[key] = sanitized
            names[key] = {name}
            owners.setdefault(name, set()).add(key)
    changed = True
    while changed:
        changed = False
        for key, sanitized in plain.items():
            hashed = _pi_hashed_tool_name(*key)
            if hashed not in names[key] and owners[sanitized] - {key}:
                names[key].add(hashed)
                owners.setdefault(hashed, set()).add(key)
                changed = True
    return names


def _pi_server_groups(catalog: Mapping[str, list[str]]) -> list[list[str]]:
    """Group the servers so that two servers are in one group when a name can be the name of a tool of both.

    A tool takes a name away from another tool only when the two can get the same name, so the connection order of
    servers in different groups does not change any name: each group is checked alone.
    """
    possible = _pi_possible_names(catalog)
    names: dict[str, set[str]] = {server: set() for server in catalog}
    for (server, _tool), tool_names in possible.items():
        names[server] |= tool_names
    groups: list[tuple[list[str], set[str]]] = []
    for server in catalog:
        merged = ([server], set(names[server]))
        rest = []
        for members, taken in groups:
            if taken & merged[1]:
                merged = ([*members, *merged[0]], taken | merged[1])
            else:
                rest.append((members, taken))
        groups = [*rest, merged]
    return [members for members, _ in groups]


def pi_possible_tool_name_collisions(tools_by_server: Mapping[str, Iterable[str]]) -> dict[str, list[tuple[str, str]]]:
    """Return the tool names that depend on the connection order of the servers, with the ``(server, tool)`` pairs.

    Pi registers the tools of each server when it connects. A tool whose name
    is taken by a tool of another server gets a hash suffix, so which tool keeps
    the plain name depends on which server connects first, and the runner
    cannot know that order. The names are computed with :func:`pi_registered_tool_names`
    for every order. A name is listed when, in some order, a tool does not get the name
    that it has alone with its server (``pi_mcp_tool_names``), or when two tools get
    the same name. The names that a hash suffix makes are included: a suffix is not
    checked again by pi.

    Servers are grouped: servers that cannot get a common name (plain or with a hash suffix) cannot
    change each other's names, so each group is checked alone, with all its orders. When a group has more than 6
    servers, not all the orders can be tried and no approximation is made: :class:`PiToolNameOrderError`
    is raised (the result would not be reliable).

    ``tools_by_server`` has the tools that are known for each server. For a
    server with a ``tool_names`` allow-list, the list is not the whole catalog:
    a tool that the list hides is also registered, can take a hash suffix, and
    so can remove a collision (or make another one). The result is the
    collisions that are possible from the tools that are known.
    """
    catalog = {server: list(dict.fromkeys(tools)) for server, tools in tools_by_server.items()}
    alone = {
        (server, tool): name
        for server, tools in catalog.items()
        for tool, name in pi_mcp_tool_names(server, tools).items()
    }
    position = {pair: index for index, pair in enumerate(alone)}
    claims: dict[str, set[tuple[str, str]]] = {}
    for group in _pi_server_groups(catalog):
        if len(group) > _PI_MAX_SERVERS_FOR_ALL_ORDERS:
            raise PiToolNameOrderError(
                f"{len(group)} MCP servers can take the same pi tool names (the limit is "
                f"{_PI_MAX_SERVERS_FOR_ALL_ORDERS}): the names that pi gives them depend on the order in which they "
                "connect, and not all the orders can be checked. Rename servers so that fewer of them share tool names."
            )
        for order in itertools.permutations(group):
            names = pi_registered_tool_names([(server, catalog[server]) for server in order])
            by_name: dict[str, list[tuple[str, str]]] = {}
            for pair, name in names.items():
                by_name.setdefault(name, []).append(pair)
            for name, pairs in by_name.items():
                if len(pairs) > 1:  # Two tools with one name.
                    claims.setdefault(name, set()).update(pairs)
            for pair, name in names.items():
                if name != alone[pair]:  # This tool lost its name to another one.
                    claim = claims.setdefault(alone[pair], set())
                    claim.add(pair)
                    claim.update(other for other, other_name in names.items() if other_name == alone[pair])
    return {
        name: sorted(pairs, key=lambda pair: position[pair]) for name, pairs in sorted(claims.items()) if len(pairs) > 1
    }


def pi_literal(value: str) -> str:
    """Escape a value so that pi config resolution keeps it literal.

    Pi treats a leading ``!`` as a shell command and ``$NAME`` / ``${NAME}`` as
    environment interpolation in ``models.json`` and ``mcp.json`` values. In
    those values, ``$$`` gives a literal ``$`` and ``$!`` a literal ``!``.
    """
    escaped = str(value).replace("$", "$$")
    if escaped.startswith("!"):
        escaped = "$!" + escaped[1:]
    return escaped


@dataclass(frozen=True)
class McpToolMetadata:
    """Tool metadata returned by an MCP server's standard tools/list endpoint."""

    description: str | None = None
    input_schema: dict[str, Any] | None = None


async def _mcp_tool_metadata_catalog(
    servers: list[McpServerSpec],
    trace_headers: Mapping[str, str],
    notes: list[str] | None = None,
    cwd: str | Path | None = None,
) -> dict[tuple[str, str], McpToolMetadata]:
    """Return actual MCP tool metadata keyed by (server_name, tool_name).

    Metadata is fetched through the standard MCP tools/list protocol. Failures are
    logged at debug level and represented by missing catalog entries.

    The stderr of a stdio server never goes to the terminal. When a probe fails, the last
    :data:`MCP_PROBE_STDERR_TAIL_BYTES` bytes of that stderr are added to ``notes`` (for the private report of a failed
    run); otherwise they are dropped.

    ``cwd`` is the directory where stdio servers start (the workspace of the run, like pi does): a relative command or
    a relative ``PATH`` entry is found from there. Default: the directory of this process.
    """
    ensure_mcp_log_guard()
    if not servers:
        return {}

    server_catalogs = await asyncio.gather(
        *[_mcp_server_tool_metadata(server, trace_headers, notes, cwd) for server in servers]
    )
    catalog: dict[tuple[str, str], McpToolMetadata] = {}
    for server_catalog in server_catalogs:
        catalog.update(server_catalog)
    return catalog


#: How much of the stderr of a stdio MCP server is kept when its metadata probe fails (the same size as the pi tail).
MCP_PROBE_STDERR_TAIL_BYTES = 16 * 1024


async def _mcp_server_tool_metadata(
    server: McpServerSpec,
    trace_headers: Mapping[str, str],
    notes: list[str] | None = None,
    cwd: str | Path | None = None,
) -> dict[tuple[str, str], McpToolMetadata]:
    """Fetch the metadata of every tool of a single MCP server.

    All tools are kept, also the tools that ``tool_names`` does not list: pi
    names a tool from the complete tool list of the server (collision
    suffixes, see :func:`pi_mcp_tool_names`). The tool definitions use only
    the configured tools.
    """
    # A pipe that a thread empties into a ring buffer takes the stderr of a stdio server: the SDK default is the
    # terminal, where a credential that the server prints would go to the CI log, and a file would grow with a noisy
    # server. Only the last ``MCP_PROBE_STDERR_TAIL_BYTES`` bytes are ever stored.
    stderr_tail = _StderrTail(MCP_PROBE_STDERR_TAIL_BYTES) if server.type == "stdio" else None
    errlog = stderr_tail.errlog if stderr_tail is not None else None
    failed = False
    try:
        tools = await asyncio.wait_for(
            _list_mcp_tools(
                server,
                trace_headers,
                all_pages=True,
                errlog=errlog,
                cwd=cwd,
            ),
            timeout=MCP_TOOL_METADATA_TIMEOUT_SECONDS,
        )
    except Exception as error:
        # Fixed text: the message of the error (the validation error of the MCP SDK holds the whole tool object
        # that the server sent) and its traceback are not logged.
        logger.debug("Unable to fetch MCP tool metadata for server %s (%s)", server.name, exception_summary(error))
        failed = True
        return {}
    finally:
        if stderr_tail is not None:
            # Once, on every path (also a cancellation): it stops the reader and does not block the event loop.
            tail = await stderr_tail.finish()
            if failed and notes is not None and tail:
                notes.append(f"stderr of MCP server {server.name!r} during the metadata probe (last bytes):\n{tail}")

    catalog: dict[tuple[str, str], McpToolMetadata] = {}
    for mcp_tool in tools:
        tool_name = _mcp_tool_field(mcp_tool, "name")
        if not isinstance(tool_name, str):
            continue
        catalog[(server.name, tool_name)] = _mcp_tool_metadata(mcp_tool)
    return catalog


#: How long the reader of the stderr of a probed server waits for the end of the output, after the probe is over.
_STDERR_TAIL_GRACE_SECONDS = 1.0

#: How often the reader looks at its deadline when no data arrives.
_STDERR_TAIL_POLL_SECONDS = 0.05

#: The first wait of the Windows reader when its pipe is empty (it doubles up to ``_STDERR_TAIL_POLL_SECONDS``).
_STDERR_TAIL_FIRST_PAUSE_SECONDS = 0.001


class _StderrTail:
    """A pipe for the stderr of a child process that keeps only the last ``limit`` bytes.

    ``errlog`` is the write end (a text file object with a file descriptor, what ``stdio_client`` takes). A thread
    empties the read end, so the child never blocks on a full pipe, and nothing but the ring buffer grows: no memory
    or disk use in proportion to the output.

    The end of the output is not sure. A server that exits normally can leave a child process that keeps the write end
    (its stderr) open, and on Windows the server can run without a Job Object. So the reader thread waits for data with
    a timeout, and it stops at the end of the file or at its deadline. :meth:`finish` sets the deadline (1 second after
    it is called). The reader thread is the only code that closes the read end: another thread must not close it,
    because the OS can give the same number to a new file at once.

    After the read end is closed, a child that still writes to its stderr gets ``EPIPE`` (``SIGPIPE`` on POSIX) and can
    stop. That is intended: nobody reads this output any more.
    """

    def __init__(self, limit: int) -> None:
        read_fd, write_fd = os.pipe()
        #: The read end. Only the reader thread closes it (tests look at it to see that it is closed).
        self._read_fd = read_fd
        self._buffer = _BoundedByteBuffer(limit)
        self._lock = threading.Lock()
        #: ``time.monotonic()`` value after which the reader stops (``None``: no deadline yet).
        self._deadline: float | None = None
        try:
            self.errlog: TextIO = os.fdopen(write_fd, "w", encoding="utf-8", errors="replace")
        except BaseException:
            os.close(read_fd)
            os.close(write_fd)
            raise
        self._thread = threading.Thread(target=self._drain, args=(read_fd,), name="mcp-probe-stderr", daemon=True)
        try:
            self._thread.start()
        except BaseException:
            os.close(read_fd)
            self.errlog.close()
            raise

    def _expired(self) -> bool:
        deadline = self._deadline
        return deadline is not None and time.monotonic() >= deadline

    def _drain(self, read_fd: int) -> None:
        """Read until the end of the file or the deadline; then close the read end (only here)."""
        try:
            if sys.platform == "win32":
                self._drain_windows(read_fd)
            else:
                self._drain_posix(read_fd)
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                os.close(read_fd)

    def _store(self, chunk: bytes) -> None:
        with self._lock:
            self._buffer.append(chunk)

    def _drain_posix(self, read_fd: int) -> None:
        # (``selectors``, not ``select.select``: that one fails for descriptors of 1024 and more.)
        with selectors.DefaultSelector() as selector:
            selector.register(read_fd, selectors.EVENT_READ)
            while not self._expired():  # (Also while data keeps arriving: a child can write without end.)
                if not selector.select(timeout=_STDERR_TAIL_POLL_SECONDS):
                    continue
                chunk = os.read(read_fd, 65536)
                if not chunk:  # The end of the file: no process holds the write end any more.
                    return
                self._store(chunk)

    def _drain_windows(self, read_fd: int) -> None:
        # A read on an anonymous pipe cannot time out, so the thread reads only what is ready (``PeekNamedPipe``). The
        # module ``_winapi`` is private, but the standard library (``multiprocessing``) uses it in the same way.
        if sys.platform != "win32":
            raise NotImplementedError("only for Windows")
        import _winapi  # noqa: PLC0415
        import msvcrt  # noqa: PLC0415

        handle = msvcrt.get_osfhandle(read_fd)
        # An anonymous pipe has a small buffer, and a loud child waits for the reader each time that it is full. So the
        # wait starts short (1 ms) and doubles up to the poll time while the pipe stays empty: a fixed 50 ms wait would
        # give a throughput of one buffer for each 50 ms.
        pause = _STDERR_TAIL_FIRST_PAUSE_SECONDS
        while not self._expired():
            try:
                ready, _left = _winapi.PeekNamedPipe(handle, 0)
            except BrokenPipeError:  # The end of the file: no process holds the write end any more.
                return
            if ready:
                chunk = os.read(read_fd, min(ready, 65536))
                if not chunk:
                    return
                self._store(chunk)
                pause = _STDERR_TAIL_FIRST_PAUSE_SECONDS
            else:
                time.sleep(pause)
                pause = min(pause * 2, _STDERR_TAIL_POLL_SECONDS)

    async def finish(self) -> str:
        """Stop the reader and return the tail as text. Call it once. It never blocks the event loop.

        It closes our copy of the write end, and gives the reader a second to read the end of the output. If a
        grandchild still holds the pipe, the reader stops at its deadline and closes the read end; what was read is
        returned. A cancellation does not stop a join that has started, but the deadline is set before the first
        ``await``, so the reader ends by itself.
        """
        with contextlib.suppress(OSError, ValueError):
            self.errlog.close()
        self._deadline = time.monotonic() + _STDERR_TAIL_GRACE_SECONDS
        await asyncio.to_thread(self._thread.join, _STDERR_TAIL_GRACE_SECONDS + 1.0)
        with self._lock:
            return self._buffer.text().strip()


async def _list_mcp_tools(
    server: McpServerSpec,
    trace_headers: Mapping[str, str],
    *,
    all_pages: bool = False,
    errlog: TextIO | None = None,
    cwd: str | Path | None = None,
) -> list[Any]:
    """List tools from an MCP server using the standard protocol.

    With ``all_pages``, every ``tools/list`` page is read (the tool metadata
    needs the complete list). Without it, only the first page (enough for a
    health probe, which must stay fast).

    ``errlog``: where the stderr of a stdio server goes (a file with a file descriptor); the default of the
    SDK is the terminal. ``cwd``: the directory where a stdio server starts.
    """
    ensure_mcp_log_guard()  # (Before the transport and the session: the SDK logs what the server sends.)
    if server.type == "http":
        async with (
            streamablehttp_client(server._require_url(), headers=server.merged_headers(trace_headers)) as (
                read_stream,
                write_stream,
                _get_session_id,
            ),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            return await _list_all_tools(session) if all_pages else list((await session.list_tools()).tools)
    if server.type == "stdio":
        stdio_server = StdioServerParameters(
            command=server._require_command(), args=list(server.args), env=dict(server.env) or None, cwd=cwd
        )
        async with (
            stdio_client(stdio_server, errlog=errlog) if errlog is not None else stdio_client(stdio_server) as (
                read_stream,
                write_stream,
            ),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            return await _list_all_tools(session) if all_pages else list((await session.list_tools()).tools)
    raise ValueError(f"MCP server {server.name!r} has unsupported type (expected 'stdio' or 'http')")


#: Most ``tools/list`` pages read from one server (a bad server cannot loop).
MCP_TOOL_LIST_MAX_PAGES = 50


class McpToolListIncompleteError(RuntimeError):
    """The ``tools/list`` of a server cannot be read to its end (too many pages, or a repeated cursor)."""


async def _list_all_tools(session: ClientSession) -> list[Any]:
    """Return the tools of every ``tools/list`` page (follows ``nextCursor``).

    The complete list is necessary: pi names tools from all the tools of the
    server. It never returns a partial list: it raises :class:`McpToolListIncompleteError` when
    :data:`MCP_TOOL_LIST_MAX_PAGES` pages leave a next cursor, or when a cursor repeats. The caller's timeout
    also bounds this.
    """
    tools: list[Any] = []
    cursor: str | None = None
    seen: set[str] = set()
    for _ in range(MCP_TOOL_LIST_MAX_PAGES):
        result = await session.list_tools(cursor=cursor) if cursor is not None else await session.list_tools()
        tools.extend(result.tools)
        cursor = getattr(result, "nextCursor", None)
        if not cursor:
            return tools
        if cursor in seen:
            # A server that repeats a cursor never ends its list: what was read is not the whole list.
            raise McpToolListIncompleteError("the MCP server repeated a tools/list cursor; the tool list is incomplete")
        seen.add(cursor)
    # A partial list would give wrong tool names (pi names a tool from the whole list) and a catalog without the later
    # tools: the listing fails, like any other failure of the probe.
    raise McpToolListIncompleteError(
        f"the MCP server sent more than {MCP_TOOL_LIST_MAX_PAGES} tools/list pages; the tool list is incomplete"
    )


def _mcp_tool_metadata(tool: Any) -> McpToolMetadata:
    """Extract metadata from an MCP tool definition."""
    description_value = _mcp_tool_field(tool, "description")
    description = description_value.strip() if isinstance(description_value, str) else None
    input_schema_value = _mcp_tool_field(tool, "inputSchema", "input_schema")
    input_schema = dict(input_schema_value) if isinstance(input_schema_value, Mapping) else None
    return McpToolMetadata(description=description or None, input_schema=input_schema)


def _mcp_tool_field(tool: Any, *field_names: str) -> Any:
    """Get a field value from a tool, trying multiple field names."""
    for field_name in field_names:
        value = tool.get(field_name) if isinstance(tool, Mapping) else getattr(tool, field_name, None)
        if value is not None:
            return value
    return None


class _BoundedByteBuffer:
    """Accumulate bytes while retaining only the most recent ``limit`` bytes.

    Used to capture a managed server's stdout/stderr tail for diagnostics
    without growing without bound over a long-lived run.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._data = bytearray()

    def append(self, chunk: bytes) -> None:
        self._data.extend(chunk)
        if len(self._data) > self._limit:
            del self._data[: len(self._data) - self._limit]

    def text(self) -> str:
        return bytes(self._data).decode(errors="replace")


class ManagedMcpServer:
    """Async context manager that starts/stops an HTTP MCP server if needed.

    For http servers that carry a launch ``command`` (``spec.is_managed``):
    - Probes health via the MCP protocol itself (a tools/list call)
    - If unreachable, starts the subprocess and polls until reachable
    - On exit, terminates the subprocess gracefully then forcefully
    - If already reachable, reuses existing server without owning it

    The subprocess is launched and awaited through :mod:`asyncio` (never the
    blocking :class:`subprocess.Popen` API) so teardown never blocks the event
    loop; the stop path is additionally shielded so an in-flight cancellation
    (Ctrl+C) still reaps the child instead of leaking it.
    """

    def __init__(self, spec: McpServerSpec) -> None:
        self.spec = spec
        self.process: asyncio.subprocess.Process | None = None
        self.owns_process = False
        # Background tasks that continuously drain stdout/stderr into the
        # bounded buffers below. Draining is mandatory: an undrained PIPE fills
        # its ~64 KB OS buffer, blocks the child on its next write, and then
        # deadlocks ``process.wait()`` (per the asyncio subprocess docs).
        self._drain_tasks: list[asyncio.Task[None]] = []
        self._output: dict[str, _BoundedByteBuffer] = {
            "stdout": _BoundedByteBuffer(MANAGED_MCP_OUTPUT_TAIL_BYTES),
            "stderr": _BoundedByteBuffer(MANAGED_MCP_OUTPUT_TAIL_BYTES),
        }

    async def __aenter__(self) -> ManagedMcpServer:
        ensure_mcp_log_guard()
        if not self.spec.is_managed:
            # Not an http server, or no auto-start command configured
            return self

        # Check if already reachable via the MCP protocol
        if await self._is_healthy():
            logger.debug("MCP server %s already reachable at %s", self.spec.name, self.spec.url)
            return self

        # Start the server
        argv = [self.spec.command, *self.spec.args]
        logger.info("Starting MCP server %s with command: %s", self.spec.name, argv)
        env = os.environ.copy()
        if self.spec.env:
            env.update({str(k): str(v) for k, v in self.spec.env.items()})

        self.process = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Start in a new process group so we can signal the whole tree.
            preexec_fn=os.setsid if hasattr(os, "setsid") else None,
        )
        self.owns_process = True
        try:
            # Drain the pipes for the whole lifetime of the server so its buffers
            # never fill (which would block the child and deadlock teardown).
            self._start_draining()

            # Wait for health check
            deadline = time.monotonic() + MANAGED_MCP_HEALTH_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if self.process.returncode is not None:
                    # Process died during startup; the drain tasks have captured
                    # whatever it wrote before exiting.
                    await self.process.wait()
                    await self._stop_draining()
                    raise RuntimeError(
                        f"MCP server {self.spec.name} process died (exit code {self.process.returncode})\n"
                        f"stdout: {self._output['stdout'].text()}\nstderr: {self._output['stderr'].text()}"
                    )

                if await self._is_healthy():
                    logger.info("MCP server %s started and reachable", self.spec.name)
                    return self

                await asyncio.sleep(MANAGED_MCP_HEALTH_POLL_SECONDS)

            # Timed out
            raise RuntimeError(
                f"MCP server {self.spec.name} failed to become reachable within {MANAGED_MCP_HEALTH_TIMEOUT_SECONDS}s"
            )
        except (Exception, asyncio.CancelledError):
            termination = asyncio.create_task(self._terminate())
            try:
                await asyncio.shield(termination)
            except asyncio.CancelledError:
                # Shield keeps termination running but does not wait for it after cancellation.
                while not termination.done():
                    try:
                        await asyncio.shield(termination)
                    except asyncio.CancelledError:
                        continue
                termination.result()
                raise
            raise

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if not (self.process and self.owns_process):
            return
        logger.info("Stopping MCP server %s", self.spec.name)
        # Shield the stop sequence so that, even when teardown runs while the
        # surrounding task is being cancelled, the child is still reaped.
        await asyncio.shield(self._terminate())

    def _start_draining(self) -> None:
        """Spawn background readers that empty stdout/stderr into bounded buffers."""
        process = self.process
        if process is None:
            return
        for key, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
            if stream is not None:
                self._drain_tasks.append(asyncio.create_task(self._drain(stream, key)))

    async def _drain(self, stream: asyncio.StreamReader, key: str) -> None:
        """Continuously read ``stream`` into a bounded buffer until EOF/cancel."""
        buffer = self._output[key]
        with contextlib.suppress(Exception):
            while True:
                chunk = await stream.read(MANAGED_MCP_DRAIN_CHUNK_BYTES)
                if not chunk:
                    return
                buffer.append(chunk)

    async def _stop_draining(self) -> None:
        """Cancel and reap the drain tasks (they may be blocked on a read)."""
        tasks, self._drain_tasks = self._drain_tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _terminate(self) -> None:
        """Stop the owned subprocess gracefully (SIGTERM) then forcefully (SIGKILL)."""
        process = self.process
        if process is None:
            return
        try:
            self._signal_group(signal.SIGTERM, fallback=process.terminate)
            if await self._wait_stopped(MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS):
                return
            logger.warning("MCP server %s did not terminate gracefully, forcing kill", self.spec.name)
            self._signal_group(signal.SIGKILL, fallback=process.kill)
            if not await self._wait_stopped(MANAGED_MCP_TERMINATE_TIMEOUT_SECONDS):
                logger.warning("MCP server %s: a process is still alive after SIGKILL", self.spec.name)
        finally:
            # Stop reading the pipes regardless: a detached grandchild may still
            # hold the write end, so a drain task could otherwise block forever
            # and keep the event loop alive after every eval has finished.
            await self._stop_draining()

    async def _wait_stopped(self, timeout: float) -> bool:
        process = self.process
        if process is None:
            return True
        deadline = time.monotonic() + timeout
        while True:
            group_alive = False
            if hasattr(os, "killpg"):
                try:
                    os.killpg(process.pid, 0)
                    group_alive = True
                except ProcessLookupError:
                    pass
                except PermissionError:
                    group_alive = True
            if process.returncode is not None and not group_alive:
                await process.wait()
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    def _signal_group(self, sig: int, *, fallback: Any) -> None:
        """Signal the child's process group, falling back to the lone child."""
        process = self.process
        if process is None:
            return
        if hasattr(os, "killpg"):
            try:
                os.killpg(process.pid, sig)
                return
            except ProcessLookupError:
                return
            except PermissionError:
                pass
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                fallback()

    async def _is_healthy(self) -> bool:
        """Check if the server is reachable by issuing an MCP tools/list call."""
        try:
            await asyncio.wait_for(_list_mcp_tools(self.spec, {}), timeout=MANAGED_MCP_HEALTH_PROBE_TIMEOUT_SECONDS)
            return True
        except Exception:
            return False


@contextlib.asynccontextmanager
async def managed_servers(specs: list[McpServerSpec]):
    """Start all auto-start MCP servers for a scenario."""
    async with contextlib.AsyncExitStack() as stack:
        for spec in specs:
            await stack.enter_async_context(ManagedMcpServer(spec))
        yield


# TOML rendering helpers
def _toml_key_path(*parts: str) -> str:
    """Build a TOML key path from parts."""
    return ".".join(_toml_key(part) for part in parts)


def _toml_key(value: str) -> str:
    """Format a single TOML key, quoting if needed."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return value
    return _toml_string(value)


def _toml_value(value: Any) -> str:
    """Format a value for TOML."""
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, Mapping):
        return "{" + ", ".join(f"{_toml_key(str(key))} = {_toml_value(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if value is None:
        return '""'
    return _toml_string(str(value))


def _toml_string(value: str) -> str:
    """Quote a string value for TOML."""
    return json.dumps(value)
