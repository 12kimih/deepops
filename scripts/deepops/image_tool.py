"""A program of a pinned container image, kept in the account's cache and run as any other.

    image_tool.kept(prometheus_container, "/bin/promtool", docker)

A check that ran the program in a container each time could not be kept by the step cache
(scripts/deepops/check_cache.py sees nothing a container reads), so it ran again with nothing
changed. DOCKER is a function that runs docker with its arguments (subprocess.run's
keywords), so a test passes its guarded one (tests/lib/containers.py). The image needs a `cat`.
Standard library only.
"""

import os
import re
import subprocess
import tempfile
from pathlib import Path


def place(image, program):
    """Where PROGRAM of IMAGE is kept: by the image's whole name, its tag and digest."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "deepops" / "image-tools"
    return cache / (Path(program).name + "-" + re.sub(r"[^\w.-]+", "_", image))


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
