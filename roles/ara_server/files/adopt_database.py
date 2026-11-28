#!/usr/bin/env python3
"""adopt_database.py HOME_DIR DATA_DIR: copy the run history from HOME_DIR (~/.ara/server, a
real directory) into DATA_DIR on this host's own disk, once (roles/ara_server, tasks/data_dir.yml).

The database goes through sqlite's online backup, so the copy is consistent while the server
and a run keep writing; it is written beside its final name, checked (PRAGMA integrity_check)
and renamed into place, so DATA_DIR never holds half a database. settings.yaml goes along
as it is: its paths name ~/.ara/server, which becomes a link to DATA_DIR. Prints "copied", or
"kept" when DATA_DIR already has a database (nothing is overwritten)."""

import shutil
import sqlite3
import sys
from pathlib import Path

NAME = "ansible.sqlite"


def adopt(home, data):
    target = data / NAME
    if target.exists():
        return "kept"
    if (home / "settings.yaml").is_file():
        shutil.copy2(home / "settings.yaml", data / "settings.yaml")
    source = home / NAME
    if source.is_file():
        partial = data / (NAME + ".partial")
        partial.unlink(missing_ok=True)
        src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        dst = sqlite3.connect(partial)
        try:
            src.backup(dst)
            verdict = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if verdict != "ok":
                raise SystemExit(f"the copy of {source} fails sqlite's integrity check: {verdict}")
            # The copy keeps the source's journal mode (WAL): one file once closed.
        finally:
            dst.close()
            src.close()
        partial.replace(target)
    return "copied"


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__.splitlines()[0])
    home, data = Path(argv[1]), Path(argv[2])
    if home.is_symlink() or not home.is_dir():
        raise SystemExit(f"{home} is not a directory of its own")
    if not data.is_dir():
        raise SystemExit(f"{data} does not exist")
    print(adopt(home, data))


if __name__ == "__main__":
    main(sys.argv)
