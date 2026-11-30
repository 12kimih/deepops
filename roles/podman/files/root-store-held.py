"""What root's podman storage holds, read from its files without podman (which refuses
to start on a database made under another storage driver). Takes the graph root
(storage.conf graphroot) as its argument and prints a JSON list of what it found:
"image <id>", "container <id>", "volume <name>"; [] for a store with nothing in it.
"""

import json
import os
import sys


def ids(path):
    """The ids in one of the overlay driver's lists (a JSON array of {"id": ...})."""
    try:
        with open(path) as f:
            return [entry.get("id", "?") for entry in json.load(f) or []]
    except FileNotFoundError:
        return []


def held(root):
    found = [f"image {i}" for i in ids(os.path.join(root, "overlay-images", "images.json"))]
    found += [f"container {i}" for i in ids(os.path.join(root, "overlay-containers", "containers.json"))]
    try:
        found += [f"volume {name}" for name in sorted(os.listdir(os.path.join(root, "volumes")))]
    except FileNotFoundError:
        pass
    return found


def main():
    print(json.dumps(held(sys.argv[1])))


if __name__ == "__main__":
    main()
