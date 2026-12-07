"""container_conf: where enroot and podman keep each user's files, from their own settings.

    container_conf.py enroot /etc/enroot/enroot.conf KEY
    container_conf.py podman /etc/containers/storage.conf

prints the value as the file has it, for the user's shell to expand ("$(id -u)", "$UID"),
and exits 1 when nothing sets it: the tool's built-in default is then in use. The one
reader: cluster_tools.container_gc imports it, and roles/slurm ships this file beside the
prolog's and epilog's libraries, so they need nothing another role deploys. Python 3.9 or
newer, standard library only, no other module of the package.
"""

import re
import sys
from pathlib import Path

# `IFS=$' \\t=' read -r key value` (/usr/bin/enroot, config::load).
_ENROOT_LINE = re.compile(r"[ \t]*([^ \t=]+)(?:[ \t]*=[ \t]*|[ \t]+)(.*?)[ \t]*")


def enroot_value(conf, key):
    """KEY's value as enroot 4.2 reads it: enroot.conf, then enroot.conf.d/*.conf in name
    order, the first setting that is not empty winning (config::export keeps a value
    already there), and a last line without its newline not read. None when unset."""
    conf = Path(conf)
    for path in [conf, *sorted(Path(f"{conf}.d").glob("*.conf"))]:
        try:
            lines = path.read_text(errors="surrogateescape").split("\n")[:-1]
        except OSError:
            continue
        for line in lines:
            m = _ENROOT_LINE.fullmatch(line)
            if m and m[1] == key and m[2]:
                return m[2]
    return None


def podman_value(conf):
    """rootless_storage_path from a storage.conf (its [storage] table)."""
    try:
        text = Path(conf).read_text()
    except OSError:
        return None
    table = None
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("["):
            table = line.strip("[] ")
        elif table == "storage":
            m = re.fullmatch(r'rootless_storage_path\s*=\s*"([^"]*)"', line)
            if m:
                return m.group(1)
    return None


def main(argv):
    if len(argv) == 4 and argv[1] == "enroot":
        value = enroot_value(argv[2], argv[3])
    elif len(argv) == 3 and argv[1] == "podman":
        value = podman_value(argv[2])
    else:
        print("usage: container_conf.py enroot CONF KEY | podman CONF", file=sys.stderr)
        return 2
    if not value:
        return 1
    print(value)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
