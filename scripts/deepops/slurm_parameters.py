#!/usr/bin/env python3
"""Slurm's own parameter tables, pinned: what each of its config files may say.

    scripts/deepops/slurm_parameters.py SOURCE_DIR [--older SOURCE_DIR]...
                                    write plugins/filter/slurm_parameters.json
    scripts/deepops/slurm_parameters.py SOURCE_DIR [--older SOURCE_DIR]... --check

SOURCE_DIR is the release's source tree (the slurm_version tarball, or the SchedMD
repository at its tag). Slurm reads each file through an s_p_options_t table: the key,
its type and, for a key it no longer honours, _defunct_option. This copies the tables
roles/slurm renders against (plugins/filter/slurm_conf.py), so a key that is misspelt,
belongs to another file or was retired in this release fails the deploy, not slurmctld:

    slurm.conf          src/common/read_config.c     slurm_conf_options
    slurm.conf node     src/common/read_config.c     _nodename_options (NodeName= lines)
    slurm.conf partition                             _partition_options (PartitionName=)
    cgroup.conf         src/interfaces/cgroup.c      options of _read_slurm_cgroup_conf
    mpi.conf            src/plugins/mpi/pmix/mpi_pmix.c  pmix_options
    gres.conf           src/interfaces/gres.c        _gres_conf_options
    gres.conf line                                   _gres_options (Name= / NodeName= lines)
    slurmdbd.conf       src/slurmdbd/read_config.c   options of read_slurmdbd_conf

--older names the tree of a release some host of a cluster may still run: each an upgrade
may start from (slurm_upgrade_max_majors), a site held back being at one of them. "later"
then lists, for that release, the keys it does not know ("unread": one of
them in a file stops every command and daemon of it) and those it reads as another type
("retyped"). No file roles/slurm renders for that release has one of the first.

"patches" lists, for each patch the role can build Slurm with (roles/slurm/files/patches,
slurm_patches), the keys it adds: a Slurm built without it stops at them as an older one does.

Run it when a patch changes, and when slurm_version (roles/slurm/defaults) changes; the tests check the pinned
version is that one.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "roles" / "slurm" / "files" / "patches"
OUT = ROOT / "plugins" / "filter" / "slurm_parameters.json"

# (file, kind): (source file, the line that opens the table)
TABLES = {
    ("slurm.conf", "global"): ("src/common/read_config.c", "s_p_options_t slurm_conf_options[] = {"),
    ("slurm.conf", "node"): ("src/common/read_config.c", "s_p_options_t _nodename_options[] = {"),
    ("slurm.conf", "partition"): ("src/common/read_config.c", "s_p_options_t _partition_options[] = {"),
    ("cgroup.conf", "global"): ("src/interfaces/cgroup.c", "_read_slurm_cgroup_conf(void)"),
    ("mpi.conf", "global"): ("src/plugins/mpi/pmix/mpi_pmix.c", "s_p_options_t pmix_options[] = {"),
    ("gres.conf", "global"): ("src/interfaces/gres.c", "s_p_options_t _gres_conf_options[] = {"),
    ("gres.conf", "line"): ("src/interfaces/gres.c", "s_p_options_t _gres_options[] = {"),
    ("slurmdbd.conf", "global"): ("src/slurmdbd/read_config.c", "read_slurmdbd_conf(void)"),
}
# The key a record line starts with, which its table leaves to the file's own table.
NAMING = {("slurm.conf", "node"): "NodeName", ("slurm.conf", "partition"): "PartitionName",
          ("gres.conf", "line"): "NodeName"}  # fmt: skip
ENTRY = re.compile(
    r'\{\s*(?:\.key\s*=\s*)?"(\w+)"\s*,\s*(?:\.type\s*=\s*)?(S_P_\w+)\s*(?:,\s*(?:\.handler\s*=\s*)?(\w+))?'
)


def table(text, opening):
    """The entries of the first s_p_options_t table at or after OPENING."""
    start = text.index(opening)
    start = text.index("{", text.index("s_p_options_t", start)) + 1
    end = text.index("{NULL}", start)
    out = {}
    for key, kind, handler in ENTRY.findall(text[start:end]):
        out[key] = {"type": kind.removeprefix("S_P_").lower(), "defunct": handler == "_defunct_option"}
    return out


def version(source):
    m = (
        re.search(r"^\s*Version:\s*(\S+)", (source / "META").read_text(), re.M)
        if (source / "META").exists()
        else None
    )
    return m.group(1) if m else None


def lacking(files, older):
    """{file: {part: {unread: the keys of FILES that OLDER does not know, retyped: those it
    reads as another type}}}, what there is of each."""
    out = {}
    for conf, parts in files.items():
        for kind, keys in parts.items():
            then = older[conf][kind]
            differ = [k for k, v in keys.items() if not v["defunct"] and then.get(k) != v]
            said = {"unread": sorted(k for k in differ if k not in then or then[k]["defunct"]),
                    "retyped": sorted(k for k in differ if k in then and not then[k]["defunct"])}  # fmt: skip
            if differ:
                out.setdefault(conf, {})[kind] = {how: found for how, found in said.items() if found}
    return out


def tables(source):
    """{file: {part: its keys}} of the tree SOURCE."""
    texts = {}
    found = {}
    for (conf, kind), (path, opening) in TABLES.items():
        text = texts.setdefault(path, (source / path).read_text())
        found.setdefault(conf, {})[kind] = table(text, opening)
        if (conf, kind) in NAMING:
            found[conf][kind][NAMING[conf, kind]] = {"type": "string", "defunct": False}
    return found


def added(source, patch, files):
    """{file: {part: the keys}} PATCH adds to FILES, the tables of the tree SOURCE it is for."""
    named = set(re.findall(r"^\+\+\+ b/(\S+)$", patch.read_text(), re.M))
    with tempfile.TemporaryDirectory() as scratch:
        for path in named | {path for path, _ in TABLES.values()}:
            (Path(scratch) / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source / path, Path(scratch) / path)
        subprocess.run(
            ["patch", "--silent", "--strip=1", "--fuzz=0", f"--directory={scratch}", f"--input={patch}"],
            check=True,
        )
        then = tables(Path(scratch))
    new = {conf: {part: {k: v for k, v in keys.items() if k not in files[conf][part]} for part, keys in parts.items()}
           for conf, parts in then.items()}  # fmt: skip
    return {
        conf: kept for conf, parts in new.items() if (kept := {p: keys for p, keys in parts.items() if keys})
    }


def build(source, release, older=()):
    found = tables(source)
    later = {}
    for tree in older:
        said = version(tree)
        if not said:
            raise SystemExit(f"{tree}: no META, so its release is not known")
        later[".".join(said.split(".")[:2])] = lacking(found, tables(tree))
    return {"_comment": f"Generated by scripts/deepops/slurm_parameters.py from Slurm {release}; do not edit.",
            "version": release, "files": found, "later": later,
            "patches": {p.stem: added(source, p, found) for p in sorted(PATCHES.glob("*.patch"))}}  # fmt: skip


def main(argv=None):
    ap = cli.parser(__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("--older", type=Path, action="append", default=[], help="a release a site may be held at")
    ap.add_argument("--release", help="the release, when SOURCE has no META (a git checkout)")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    release = args.release or version(args.source)
    if not release:
        ap.error("no META in the source tree: give --release")
    text = json.dumps(build(args.source, release, args.older), indent=1, sort_keys=True) + "\n"
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            print(
                f"stale: {OUT.relative_to(ROOT)} (run scripts/deepops/slurm_parameters.py)", file=sys.stderr
            )
            return 1
        return 0
    OUT.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
