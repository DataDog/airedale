# Unless explicitly stated otherwise all files in this repository are licensed under the Apache-2.0 License.
#
# This product includes software developed at Datadog (https://www.datadoghq.com/) Copyright 2026-present Datadog, Inc.

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def shell_wrapped_launcher(directory: Path, shell: str) -> Path:
    if "'" in sys.executable:
        raise ValueError("Python executable path contains a single quote")
    wrapper = directory / "airedale-env-launcher"
    wrapper.write_text(
        f"#!{shell}\n"
        f"'''exec' '{sys.executable}' \"$0\" \"$@\"\n"
        "' '''\n"
        "import sys\n"
        "from airedale.env_launcher import main\n"
        "sys.exit(main())\n"
    )
    wrapper.chmod(0o755)
    return wrapper
