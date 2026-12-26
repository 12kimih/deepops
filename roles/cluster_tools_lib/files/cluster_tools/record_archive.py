"""record_archive: the records a service deletes by age, kept compressed on a larger disk first.

    record-archive CONFIG.json    once a day: compress what is finished and not yet kept

CONFIG: dir, the archive; records, {name: {kind, path, min_age_days}}. Each record's
files go to <dir>/<name>. Nothing is ever deleted, there or at the source. Two kinds:

  files   every file under path last written min_age_days ago or more: <dir>/<name>/<its
          path>.gz, with the file's own time. One written to again later is kept anew.
  blocks  a Prometheus data directory: every block whose newest sample is min_age_days
          old, as <first day>_<last day>_<block id>.tar.gz. Prometheus merges its blocks
          while they are young, up to a tenth of its retention (its storage page,
          Compaction), and never writes to a finished one: the age must be past that.

Each is written beside its final name, read back whole and compared with the source, then
renamed: a name in the archive is a complete copy. An item that cannot be kept fails the
run and keeps none of the others back: they are deleted by age whether kept or not. The archive directory itself is never
made here: on a filesystem not mounted it is missing, and the run fails rather than fill
the disk under the mount point.

To read an old block: unpack it into an empty directory and start a Prometheus of the same
version on it (--storage.tsdb.path, --storage.tsdb.retention.time=100y).
Python 3.9 or newer, standard library only.
"""

import argparse
import glob
import gzip
import hashlib
import json
import os
import shutil
import stat
import sys
import tarfile
import time
from functools import partial
from pathlib import Path

from . import config, shares
from .cleanup import Disk, walk
from .dates import day
from .exits import NoAnswer
from .files import alone, matching

CONFIG_KEYS = {"dir": str, "records": dict}
CONFIG_OPTIONAL = {}
RECORD_KEYS = {"kind": str, "path": str, "min_age_days": int}
KINDS = ("files", "blocks")
DAY = 86400
PARTIAL = ".partial"
LOCK = "/run/record-archive"  # files.alone adds .lock
CHUNK = 1 << 20
LOCK_WAIT = 3600  # for another run, a person's beside the timer's
FAILURES_NAMED = 5  # of the items that could not be kept


def load_config(path):
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    if not os.path.isabs(cfg["dir"]):
        raise config.ConfigError(f"{path}: dir: {cfg['dir']!r} is no absolute path")
    for name, record in cfg["records"].items():
        wrong = [k for k, kind in RECORD_KEYS.items() if not isinstance((record or {}).get(k), kind)]
        if wrong or set(record) - set(RECORD_KEYS) or record["kind"] not in KINDS or "/" in name:
            raise config.ConfigError(
                f"{path}: records.{name}: needs {', '.join(RECORD_KEYS)}; kind is {' or '.join(KINDS)}"
            )
        if record["min_age_days"] < 1 or not os.path.isabs(record["path"]):
            raise config.ConfigError(f"{path}: records.{name}: an absolute path and at least one day")
    return cfg


class _Hashed:
    """A stream that hashes what passes through it."""

    def __init__(self, stream):
        self.stream, self.sha = stream, hashlib.sha256()

    def read(self, size=-1):
        data = self.stream.read(size)
        self.sha.update(data)
        return data


def _digest(stream):
    sha = hashlib.sha256()
    for data in iter(lambda: stream.read(CHUNK), b""):
        sha.update(data)
    return sha.hexdigest()


def _keep(target, mtime, write, matches):
    """TARGET made by WRITE (a path), kept once MATCHES (a path) says it reads back whole. Its
    owner's alone from the first byte: what a record holds is not everybody's while it is
    being written either."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    beside = target.with_name(target.name + PARTIAL)
    try:
        beside.unlink(missing_ok=True)  # a run that was killed left it, with whatever mode
        os.close(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        write(beside)
        if not matches(beside):
            raise OSError(f"{target}: does not read back as written")
        with open(beside, "rb") as done:
            os.fsync(done.fileno())
        os.utime(beside, (mtime, mtime))
        os.replace(beside, target)
    finally:
        beside.unlink(missing_ok=True)


def keep_file(source, target):
    """SOURCE as TARGET (gzip). One appended to while it was read fails the comparison's
    next run, its time being newer than the copy's."""
    mtime, sums = int(source.stat().st_mtime), {}

    def write(path):
        with open(source, "rb") as raw, gzip.open(path, "wb") as out:
            hashed = _Hashed(raw)
            shutil.copyfileobj(hashed, out, CHUNK)
            sums["source"] = hashed.sha.hexdigest()

    def matches(path):
        with gzip.open(path, "rb") as back:
            return _digest(back) == sums["source"]

    _keep(target, mtime, write, matches)


