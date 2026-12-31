#!/usr/bin/env bash
# What a finished job's podman left in its user's image store: the layers of the containers
# the job made (a killed build's too, and the one `enroot import podman://` leaves), found
# by the job's own database and run root alone, never by age or state: another job of the
# user may run containers from the same store. The images stay.
# Runs as the job user after the job's processes are gone (epilog.d/50-all-runtime-dir),
# with the job's XDG_RUNTIME_DIR and CONTAINERS_CONF_OVERRIDE.
set -u
: "${XDG_RUNTIME_DIR:?}" "${CONTAINERS_CONF_OVERRIDE:?}"

# Podman's state directory goes first, as at a reboot, which podman knows by it: every
# container counts as stopped then. With the pause process killed and its file there,
# podman 4.9 refuses every command.
rm -rf -- "$XDG_RUNTIME_DIR/libpod/tmp"
podman rm --all --force --volumes --time 0 >/dev/null || exit
# The containers of a build are in no database, only in the store's own lists. This job's
# are those whose layer it had mounted (its run root's mountpoints.json; containers/storage
# writes both files).
store=$(podman info --format '{{ '{{.Store.GraphRoot}}' }}') || exit
ids=$(python3 -I - "$XDG_RUNTIME_DIR/containers/overlay-layers/mountpoints.json" "$store" <<'EOF'
import json
import sys
from pathlib import Path


def entries(path):
    return json.loads(path.read_text() or "[]") if path.exists() else []


mounted = {m["id"] for m in entries(Path(sys.argv[1]))}
for name in ("containers.json", "volatile-containers.json"):
    for container in entries(Path(sys.argv[2]) / "overlay-containers" / name):
        if container["layer"] in mounted:
            print(container["id"])
EOF
) || exit
for id in $ids; do
    podman rm --force --ignore "$id" >/dev/null || exit
done
