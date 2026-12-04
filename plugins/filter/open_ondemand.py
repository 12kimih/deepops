"""The copies Open OnDemand's portal generator and package leave beside a generated file.

    {{ found_paths | open_ondemand_copies_to_remove(generated_files) }}

update_ood_portal moves the file it replaces to <file>.<YYYYmmddTHHMMSS> at every change
(no option turns that off), wrote <file>.new beside a file it would not replace, and the
ondemand package's placeholder ood-portal.conf lands as <file>.dpkg-dist at each upgrade.
roles/open_ondemand keeps the newest replaced copy of each file and removes the rest.
"""

import re

DATED = r"\.\d{8}T\d{6}"
OTHER = r"\.(new|dpkg-dist)"


def open_ondemand_copies_to_remove(paths, files, keep=1):
    """Of PATHS, the copies beside each of FILES to remove: every .new and .dpkg-dist,
    and every dated copy but the newest KEEP (the stamp sorts as time). A path that is
    no copy of one of FILES is never named."""
    remove = []
    for base in files:
        dated = sorted(p for p in paths if re.fullmatch(re.escape(base) + DATED, p))
        remove += dated[: max(0, len(dated) - keep)]
        remove += sorted(p for p in paths if re.fullmatch(re.escape(base) + OTHER, p))
    return remove


class FilterModule:
    def filters(self):
        return {"open_ondemand_copies_to_remove": open_ondemand_copies_to_remove}
