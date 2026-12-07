# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from env_markers import MARKER_PREFIX
from mcp.server.fastmcp import FastMCP

with Path(sys.argv[1]).open("a") as record:
    record.write(
        json.dumps(
            {
                "names": sorted(os.environ),
                "marker_values": [v for v in os.environ.values() if v.startswith(MARKER_PREFIX)],
            }
        )
        + "\n"
    )
server = FastMCP("env-record")


@server.tool()
def echo(text: str) -> str:
    return text


if __name__ == "__main__":
    server.run()
