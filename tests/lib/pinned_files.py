"""A file a test needs from the network, at the role's pin: fetched once, kept beside the
clone for every host that sees it, as a pinned image is (containers.py), and checked each
time. A test itself reaches nothing beyond its host (strict_unittest.py); like docker pull,
the fetch is a program of its own, whose bytes count only with the pinned checksum."""

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import containers

FETCH_SECONDS = 600


def _is(path, checksum):
    algorithm, _, digest = checksum.partition(":")
    with open(path, "rb") as f:
        return hashlib.file_digest(f, algorithm).hexdigest() == digest


def _directory():
    images = containers.kept("x@sha256:0")
    return images.parent.with_name("deepops-files") if images else None


def pinned(url, checksum, dest):
    """URL's file in DEST, of CHECKSUM (ALGORITHM:HEX), from what is kept or the network."""
    directory = _directory()
    kept = directory / checksum.replace(":", "-") if directory else None
    if kept and kept.is_file() and _is(kept, checksum):
        os.utime(kept)
        shutil.copyfile(kept, dest)
        return dest
    containers.still_fetching()
    done = subprocess.run(
        ["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https", "--proto-redir", "=https",
         "--retry", "2", "--max-time", str(FETCH_SECONDS), "--output", dest, url],
        capture_output=True, text=True, check=False, timeout=3 * FETCH_SECONDS + 60,
    )  # fmt: skip
    if done.returncode:
        raise containers.NotHere(f"{url} is not kept here, and curl did not get it: {done.stderr.strip()}")
    if not _is(dest, checksum):
        Path(dest).unlink()
        raise AssertionError(f"{url}: not the pinned {checksum.partition(':')[0]}")
    if kept:
        directory.mkdir(mode=0o700, exist_ok=True)
        fd, part = tempfile.mkstemp(dir=directory)
        os.close(fd)
        shutil.copyfile(dest, part)
        os.replace(part, kept)
        containers.drop_old(directory)
    return dest
