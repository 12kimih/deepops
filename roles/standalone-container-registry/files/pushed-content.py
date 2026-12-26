"""The manifests a registry's storage holds that its pull-through cache did not fetch.
Takes the storage root (the filesystem driver's rootdirectory) and prints a JSON list
of "<repository>@<digest>"; [] for a store that holds only what the cache fetched.

A pull-through cache schedules every manifest it fetches for expiry in
scheduler-state.json at the storage root (keys "<repository>@<digest>",
registry/proxy/proxymanifeststore.go and scheduler/scheduler.go of distribution v3),
and removes the manifest when the entry expires. A manifest with no entry was put
there another way: pushed while the registry ran without its proxy section. The cache
still serves such a tag whenever the upstream does not answer for it
(proxytagservice.go), so it must not stay. An expired manifest leaves its revision's
directory behind without the link in it (registry/storage/linkedblobstore.go deletes the
link alone): that is no manifest.
"""

import json
import os
import sys

REPOSITORIES = os.path.join("docker", "registry", "v2", "repositories")
REVISIONS = os.path.join("_manifests", "revisions")


def unread(error):
    """os.walk's onerror: it leaves out what it cannot read in silence, and content pushed
    there would be served as the upstream's. A store that is not there holds nothing."""
    if not isinstance(error, FileNotFoundError):
        raise error


def stored(root):
    """{"<repository>@<algorithm>:<hex>"} of every manifest revision in the store."""
    top = os.path.join(root, REPOSITORIES)
    found = set()
    for here, dirs, _ in os.walk(top, onerror=unread):
        if os.path.basename(here) != "_manifests":
            continue
        repo = os.path.relpath(os.path.dirname(here), top)
        revisions = os.path.join(here, "revisions")
        for algorithm in sorted(os.listdir(revisions)) if os.path.isdir(revisions) else []:
            for digest in sorted(os.listdir(os.path.join(revisions, algorithm))):
                if os.path.exists(os.path.join(revisions, algorithm, digest, "link")):
                    found.add(f"{repo}@{algorithm}:{digest}")
        dirs[:] = []
    return found


def scheduled(root):
    try:
        with open(os.path.join(root, "scheduler-state.json")) as f:
            return set(json.load(f) or {})
    except FileNotFoundError:
        return set()


def main():
    root = sys.argv[1]
    print(json.dumps(sorted(stored(root) - scheduled(root))))


if __name__ == "__main__":
    main()
