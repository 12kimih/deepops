"""package_copies: remove the copies package upgrades leave beside configuration files.

    package-copies [--records PATH] [--root DIR]

dpkg, ucf, package scripts and Ubuntu's installer keep the version they replace
(.dpkg-old, .ucf-old, .update-old, .curtin.orig) and the one they would have installed
over a changed file (.dpkg-dist, .ucf-dist; rpm's .rpmnew). Nothing reads them again, and
every upgrade can leave more: ca-certificates' postinst leaves one each time its
certificate list changes. apt starts this after each dpkg run and dnf after each
transaction (roles/os_updates), so an upgrade cleans up after itself whoever ran it.

rpm's .rpmsave and .rpmorig stay here: rpm moves the host's own changed file there and puts
the package's in its place, or removes a package whose file was changed, so the copy is
what someone wrote and the file no longer holds. A deploy settles them (roles/stale_files).

What goes is host_audit.superseded_copy's judgment, the one roles/stale_files removes by:
an offer beside a file changed by hand stays and is reported (host_drift). Each removal is
printed (the journal) with what the copy held against the file, never of a file not
readable by everyone. --records: the component record (roles/component_record), the files
roles write. Only a package's copies are taken here, never an editor's or a person's.
Python 3.9 or newer, standard library only.
"""

import argparse
import os
import sys

from . import host_audit, package_files
from .cli import run_main


# The host's own file as rpm moved it away, never a package's version.
MOVED_AWAY = (".rpmsave", ".rpmorig")


def removable(root, claimed, shipped, owned):
    """{path: why} of the packages' copies under ROOT that hold nothing the host needs."""
    found = {}
    for path in host_audit.prompt_copies(root):
        match = host_audit.PROMPT_COPY.fullmatch(path)
        if not (match.group("offer") or match.group("replaced")) or path.endswith(MOVED_AWAY):
            continue
        if package_files.canonical(path) in owned:
            continue
        why = host_audit.superseded_copy(path, shipped, claimed)
        if why:
            found[path] = why
    return found


def run(root, records, out=None):
    claimed = host_audit.record_claims(records)[0] if records else set()
    owned = {package_files.canonical(p) for p in package_files.owned_paths()}
    found = removable(root, claimed, package_files.shipped_checksums(), owned)
    held = host_audit.copy_diffs(found)
    for path, why in found.items():
        try:
            os.unlink(path)
        except FileNotFoundError:
            continue
        print(f"removed {path}: {why}", file=out or sys.stdout)
        print(
            held[path].get("diff") or f"({held[path].get('skipped', 'the same text')})",
            file=out or sys.stdout,
        )


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="package-copies", description="Remove the copies upgrades leave in /etc."
    )
    ap.add_argument("--records", default="")
    ap.add_argument("--root", default="/etc")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    return run_main("package-copies", lambda: run(args.root, args.records))


if __name__ == "__main__":
    sys.exit(main())
