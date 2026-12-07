"""tmpfiles.d(5): how the host's own rules keep a directory.

cat_config | tmpfiles_rule("/tmp") -> {"type": "D", "age": "30d"}

CAT_CONFIG is `systemd-tmpfiles --cat-config`, every rule in the order systemd reads
them (a file in /etc over one of the same name in /usr/lib). The first rule that
creates PATH decides, as for systemd-tmpfiles. "D" when its contents go at boot (D),
"d" otherwise (d, v, q, Q keep them), and "d" with no age when no rule creates it (as
Ubuntu leaves /var/tmp). AGE is the rule's cleanup age without its "~", "" for none.

stat_results | user_dir_parents_shared(tmpfiles_text) -> the directories a role must not
close for its per-user directories (roles/user_dir_parents).
"""

import posixpath
import re

CREATE = ("d", "D", "v", "q", "Q")


# Directories of the system (hier(7)), by path: every top-level one, and those programs
# and packages share below them.
SYSTEM_DIRS = re.compile(
    r"/[^/]*"
    r"|/(?:usr|usr/local|etc|dev|proc|sys|boot)/.*"
    r"|/(?:var/)?run/(?:lock|user|shm)(?:/.*)?"
    r"|/var/(?:backups|cache|crash|lib|local|lock|log|mail|opt|run|spool|tmp)"
)


def tmpfiles_rule(cat_config, path):
    for line in str(cat_config).splitlines():
        fields = line.split()
        if not fields or fields[0].startswith("#") or len(fields) < 2:
            continue
        kind = fields[0].rstrip("!-=~^+")
        if kind not in CREATE or fields[1] != path:
            continue
        age = fields[5].lstrip("~") if len(fields) > 5 and fields[5] != "-" else ""
        return {"type": "D" if kind == "D" else "d", "age": age}
    return {"type": "d", "age": ""}


def user_dir_parents_shared(results, tmpfiles=""):
    """The items of RESULTS (a loop of stat) that are not a role's to close: a system
    directory, or one sticky or writable by all now that TMPFILES (the role's own
    tmpfiles.d file) has no line for."""
    own = {f[1] for f in map(str.split, str(tmpfiles).splitlines()) if len(f) > 1 and f[0] in CREATE}
    shared = []
    for result in results:
        path, stat = posixpath.normpath(result["item"]), result["stat"]
        is_open = stat.get("exists") and int(stat["mode"], 8) & 0o1002
        if SYSTEM_DIRS.fullmatch(path) or (is_open and result["item"] not in own):
            shared.append(result["item"])
    return shared


class FilterModule:
    def filters(self):
        return {"tmpfiles_rule": tmpfiles_rule, "user_dir_parents_shared": user_dir_parents_shared}
