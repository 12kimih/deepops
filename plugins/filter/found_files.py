"""Filters over what ansible.builtin.find returned (its `files`: path, isdir, islnk, uid,
mode, ...), so a role reads a directory once instead of one stat per person.

A loop of stat over every person is one remote call each: with a few hundred people and
three directories a run spent over ten minutes there (roles/enroot). find lists each
parent in one call, without following links, as stat did.
"""

import posixpath

PLACEHOLDER = "$(id -u)"


def found_named(files, names):
    """{name: file} for each of FILES whose base name is one of NAMES."""
    wanted = set(names)
    return {posixpath.basename(f["path"]): f for f in files if posixpath.basename(f["path"]) in wanted}


def user_places_not_owned(files, places, uids, placeholder=PLACEHOLDER):
    """Paths of FILES at a person's place (one of PLACES with a UID of UIDS for the
    PLACEHOLDER) that are not that person's own directory: anything else, a link, or a
    directory another account owns. Sorted."""
    owner = {place.replace(placeholder, str(uid)): int(uid) for place in places for uid in uids}
    return sorted(
        f["path"]
        for f in files
        if f["path"] in owner and (f.get("islnk") or not f.get("isdir") or int(f["uid"]) != owner[f["path"]])
    )


class FilterModule:
    def filters(self):
        return {"found_named": found_named, "user_places_not_owned": user_places_not_owned}
