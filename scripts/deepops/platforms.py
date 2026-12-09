#!/usr/bin/env python3
"""The platforms deepops deploys to (deepops_platforms, roles/platforms/vars/main.yml).

Usage:
  platforms.py list      every platform as JSON: [{"key", "name", "image"}], for CI's
                         matrices (setup.sh is tested on each)

The table is read here and nowhere else in the tools (molecule.py imports it).
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import yaml_load  # noqa: E402
from repo_files import ROOT  # noqa: E402

FILE = "roles/platforms/vars/main.yml"


def table(root=ROOT):
    """deepops_platforms: {key: entry}."""
    return yaml_load.load((Path(root) / FILE).read_text())["deepops_platforms"]


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("command", choices=["list"])
    parser.parse_args(argv)
    print(json.dumps([{"key": k, "name": e["name"], "image": e["image"]} for k, e in table().items()]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
