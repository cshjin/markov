"""A small, real command for the owner-managed runner walkthrough."""

import json
import platform
import sys

print(
    json.dumps(
        {
            "os": platform.system(),
            "architecture": platform.machine(),
            "python": platform.python_version(),
            "executable": sys.executable,
            "result": "The configured recipe ran successfully.",
        },
        indent=2,
    )
)
