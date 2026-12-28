"""Merge one owner's keys into /etc/docker/daemon.json (roles/docker_daemon_json).

Reads {"path", "record", "want", "drop_if", "check"} as JSON on stdin; with "check"
true nothing is written, and the exit status and output say what a run would change. The keys the owner set
last time are in its record; a key there that it no longer wants is removed, so
turning a setting off removes it instead of leaving it for good. Other owners' keys
are left alone. Exit 10 when the file changed, 0 when it did not; standard output says
which keys changed and whether dockerd applies them all on SIGHUP (a reload) or only
when it restarts: {"changed": [...], "reload": true}. What the installed dockerd would not
start with is never written: exit 1 with its own words, the file as it was.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# What dockerd reconfigures on SIGHUP without a restart (dockerd reference,
# "Configuration reload behavior": https://docs.docker.com/reference/cli/dockerd/).
# Anything else, or a key missing from this list, takes a restart.
RELOADABLE = {
    "debug", "labels", "live-restore", "max-concurrent-downloads", "max-concurrent-uploads",
    "max-download-attempts", "default-runtime", "default-stop-timeout", "runtimes",
    "authorization-plugins", "insecure-registries", "registry-mirrors", "shutdown-timeout",
}  # fmt: skip


def write_atomic(target, text, mode):
    """TARGET replaced whole, never left half written (a broken record or daemon.json
    would stop every later run, and dockerd)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def refused(text):
    """Why dockerd would not start with TEXT as its configuration, "" where it would or is not
    here: "--validate allows to validate a configuration file without starting the Docker
    daemon" (the dockerd reference)."""
    if not (
        dockerd := shutil.which(
            "dockerd", path="/usr/bin:/usr/sbin:/usr/local/bin:" + os.environ.get("PATH", "")
        )
    ):
        return ""
    with tempfile.NamedTemporaryFile("w", prefix="daemon-json-", suffix=".json") as f:
        f.write(text)
        f.flush()
        done = subprocess.run([dockerd, "--validate", f"--config-file={f.name}"],
                              capture_output=True, text=True, errors="replace", timeout=60)  # fmt: skip
        return (
            ""
            if done.returncode == 0
            else (done.stderr or done.stdout).strip().replace(f.name, "daemon.json")
        )


args = json.load(sys.stdin)
path, record = Path(args["path"]), Path(args["record"])
want, drop_if, check = args["want"], args["drop_if"], args.get("check", False)

text = path.read_text().strip() if path.exists() else ""
data = json.loads(text) if text else {}
before = json.dumps(data, sort_keys=True)
owned = json.loads(record.read_text()) if record.exists() else []
for key in set(owned) - set(want):
    data.pop(key, None)
for key, value in drop_if.items():
    if key not in want and data.get(key) == value:
        data.pop(key)
data.update(want)
changed = json.dumps(data, sort_keys=True) != before
old = json.loads(before)
keys = sorted(k for k in set(old) | set(data) if old.get(k) != data.get(k))
print(json.dumps({"changed": keys, "reload": bool(keys) and set(keys) <= RELOADABLE}))
new = json.dumps(data, indent=2) + "\n"
if changed and (why := refused(new)):
    sys.exit(f"dockerd would not start with this {path}, which stays as it was: {why}")

if check:
    sys.exit(10 if changed else 0)
if changed:
    write_atomic(path, new, 0o644)
write_atomic(record, json.dumps(sorted(want)) + "\n", 0o644)
sys.exit(10 if changed else 0)
