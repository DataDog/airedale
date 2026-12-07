# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

Path(sys.argv[1]).write_text(json.dumps(sorted(os.environ)))
server = FastMCP("env-record")


@server.tool()
def echo(text: str) -> str:
    return text


if __name__ == "__main__":
    server.run()
