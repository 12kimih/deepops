"""The one way a test reaches the Docker daemon (host_guard.py keeps every other off it).

    if not containers.available(): skip
    containers.docker("run", "-d", "--rm", "--name", NAME, IMAGE)
    containers.docker("stop", NAME)

The daemon may be a live controller's. Every container and network started here carries
this process's label, and a command on an existing one is refused unless it does; an
image is removed only when built here. No command that picks its own targets (prune,
system, a forced removal of a list) is known here.
"""

import functools
import os
import subprocess
import uuid

import host_guard

LABEL = "deepops.test=" + uuid.uuid4().hex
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


def call(*args, **kw):
    env = {k: v for k, v in os.environ.items() if k not in ("DOCKER_HOST", "CONTAINER_HOST")}
    real = (
        os.environ.get(host_guard.REAL_HOST)
        if host_guard.MARK in os.environ
        else os.environ.get("DOCKER_HOST")
    )
    if real:
        env["DOCKER_HOST"] = real
    return subprocess.run([engine(), *args], env=env, **kw)


@functools.cache
def available():
    """Whether this process can use the Docker daemon: a docker command, and a daemon
    that answers it. A command alone said yes where docker is for administrators only
    (the socket refuses others), and every test that then ran a container failed
    instead of being skipped."""
    if engine() is None:
        return False
    try:
        said = call("version", "--format", "{{.Server.Version}}", capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return False
    return said.returncode == 0 and bool(said.stdout.strip())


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
        return [verb, "--label", LABEL, *rest]
    if verb == "build":
        built.update(rest[i + 1] for i, a in enumerate(rest[:-1]) if a in ("-t", "--tag"))
        return args
    if verb == "network" and rest[:1] == ["create"]:
        return ["network", "create", "--label", LABEL, *rest[1:]]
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


def docker(*args, **kw):
    """docker ARGS, as subprocess.run with KW."""
    return call(*checked(args), **kw)
