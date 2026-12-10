# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def fake_exe(path: Path, code: str) -> Path:
    if os.name == "nt":
        script = path.with_suffix(".py")
        script.write_text(code, encoding="utf-8")
        wrapper = path.with_suffix(".cmd")
        wrapper.write_text(f'@"{sys.executable}" "%~dp0{script.name}" %*\r\n', encoding="utf-8", newline="")
        return wrapper
    path.write_text(f"#!{sys.executable}\n{code}", encoding="utf-8")
    path.chmod(0o700)
    return path
