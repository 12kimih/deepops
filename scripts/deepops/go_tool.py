#!/usr/bin/env python3
"""The Go release the checks run (scripts/check.sh), so that no host needs one installed.

    go_tool.py     print the directory of its programs, fetched and unpacked if need be

The release's own archive, by the digest go.dev publishes for it (https://go.dev/dl/), is kept
beside the clone's git objects, as image_tool.py's programs are: fetched once for every
checkout and every host that sees the clone, and compared before it is unpacked, 15,000
files, in this host's own cache (XDG_CACHE_HOME, which check.sh puts on the scratch root).
scripts/deepops/go/ holds the go the steps find. Standard library only.
"""

import fcntl
import hashlib
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import image_tool  # noqa: E402

# upstream: git https://github.com/golang/go go(\d+)\.(\d+)\.(\d+)
GO_VERSION = "1.27.5"
SHA256 = {
    "amd64": "174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91",
    "arm64": "6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb",
}
MACHINES = {"x86_64": "amd64", "aarch64": "arm64"}
URL = "https://go.dev/dl/{}"
TIMEOUT = 60


def digest(path):
    found = hashlib.sha256()
    with open(path, "rb") as f:
        while part := f.read(1 << 20):
            found.update(part)
    return found.hexdigest()


def archive(name, wanted, fetch=urllib.request.urlopen):
    """The release's archive NAME beside the clone, fetched the first time; a RuntimeError
    where it is not the one with the digest WANTED."""
    kept = image_tool.home() / name
    if not kept.exists():
        kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, part = tempfile.mkstemp(dir=kept.parent)
        try:
            with open(fd, "wb") as f, fetch(URL.format(name), timeout=TIMEOUT) as answer:
                shutil.copyfileobj(answer, f)
            _same(part, name, wanted)
            os.replace(part, kept)  # whole or not at all: checks run side by side
        except BaseException:
            os.unlink(part)
            raise
    _same(kept, name, wanted)
    return kept


def _same(path, name, wanted):
    got = digest(path)
    if got != wanted:
        raise RuntimeError(f"{path}: {name} has the digest {got}, not {wanted} (scripts/deepops/go_tool.py)")


def directory(fetch=urllib.request.urlopen):
    """The directory of this release's programs on this host."""
    machine = MACHINES[platform.machine()]
    name = f"go{GO_VERSION}.linux-{machine}.tar.gz"
    caches = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "deepops-go"
    place = caches / f"{GO_VERSION}-{SHA256[machine][:12]}"
    if not place.exists():
        caches.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(caches / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # the steps that want it at once wait for one copy
            if not place.exists():
                with (
                    tempfile.TemporaryDirectory(dir=caches) as part,
                    tarfile.open(archive(name, SHA256[machine], fetch)) as packed,
                ):
                    packed.extractall(part, filter="tar")
                    os.rename(Path(part) / "go", place)
    return place / "bin"


def main(argv):
    cli.parser(__doc__).parse_args(argv)
    try:
        print(directory())
    except (OSError, RuntimeError) as e:
        print(f"no Go for the checks: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
