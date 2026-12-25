"""How a host's live cluster_tools package compares with this checkout's
(roles/cluster_tools_lib/tasks/required.yml), in one filter: every play that installs a
program of the package asks it on every host, and the same worked out in nested templates
took each most of a second (2026-12-26).
"""


def live_package(lines, required, checkout=None):
    """LINES: what sha256sum said of the live package's files. REQUIRED, CHECKOUT: {file:
    sha256} of the modules the play's programs use, and of this checkout's whole package.
    {"other": the REQUIRED files that are not there or hold something else, sorted;
     "whole": whether every file of CHECKOUT is there as it is;
     "same": the files this answer settles for the rest of the run}"""
    live = {}
    for line in lines or []:
        digest, _, name = line.partition(" ")
        live[name.lstrip(" *")] = digest
    checkout = checkout or {}
    whole = bool(checkout) and all(live.get(name) == digest for name, digest in checkout.items())
    return {
        "other": sorted(name for name, digest in required.items() if live.get(name) != digest),
        "whole": whole,
        "same": sorted({*required, *(checkout if whole else ())}),
    }


class FilterModule:
    def filters(self):
        return {"live_package": live_package}
