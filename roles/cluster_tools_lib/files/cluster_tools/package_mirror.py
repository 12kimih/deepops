"""package_mirror: dated snapshots of upstream package repositories on shared storage.

    package-mirror sync [--config FILE]   fetch every repository, then publish a snapshot
    package-mirror show [--config FILE]   the snapshots kept, and the one latest names

The config (roles/package_mirror writes it) names the mirror's directory (root), the
repositories ({name, url, gpgkey, newest_only}), the architectures fetched (arches;
every one a repository holds without it), dnf's download limit (throttle), how
many snapshots are kept beside the pinned ones (keep, pinned), and the node_exporter
textfile with its kept copy (roles/textfile_keep restores it at boot). Under the root:

    .sync/<name>/                    each repository kept in step with its upstream
                                     (dnf reposync: its packages and its own metadata)
    snapshots/<YYYY-MM-DD>/<name>/   a snapshot: the packages linked from .sync (they
                                     take no second space), the metadata copied
    latest -> snapshots/<date>       the newest whole snapshot

A host reads one snapshot (its date, or latest), so every host and image installs the
same versions whenever it installs, and a version moves only with a new snapshot.
A snapshot is published only when every repository was fetched and its packages'
signatures checked against its own key (keyring_argv, and reposync --gpgcheck, which
removes one that fails): a repository that failed leaves latest where it was, and the run
fails naming it. A day's second run
replaces that day's snapshot. Snapshots past keep (oldest first) go, never a pinned one
or the one latest names. Python 3.9 or newer, standard library and dnf only.
"""

import argparse
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from . import config, dates, proc, prom, shares
from .cli import run_main
from .exits import CannotRun
from .files import held, write_textfile

PATH = "/etc/cluster-tools/package-mirror.json"
CONFIG_KEYS = {
    "root": str,
    "repos": list,
    "throttle": str,
    "keep": int,
    "pinned": list,
    "textfile": str,
    "kept": str,
}
CONFIG_OPTIONAL = {"arches": list}
CONFIG_RETIRED = {}
# Matched whole (fullmatch): $ would take a name or a date with a line end after it.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
REPO_KEYS = {"name", "url", "gpgkey", "newest_only"}
METADATA = "repodata"
# One repository's fetch at most: a first one of tens of GB at the throttle's rate.
FETCH_TIMEOUT = 6 * 3600


