"""A program of a pinned container image, kept beside the clone's git objects, for every
checkout and every host that sees it, and run as any other.

    image_tool.kept(prometheus_container, "/bin/promtool", docker)

A check that ran the program in a container each time could not be kept by the step cache
(scripts/deepops/check_cache.py sees nothing a container reads), so it ran again with nothing
changed; one kept by each host ran again on every host it had not run on. DOCKER is a function that runs docker with its arguments (subprocess.run's
keywords), so a test passes its guarded one (tests/lib/containers.py). The image needs a `cat`.
Standard library only.
"""

import functools
import os
import re
import subprocess
import tempfile
from pathlib import Path


@functools.cache
def home():
    """The clone's shared git directory; outside a git checkout, the account's cache."""
    here = Path(__file__).resolve().parent
    done = subprocess.run(
        ["git", "-C", here, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, check=False,
    )  # fmt: skip
    if done.returncode == 0:
        return Path(os.fsdecode(done.stdout).rstrip("\n")) / "deepops-image-tools"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "deepops" / "image-tools"


def place(image, program):
    """Where PROGRAM of IMAGE is kept: by the image's whole name, its tag and digest."""
    return home() / (Path(program).name + "-" + re.sub(r"[^\w.-]+", "_", image))


def kept(image, program, docker):
    """The path of PROGRAM of IMAGE on this host, copied out of the image the first time."""
    tool = place(image, program)
    if not tool.exists():
        tool.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, part = tempfile.mkstemp(dir=tool.parent)
        try:
            with open(fd, "wb") as f:
                got = docker(
                    "run", "--rm", "--entrypoint", "cat", image, program, stdout=f, stderr=subprocess.PIPE
                )
            if got.returncode != 0:
                said = got.stderr.decode(errors="replace") if isinstance(got.stderr, bytes) else got.stderr
                raise RuntimeError(f"no {program} out of {image}: {said}")
            os.chmod(part, 0o700)
            os.replace(part, tool)  # whole or not at all: checks run side by side
        except BaseException:
            os.unlink(part)
            raise
    return str(tool)
