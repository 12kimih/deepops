"""The one way a test reaches the Docker daemon (host_guard.py keeps every other off it).

    if not containers.available(): skip
    containers.docker("run", "-d", "--rm", "--name", NAME, IMAGE)
    containers.docker("stop", NAME)

The daemon may be a live controller's. Every container and network started here carries
this process's label, and a command on an existing one is refused unless it does; an
image is removed only when built here. No command that picks its own targets (prune,
system, a forced removal of a list) is known here.

Each also carries the process that made it (PROCESS: the boot, its PID and its start
time). A test ended before its cleanup ran (a check's fail-fast or time limit kills it)
leaves its --rm container running for good, a Grafana for days (2026-12-15); the first
test that asks for the daemon (available()) removes those whose process is gone (reap),
and nothing else.
"""

import functools
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import host_guard

LABEL = "deepops.test=" + uuid.uuid4().hex
BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def process(pid):
    """<boot id>:<pid>:<start time> of the process PID (proc(5) stat, field 22), or None
    when it is gone: a PID used again is another process."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return f"{BOOT}:{pid}:{fields[19]}"


PROCESS = "deepops.test.process=" + process(os.getpid())
# Options of exec, stop, logs... that take a value as the next word.
VALUED = {"-t", "--time", "--timeout", "-s", "--signal", "-u", "--user", "-w", "--workdir", "-e", "--env",
          "--ip", "-f", "--format", "-n", "--tail"}  # fmt: skip
READS_ANY = ({"info"}, {"version"}, {"image", "inspect"})
built = set()


class NotOurs(Exception):
    """A test named a container, network or image it did not make."""


@functools.cache
def engine():
    return host_guard.real("docker")


def call(*args, run=subprocess.run, **kw):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "CONTAINER_HOST")}
    real = (
        os.environ.get(host_guard.REAL_HOST)
        if host_guard.MARK in os.environ
        else os.environ.get("DOCKER_HOST")
    )
    if real:
        env["DOCKER_HOST"] = real
    return run([engine(), *args], env=env, **kw)


@functools.cache
def available():
    """Whether this process can use the Docker daemon: a docker command, and a daemon
    that answers it. A command alone said yes where docker is for administrators only
    (the socket refuses others), and every test that then ran a container failed
    instead of being skipped. Where it does, what killed tests left goes first (reap)."""
    if engine() is None:
        return False
    try:
        said = call("version", "--format", "{{.Server.Version}}", capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return False
    if said.returncode == 0 and said.stdout.strip():
        try:
            reap()
        except subprocess.TimeoutExpired:
            pass  # the next test's process tries again
        return True
    return False


def gone(maker):
    """Whether the process MAKER (a PROCESS label's value) no longer runs."""
    boot, _, rest = maker.partition(":")
    return boot != BOOT or process(rest.partition(":")[0]) != maker


def reap():
    """Remove the containers, then the networks, a test process left behind: only those
    labelled with a process (PROCESS) that is gone."""
    key = PROCESS.split("=")[0]
    for listing, remove in ((["ps", "-a"], ["rm", "-f"]), (["network", "ls"], ["network", "rm"])):
        said = call(*listing, "--filter", f"label={key}", "--format", '{{.ID}} {{.Label "%s"}}' % key,
                    capture_output=True, text=True, timeout=60)  # fmt: skip
        left = [
            line.split()[0]
            for line in said.stdout.splitlines()
            if len(line.split()) == 2 and gone(line.split()[1])
        ]
        if said.returncode == 0 and left:
            call(*remove, *left, capture_output=True, timeout=120)


def words(args, valued=VALUED):
    """The words of ARGS that are no option and no option's value (an option in VALUED)."""
    out, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg.startswith("-"):
            skip = arg in valued
        else:
            out.append(arg)
    return out


def ours(kind, name):
    if not name:
        raise NotOurs(f"no {kind} named")
    field = ".Config.Labels" if kind == "container" else ".Labels"
    key, value = LABEL.split("=")
    said = call(
        kind, "inspect", "--format", '{{index %s "%s"}}' % (field, key), name, capture_output=True, text=True
    )
    if said.returncode == 0 and said.stdout.strip() != value:
        raise NotOurs(f"{kind} {name} was not started by this test")
    return said.returncode == 0


def checked(args):
    """ARGS with the label where they start something; NotOurs for what is not this
    process's, ValueError for a command not known here."""
    args = [str(a) for a in args]
    verb, rest = args[0], args[1:]
    if verb in ("run", "create"):
        return [verb, "--label", LABEL, "--label", PROCESS, *rest]
    if verb == "build":
        built.update(rest[i + 1] for i, a in enumerate(rest[:-1]) if a in ("-t", "--tag"))
        return args
    if verb == "network" and rest[:1] == ["create"]:
        return ["network", "create", "--label", LABEL, "--label", PROCESS, *rest[1:]]
    if verb == "network" and rest[:1] == ["connect"]:
        network, container = words(rest[1:])
        ours("network", network), ours("container", container)
        return args
    if verb == "network" and rest[:1] == ["rm"]:
        for name in words(rest[1:]) or [""]:
            ours("network", name)
        return args
    if verb in ("exec", "logs", "port"):
        ours("container", (words(rest) or [""])[0])
        return args
    if verb in ("stop", "kill", "rm"):
        for name in words(rest, () if verb == "rm" else VALUED) or [""]:  # rm -f is --force
            ours("container", name)
        return args
    if verb == "rmi":
        for name in words(rest, ()) or [""]:
            if name not in built:
                raise NotOurs(f"image {name} was not built by this test")
        return args
    if {verb} in READS_ANY or {verb, *rest[:1]} in READS_ANY:
        return args
    raise ValueError(f"docker {verb}: not a command tests may run (tests/lib/containers.py)")


# The most a pull may take: a gigabyte over a slow network. The time of the step it is part
# of begins anew while it runs (still_fetching): it waits on the network, and is not stuck.
PULL_SECONDS = 1500
PINNED = re.compile(r"@sha256:[0-9a-f]{64}$")


class NotHere(Exception):
    """An image this host has not, and could not get in time."""


def still_fetching():
    """Have scripts/check.sh count the time of the step this runs in from now: by its file
    of the step's process, beside the one a refused command is written to."""
    log = os.environ.get("DEEPOPS_HOST_GUARD_LOG", "")
    if log.endswith(".host") and os.path.exists(step := log.removesuffix(".host") + ".pid"):
        os.utime(step)


# How long an image nobody loaded stays beside the clone.
KEPT_DAYS = 14


def kept(image):
    """Where IMAGE (NAME@sha256:DIGEST) is kept for every host that sees the clone, or None
    outside one: once pulled, no other host asks the network for it."""
    done = subprocess.run(
        ["git", "-C", Path(__file__).parent, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, check=False,
    )  # fmt: skip
    if done.returncode:
        return None
    return (
        Path(os.fsdecode(done.stdout).rstrip("\n")) / "deepops-images" / (image.rpartition(":")[2] + ".tar")
    )


def load(image, archive):
    """Whether ARCHIVE gave IMAGE: loaded, it goes by its digest, which the engine checks as it
    loads; the name is put to that."""
    if not archive or not archive.exists():
        return False
    os.utime(archive)
    name, _, digest = image.partition("@")
    return all(
        call(*args, capture_output=True).returncode == 0
        for args in (("load", "--input", archive), ("tag", digest, name), ("image", "inspect", image))
    )


def drop_old(directory):
    """What nobody used for KEPT_DAYS goes from DIRECTORY."""
    for path in directory.iterdir():
        if time.time() - path.stat().st_mtime > KEPT_DAYS * 86400:
            path.unlink(missing_ok=True)


def keep(image, archive):
    """IMAGE in ARCHIVE, whole or not at all, and those nobody loaded for KEPT_DAYS gone."""
    if not archive:
        return
    archive.parent.mkdir(mode=0o700, exist_ok=True)
    part = archive.with_suffix(f".{uuid.uuid4().hex}")
    try:
        if call("save", "--output", part, image, capture_output=True).returncode == 0:
            os.replace(part, archive)
    finally:
        part.unlink(missing_ok=True)
    drop_old(archive.parent)


@functools.cache
def fetch(image):
    """IMAGE on this host, pulled when it is not. docker run pulls too, inside the time its
    caller gives the container to start: on a host's first run over a slow network each test
    ran out of it, and said docker run was slow (2026-12-26)."""
    if call("image", "inspect", image, capture_output=True).returncode == 0:
        return
    archive = kept(image)
    if load(image, archive):
        return
    said = ""
    with tempfile.TemporaryFile() as err:
        pull = call("pull", "--quiet", image, stdout=subprocess.DEVNULL, stderr=err, run=subprocess.Popen)
        until = time.monotonic() + PULL_SECONDS
        while pull.poll() is None and time.monotonic() < until:
            still_fetching()
            time.sleep(1)
        if pull.poll() is None:
            pull.kill()
            said = f"not in {PULL_SECONDS} s"
        failed = pull.wait() != 0
        err.seek(0)
        if failed and not said:
            said = err.read().decode(errors="replace").strip() or f"docker pull ended with {pull.returncode}"
    if said:
        raise NotHere(f"{image} is not on this host, and docker pull did not get it: {said}. "
                      "A pull goes on from what came: docker pull it, or run the check again.")  # fmt: skip
    keep(image, archive)


def docker(*args, **kw):
    """docker ARGS, as subprocess.run with KW; the pinned image of a container to run is
    there first (fetch)."""
    args = checked(args)
    if args[0] in ("run", "create"):
        for image in filter(PINNED.search, args):
            fetch(image)
    return call(*args, **kw)