def _files(top):
    """[(path, lstat)] of the regular files under the directory TOP, by path."""
    found = walk(Disk, str(top), os.lstat(top).st_dev, (), [float("inf")])
    return sorted((Path(path), st) for path, st in found if stat.S_ISREG(st.st_mode))


def keep_tree(source, target, mtime):
    """The directory SOURCE as TARGET (tar.gz), every file of it compared."""
    files = {p.relative_to(source).as_posix(): p for p, _ in _files(source)}

    def write(path):
        with tarfile.open(path, "w:gz") as tar:
            for name, file in files.items():
                tar.add(file, arcname=f"{source.name}/{name}", recursive=False)

    def matches(path):
        found = {}
        with tarfile.open(path, "r:gz") as tar:
            for member in tar:
                found[member.name] = _digest(tar.extractfile(member))
        want = {}
        for name, file in files.items():
            with open(file, "rb") as raw:
                want[f"{source.name}/{name}"] = _digest(raw)
        return found == want

    _keep(target, mtime, write, matches)


def due_files(path, before):
    """[(file, its name in the archive)] of the files under PATH written before BEFORE."""
    return [(p, f"{p.relative_to(path).as_posix()}.gz") for p, st in _files(path) if st.st_mtime < before]


def due_blocks(path, before, failed):
    """[(block, its name in the archive, its newest sample's time)] of the Prometheus data
    directory PATH's blocks that end before BEFORE; one that does not say when is in FAILED."""
    out = []
    for meta in map(Path, matching(f"{glob.escape(str(path))}/*/meta.json")):
        try:
            about = json.loads(meta.read_text())
            first, last = about["minTime"] // 1000, about["maxTime"] // 1000
            target = f"{day(first)}_{day(last)}_{about['ulid']}.tar.gz"
        except (OSError, ValueError, KeyError, TypeError) as e:
            if meta.exists():  # else removed by age since the look
                failed.append(f"{meta}: {type(e).__name__}: {e}")
            continue
        if last < before:
            out.append((meta.parent, target, last))
    return out


def _each(source, copy, keep, failed):
    """How many, 0 or 1, of SOURCE this kept: KEEP(SOURCE, COPY) where no copy is there as new
    as it. One that cannot be kept is in FAILED. One removed or renamed since the look is not
    here to keep."""
    try:
        return keep(source, copy)
    except (OSError, ValueError, EOFError, tarfile.TarError) as e:
        if source.exists():
            failed.append(f"{source}: {type(e).__name__}: {e}")
        return 0


def _new_file(file, copy):
    if copy.exists() and int(copy.stat().st_mtime) >= int(file.stat().st_mtime):
        return 0
    keep_file(file, copy)
    return 1


def _new_block(last, block, copy):
    if copy.exists():
        return 0
    keep_tree(block, copy, last)
    return 1


def archive(root, name, record, now, log=print):
    """How many items of RECORD this run kept. OSError once all were tried, where some could
    not be."""
    path, kept, before = Path(record["path"]), 0, now - record["min_age_days"] * DAY
    failed = []
    shares.require(str(path))
    if not shares.is_dir(path):
        raise OSError(f"{name}: {path} is no directory")
    if record["kind"] == "blocks":
        for block, target, last in due_blocks(path, before, failed):
            kept += _each(block, root / name / target, partial(_new_block, last), failed)
    else:
        for file, target in due_files(path, before):
            kept += _each(file, root / name / target, _new_file, failed)
    log(f"record archive: {name}: {kept} kept")
    if failed:
        more = f" and {len(failed) - FAILURES_NAMED} more" if len(failed) > FAILURES_NAMED else ""
        raise OSError(f"{len(failed)} not kept: {'; '.join(failed[:FAILURES_NAMED])}{more}")
    return kept


def run(cfg, now=None, log=print):
    """Every record in turn; one that fails stops no other, and fails the run."""
    now, root, failed = time.time() if now is None else now, Path(cfg["dir"]), []
    shares.require(str(root))
    if not shares.is_dir(root):
        raise OSError(f"{root} is no directory: is its filesystem mounted?")
    for name, record in cfg["records"].items():
        try:
            archive(root, name, record, now, log)
        except (NoAnswer, OSError, ValueError, KeyError, EOFError, tarfile.TarError) as e:
            failed.append(name)
            print(f"record-archive: {name}: {type(e).__name__}: {e}", file=sys.stderr)
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="record-archive", description=__doc__.split("\n")[0])
    ap.add_argument("config")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
        with alone(LOCK, "record-archive", LOCK_WAIT):
            return run(cfg)
    except (config.ConfigError, NoAnswer, OSError) as e:
        print(f"record-archive: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
