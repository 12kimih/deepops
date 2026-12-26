"""What Docker's own configuration says, for the roles that use its command.

    {{ auths | docker_login_kept(registry) }}
        -> the entry of REGISTRY in config.json's "auths", none without one

docker login writes an entry under the registry's host name, and older versions under what
they were given (https://nvcr.io/v2); Docker Hub is docker.io, no name at all, or
https://index.docker.io/v1/, under which it is kept.
"""

import re

HUB = {"", "docker.io", "index.docker.io"}


def _host(registry):
    host = re.sub(r"^https?://", "", str(registry)).split("/")[0]
    return "docker.io" if host in HUB else host


def docker_login_kept(auths, registry):
    return next((entry for name, entry in (auths or {}).items() if _host(name) == _host(registry)), None)


class FilterModule:
    def filters(self):
        return {"docker_login_kept": docker_login_kept}
