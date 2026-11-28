#!/usr/bin/env python3
"""adopt_database.py LINK DATA_DIR: make LINK (~/.ara/server) a link to DATA_DIR on this host's
own disk, bringing the run history along when LINK is still a directory of its own.

The server's unit runs this before every start (ExecStartPre, as its user), so it runs only
while the server is stopped: the copy is the whole history, with nothing writing beside it
(a move done by a playbook while that playbook recorded through the running server lost the
results written after the copy, and the old server, its home bound into its sandbox, kept
writing to the old directory: ARA 453, 2026-11-29).

  LINK a link to DATA_DIR   nothing to do
  LINK a directory          its database copied into DATA_DIR (sqlite's online backup,
                            checked, renamed into place; a database already there is kept)
                            with settings.yaml; LINK kept aside as LINK.moved-<time>; linked
  LINK missing              linked
  LINK a link elsewhere     refused: another layout, for a person to look at

Prints what it did; exits non-zero on anything it cannot do, which stops the start."""

import shutil
import sqlite3
import sys
import time
from pathlib import Path

NAME = "ansible.sqlite"


def copy_history(home, data):
    """HOME's settings and database into DATA, unless DATA has a database already."""
    target = data / NAME
    if target.exists():
        return "kept the database already in " + str(data)
    if (home / "settings.yaml").is_file() and not (data / "settings.yaml").exists():
        shutil.copy2(home / "settings.yaml", data / "settings.yaml")
    source = home / NAME
    if not source.is_file():
        return "no database to copy"
    partial = data / (NAME + ".partial")
    partial.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(partial)
    try:
        src.backup(dst)
        verdict = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if verdict != "ok":
            raise SystemExit(f"the copy of {source} fails sqlite's integrity check: {verdict}")
    finally:
        dst.close()
        src.close()
    partial.replace(target)
    return f"copied {source} into {data}"


def adopt(link, data, now=None):
    if link.is_symlink():
        if link.resolve() == data.resolve():
            return [f"{link} links {data}"]
        raise SystemExit(
            f"{link} links {link.resolve()}, not {data}: move it aside to let the server adopt it"
        )
    done = []
    if link.is_dir():
        done.append(copy_history(link, data))
        aside = link.with_name(link.name + ".moved-" + time.strftime("%Y%m%d%H%M%S", time.localtime(now)))
        link.rename(aside)
        done.append(f"kept {link} aside as {aside}")
    elif link.exists():
        raise SystemExit(f"{link} is a file, not a directory or a link")
    link.symlink_to(data)
    done.append(f"linked {link} to {data}")
    return done


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__.splitlines()[0])
    link, data = Path(argv[1]), Path(argv[2])
    if not data.is_dir():
        raise SystemExit(f"{data} does not exist (the unit's StateDirectory makes it)")
    if not link.parent.is_dir():
        raise SystemExit(f"{link.parent} does not exist (roles/ara_server makes it)")
    for line in adopt(link, data):
        print(line)


if __name__ == "__main__":
    main(sys.argv)