def load_config(path):
    """The config roles/package_mirror writes (cluster_tools.config), each repository
    with a name, a base URL and the key its packages are signed with."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, retired=CONFIG_RETIRED)
    if not cfg["root"].startswith("/") or cfg["root"].rstrip("/") in ("", "/"):
        raise config.ConfigError(f"{path}: root must be an absolute directory, not {cfg['root']!r}")
    names = set()
    for repo in cfg["repos"]:
        if not isinstance(repo, dict) or set(repo) - REPO_KEYS:
            raise config.ConfigError(f"{path}: repos: an entry has keys {sorted(REPO_KEYS)} only: {repo!r}")
        if not NAME.fullmatch(str(repo.get("name", ""))) or repo["name"] in names:
            raise config.ConfigError(
                f"{path}: repos: a unique name of letters, digits, . _ - is needed: {repo!r}"
            )
        if not re.match(r"^(https?|file)://", str(repo.get("url", ""))):
            raise config.ConfigError(f"{path}: repos: {repo['name']}: url must be http(s):// or file://")
        if not str(repo.get("gpgkey", "")):
            raise config.ConfigError(
                f"{path}: repos: {repo['name']}: gpgkey (the signing key's URL) is needed"
            )
        if not isinstance(repo.get("newest_only", True), bool):
            raise config.ConfigError(f"{path}: repos: {repo['name']}: newest_only is true or false")
        names.add(repo["name"])
    for arch in cfg.get("arches", []):
        if not NAME.fullmatch(str(arch)):
            raise config.ConfigError(f"{path}: arches: an architecture's name, not {arch!r}")
    if cfg["keep"] < 1:
        raise config.ConfigError(f"{path}: keep must be 1 or more")
    for day in cfg["pinned"]:
        if not (isinstance(day, str) and DATE.fullmatch(day)):
            raise config.ConfigError(f"{path}: pinned: dates as YYYY-MM-DD, not {day!r}")
    return cfg


def keyring_argv(repo, keyring):
    """REPO's key (or keys, URLs or paths apart by a space) into the rpm keyring under
    KEYRING, an empty directory. reposync --gpgcheck looks a package's key up in the rpm
    keyring of dnf's install root and reads no gpgkey of the repository: on the host's own
    it took a package any key the host trusts had signed, and removed every package of a
    repository whose key the host does not hold."""
    return ["rpmkeys", "--root", keyring, "--import", *repo["gpgkey"].split()]


def reposync_argv(repo, dest, keyring, throttle, arches=()):
    """dnf reposync for REPO alone, into DEST: the repository from its URL (no .repo file
    of the host is read for it), its packages checked against the keyring under KEYRING
    (keyring_argv: the install root, which nothing is installed into; --releasever=/ reads
    the release from the host, as there is none in it), the host's excludes ignored (a
    mirror is the repository's, not the host's choice), modular packages not filtered, its
    metadata kept, what upstream dropped deleted. With ARCHES, those architectures alone (--arch: "default is all architectures", reposync(8)), so
    --delete removes a package of another that an earlier run fetched."""
    name = repo["name"]
    argv = [
        "dnf", "-q", "-y", f"--installroot={keyring}", "--releasever=/", "reposync",
        f"--repofrompath={name},{repo['url']}", f"--repo={name}",
        f"--setopt={name}.gpgcheck=1",
        f"--setopt={name}.module_hotfixes=1", f"--setopt={name}.skip_if_unavailable=0",
        "--disableexcludes=all", "--gpgcheck", "--download-metadata", "--delete",
        "--remote-time", "--norepopath", f"--download-path={dest}",
    ]  # fmt: skip
    if throttle:
        argv.append(f"--setopt=throttle={throttle}")
    if repo.get("newest_only", True):
        argv.append("--newest-only")
    argv += [f"--arch={a}" for a in arches]
    return argv


def createrepo_argv(dest):
    """createrepo_c over DEST once reposync has fetched it. reposync's metadata is
    upstream's (--download-metadata), which lists every version and architecture upstream
    holds, while --newest-only and --arch fetched only some; reposync(8): "It might be
    useful to update metadata using createrepo_c --update to remove the packages with
    missing RPM files from metadata. Otherwise, DNF ends with an error due to the missing
    files whenever it tries to download older packages." --update reuses the entry of
    each package it holds unchanged, the additional metadata (updateinfo, comps, modules)
    is kept (--keep-all-metadata, createrepo_c(8)'s default), and --retain-old-md 0 keeps
    no file of the metadata it replaces."""
    return ["createrepo_c", "-q", "--update", "--retain-old-md", "0", dest]


def _unread(error):
    """os.walk's onerror: it leaves out a directory that cannot be read without a word."""
    raise error


def link_tree(src, dst):
    """DST as a copy of SRC: each package a hard link (the same file, no second space),
    the metadata (repodata) copied, since reposync may write it again in place, a link to a
    directory (which os.walk does not follow) made anew. A directory that cannot be read
    ends the copy: a snapshot that lacks part of its repository is never published."""

    for here, dirs, files in os.walk(src, onerror=_unread):
        rel = os.path.relpath(here, src)
        target = os.path.join(dst, rel) if rel != "." else dst
        os.makedirs(target, mode=0o755, exist_ok=True)
        in_metadata = rel.split(os.sep)[0] == METADATA
        for d in dirs:
            if os.path.islink(os.path.join(here, d)):
                os.symlink(os.readlink(os.path.join(here, d)), os.path.join(target, d))
        for f in files:
            a, b = os.path.join(here, f), os.path.join(target, f)
            if in_metadata:
                shutil.copy2(a, b)
            else:
                os.link(a, b)


def snapshots(root):
    """The snapshot dates under ROOT, oldest first."""
    where = Path(root) / "snapshots"
    if not where.is_dir():
        return []
    return sorted(p.name for p in where.iterdir() if p.is_dir() and DATE.fullmatch(p.name))


def latest(root):
    """The date latest names, or ""."""
    link = Path(root) / "latest"
    try:
        return Path(os.readlink(link)).name
    except OSError:
        return ""


def recover(root):
    """Make good what a run that was stopped left of a snapshot: one moved aside with none
    in its place goes back (latest may name it, and with it gone every host's mirror was
    empty until the next whole sync), and what was built beside goes."""
    base = Path(root) / "snapshots"
    for name in sorted(os.listdir(base)) if base.is_dir() else ():
        final = base / name.removeprefix(".old-")
        if name.startswith(".new-") or (name.startswith(".old-") and final.exists()):
            shutil.rmtree(base / name, ignore_errors=True)
        elif name.startswith(".old-"):
            (base / name).rename(final)


def publish(root, names, day):
    """Snapshot DAY of the repositories NAMES from .sync, then point latest at it: built
    beside, moved into place whole, so a reader sees the old snapshot or the new one."""
    base = Path(root) / "snapshots"
    base.mkdir(mode=0o755, parents=True, exist_ok=True)
    recover(root)
    new, old = base / f".new-{day}", base / f".old-{day}"
    for name in names:
        link_tree(Path(root) / ".sync" / name, new / name)
    final = base / day
    if final.exists():
        final.rename(old)
    new.rename(final)
    shutil.rmtree(old, ignore_errors=True)
    tmp = Path(root) / ".latest"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(f"snapshots/{day}")
    os.replace(tmp, Path(root) / "latest")


def prune(root, keep, pinned):
    """Remove the snapshots past the newest KEEP, never a PINNED one or latest's. The
    removed dates."""
    days = snapshots(root)
    spare = set(days[-keep:]) | set(pinned) | {latest(root)}
    gone = [d for d in days if d not in spare]
    for d in gone:
        shutil.rmtree(Path(root) / "snapshots" / d)
    return gone


def count_packages(tree):
    """The packages under TREE, 0 where there is none (never fetched); a directory of it that
    cannot be read is an OSError, never one without packages."""
    if not os.path.isdir(tree):
        return 0
    return sum(1 for _, _, files in os.walk(tree, onerror=_unread) for f in files if f.endswith(".rpm"))


def sync(cfg, run=proc.run, today=None, now=time.time):
    """Fetch every repository, publish today's snapshot when all were fetched, prune,
    and write the textfile. The exit status: 0, or 1 when a repository failed."""
    root = cfg["root"]
    if not shares.is_dir(os.path.dirname(root.rstrip("/")) or "/"):
        raise CannotRun(f"{root}: its parent directory is missing (is the shared storage mounted?)")
    os.makedirs(root, mode=0o755, exist_ok=True)
    values, failed = {}, []
    with held(os.path.join(root, ".sync"), "package-mirror sync", wait=0) as holder:
        if holder:
            raise CannotRun(f"another sync runs ({holder})")
        recover(root)
        for repo in cfg["repos"]:
            dest = os.path.join(root, ".sync", repo["name"])
            os.makedirs(dest, mode=0o755, exist_ok=True)
            start = now()
            # The metadata of this run alone: upstream's, then rewritten for what came.
            shutil.rmtree(os.path.join(dest, METADATA), ignore_errors=True)
            with tempfile.TemporaryDirectory(prefix="package-mirror-") as keyring:
                steps = (
                    ("reading its gpgkey", keyring_argv(repo, keyring)),
                    ("reposync", reposync_argv(repo, dest, keyring, cfg["throttle"], cfg.get("arches", []))),
                    ("createrepo_c", createrepo_argv(dest)),
                )
                for step, argv in steps:
                    try:
                        code = run(argv, timeout=FETCH_TIMEOUT, check=False, input=b"").returncode
                    except proc.TimeoutExpired:
                        code = f"timeout after {FETCH_TIMEOUT} s"
                    if code != 0:
                        break
            ok = code == 0 and os.path.isfile(os.path.join(dest, METADATA, "repomd.xml"))
            if not ok:
                failed.append(repo["name"])
                print(f"package-mirror: {repo['name']}: {step} failed ({code})", file=sys.stderr)
            values[prom.key("package_mirror_repo_synced", repo=repo["name"])] = int(ok)
            values[prom.key("package_mirror_repo_sync_seconds", repo=repo["name"])] = round(now() - start, 1)
            values[prom.key("package_mirror_repo_packages", repo=repo["name"])] = count_packages(dest)
        day = today or dates.day(now())
        if not failed and cfg["repos"]:
            publish(root, [r["name"] for r in cfg["repos"]], day)
        gone = prune(root, cfg["keep"], cfg["pinned"])
        for d in gone:
            print(f"package-mirror: removed the snapshot of {d}")
    values[prom.key("package_mirror_snapshots")] = len(snapshots(root))
    newest = latest(root)
    if newest:
        target = Path(root) / "snapshots" / newest
        values[prom.key("package_mirror_last_success_timestamp_seconds")] = int(target.stat().st_mtime)
    write_textfile(cfg["textfile"], prom.render(values), cfg["kept"])
    return 1 if failed else 0


def show(cfg):
    root, now_latest = cfg["root"], latest(cfg["root"])
    for d in snapshots(root):
        marks = [m for m, on in (("latest", d == now_latest), ("pinned", d in cfg["pinned"])) if on]
        print(f"{d}{'  (' + ', '.join(marks) + ')' if marks else ''}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="package-mirror", description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=("sync", "show"))
    ap.add_argument("--config", default=PATH)
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)

    def body():
        cfg = load_config(args.config)
        shares.require(cfg["root"])
        return sync(cfg) if args.action == "sync" else show(cfg)

    return run_main("package-mirror", body)


if __name__ == "__main__":
    sys.exit(main())
