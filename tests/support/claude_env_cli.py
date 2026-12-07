# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from env_markers import MARKER_PREFIX

names = ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_CODE_SDK_READS_SESSION_STATE", "PWD")
Path(sys.argv[1]).write_text(
    json.dumps(
        {
            "names": sorted(os.environ),
            "values": {n: os.environ.get(n) for n in names},
            "marker_values": [v for v in os.environ.values() if v.startswith(MARKER_PREFIX)],
        }
    )
)
for line in sys.stdin:
    message = json.loads(line)
    if message.get("type") == "control_request" and message["request"]["subtype"] == "initialize":
        response = {"subtype": "success", "request_id": message["request_id"], "response": {"commands": []}}
        print(json.dumps({"type": "control_response", "response": response}), flush=True)
