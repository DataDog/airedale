# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

"""Build bounded review patches in an isolated child process."""

from __future__ import annotations

import base64
import difflib
import json
import struct
import sys


def lines(text: str) -> list[str]:
    parts = text.split("\n")
    result = [part.removesuffix("\r") for part in parts[:-1]]
    if parts[-1]:
        result.append(parts[-1])
    return result


def build_patch(old: str | None, new: str | None, path: str, limit: int) -> tuple[str, str | None]:
    old_lines = lines(old or "")
    new_lines = lines(new or "")
    if old_lines == new_lines:
        return "equal", None
    chunks = difflib.unified_diff(
        old_lines,
        new_lines,
        f"a/{path}" if old is not None else "/dev/null",
        f"b/{path}" if new is not None else "/dev/null",
        n=3,
        lineterm="",
    )
    patch = "\n".join(chunks)
    if len(patch) > limit:
        return "too_large", None
    return "patch", patch


def _read_exactly(stream, size: int) -> bytes:
    chunks = []
    while size:
        data = stream.read(size)
        if not data:
            raise EOFError
        chunks.append(data)
        size -= len(data)
    return b"".join(chunks)


def main() -> None:
    source = sys.stdin.buffer
    dest = sys.stdout.buffer
    while True:
        try:
            length = struct.unpack("!I", _read_exactly(source, 4))[0]
            request = json.loads(_read_exactly(source, length))
            old = base64.b64decode(request["old"]).decode("utf-8") if request["old"] is not None else None
            new = base64.b64decode(request["new"]).decode("utf-8") if request["new"] is not None else None
            kind, patch = build_patch(old, new, request["path"], request["limit"])
            data = patch.encode("utf-8") if patch is not None else b""
            dest.write({"patch": b"P", "equal": b"E", "too_large": b"L"}[kind] + struct.pack("!I", len(data)) + data)
            dest.flush()
        except EOFError:
            return


if __name__ == "__main__":
    main()
