# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import argparse
import json
import os
import socket
import threading
import time
from pathlib import Path

from env_markers import MARKER_PREFIX

parser = argparse.ArgumentParser()
parser.add_argument("record", type=Path)
parser.add_argument("--control")
parser.add_argument("--alive-file", type=Path)
parser.add_argument("--sleep-before-ready", type=float, default=0)
parser.add_argument("--sleep-before-record", type=float, default=0)
args = parser.parse_args()
record_lock = threading.Lock()

if args.control:
    time.sleep(args.sleep_before_ready)
    if args.alive_file is None:
        os._exit(0)
    try:
        alive_fd = os.open(args.alive_file, os.O_RDWR | os.O_CREAT, 0o600)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(alive_fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(alive_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os._exit(0)
    host, port, token, reply = args.control.split(":")
    try:
        control = socket.create_connection((host, int(port)), timeout=5)
        control.sendall((token + "\n").encode())
        deadline = time.monotonic() + 5
        received = b""
        while not received.endswith(b"\n") and len(received) <= len(reply):
            control.settimeout(max(0.001, deadline - time.monotonic()))
            data = control.recv(1)
            if not data or time.monotonic() > deadline:
                os._exit(0)
            received += data
        if received != (reply + "\n").encode():
            os._exit(0)
        control.settimeout(None)
    except OSError:
        os._exit(0)

    def watch_control() -> None:
        try:
            while control.recv(1024):
                pass
        except OSError:
            pass
        with record_lock:
            os._exit(0)

    threading.Thread(target=watch_control, daemon=True).start()
    try:
        control.sendall(b"ready\n")
    except OSError:
        os._exit(0)

from mcp.server.fastmcp import FastMCP  # noqa: E402

time.sleep(args.sleep_before_record)
with record_lock, args.record.open("a") as record:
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
