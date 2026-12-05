"""A maintenance window's works, each with the settings its own role holds.

    {{ maintenance_window_works | maintenance_works(people_logins, home_root, home_mode, private) }}

A site names a work and what is its own to say (a move's source); the rest comes from
where it is already declared, so nothing is stated twice: a move_to_owners work takes
the roster's active people ({UID: login}), the homes' root and mode, and the
subdirectory from-<the source's name>; a private_dirs work takes what
roles/login_private_dirs wrote for it (PRIVATE: tasks_from window). A setting the site
gives wins. cluster_tools.maintenance_window checks each work whole.
"""

import os


def maintenance_works(works, logins, home_root, home_mode, private):
    out = []
    for work in works or []:
        if not isinstance(work, dict) or "kind" not in work:
            raise ValueError(f"a work names its kind: {work!r}")
        if work["kind"] == "move_to_owners":
            if not str(work.get("source", "")).startswith("/"):
                raise ValueError(f"move_to_owners: source is an absolute directory: {work!r}")
            derived = {
                "home_root": home_root,
                "home_mode": home_mode,
                "logins": {str(uid): login for uid, login in dict(logins).items()},
                "subdir": "from-" + os.path.basename(work["source"].rstrip("/")),
                "remove_source": True,
            }
        elif work["kind"] == "private_dirs":
            if not private:
                raise ValueError(
                    "private_dirs: roles/login_private_dirs gave no settings (its tasks_from window)"
                )
            derived = dict(private)
        else:
            derived = {}
        out.append({**derived, **work})
    return out


class FilterModule:
    def filters(self):
        return {"maintenance_works": maintenance_works}
