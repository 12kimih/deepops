"""Whether a container reads the configuration files its role gives it
(roles/container_service, config_files).

    {{ service | container_config_unread }}
        -> what is wrong in the request: [] when each file is passed and mounted
    {{ service | container_config_unread(inspect) }}
        -> the same of the running container (`docker inspect` of it: Args, Mounts)

A role writes a file on the host and mounts its directory; the program in the image
reads whatever path its image's command names. When the two differ the container runs
on the image's own file and the role's is never read (the registry image moved its
default from /etc/docker/registry to /etc/distribution). So each file in config_files
must be:

  passed     named in the container's arguments, as a word of its own or as the value
             of one (--config.file=PATH, or file://PATH where the program takes a URL):
             the program reads that path whatever the image's default is
  mounted    under the destination of one of the service's mounts, and in the running
             container that destination comes from the mount's own source
"""


def _named(path, args):
    return any(str(a) == path or str(a).endswith(("=" + path, "=file://" + path)) for a in args or [])


def _covering(path, mounts):
    """The mount whose destination holds PATH (the deepest one), or None."""
    best = None
    for mount in mounts or []:
        dst = str(mount.get("dst", "")).rstrip("/")
        if dst and path.startswith(dst + "/") and (best is None or len(dst) > len(best["dst"].rstrip("/"))):
            best = mount
    return best


def container_config_unread(service, inspect=None):
    problems = []
    args = (inspect or {}).get("Args") if inspect is not None else service.get("args")
    running = {
        str(m.get("Destination", "")).rstrip("/"): str(m.get("Source", "")).rstrip("/")
        for m in (inspect or {}).get("Mounts") or []
    }
    for path in service.get("config_files") or []:
        path = str(path)
        if not path.startswith("/"):
            problems.append(f"{path}: not an absolute path in the container")
            continue
        if not _named(path, args):
            problems.append(
                f"{path}: not in the container's arguments, so its program reads its image's default"
            )
        mount = _covering(path, service.get("mounts"))
        if mount is None:
            problems.append(f"{path}: under none of the mounts, so the container sees the image's own file")
        elif inspect is not None:
            dst, src = str(mount["dst"]).rstrip("/"), str(mount["src"]).rstrip("/")
            if running.get(dst) != src:
                problems.append(
                    f"{path}: {dst} in the container comes from {running.get(dst) or 'the image'}, not {src}"
                )
    return problems


class FilterModule:
    def filters(self):
        return {"container_config_unread": container_config_unread}
