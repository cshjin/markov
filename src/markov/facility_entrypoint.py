"""Reviewed example compute entry point for Slurm; input/output paths come from the local profile."""

import json
import sys
from pathlib import Path

from markov.domain_plugins import plugin_for


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("Expected a staged input path and an explicit result path.")
    package = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    output = plugin_for(package).execute(package)
    Path(sys.argv[2]).write_text(output.raw_output or "", encoding="utf-8")


if __name__ == "__main__":
    main()
