#!/usr/bin/env python3
"""The container images the roles pin, and what their tags point at now.

    image_pins.py list               every pinned image (repo:tag@sha256:...) and where
    image_pins.py check              fail when a pinned tag now points at another digest
    image_pins.py pin IMAGE:TAG ...  print IMAGE:TAG@<index digest>, the line to pin

A role pins an image by tag and digest, so a deploy pulls exactly what was reviewed. To
move to a new release, `pin` the new tag and put the printed line in the role's defaults.
The digest is the registry's own (Docker-Content-Digest) for the multi-platform index,
read with the anonymous token flow every registry here offers (Docker Hub, quay.io,
nvcr.io, ghcr.io). Nothing is pulled.
"""

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
from repo_files import tracked  # noqa: E402

PINNED = re.compile(r"""(?<![\w.:/-])((?:[\w.-]+(?::\d+)?/)?[\w./-]+:[\w.-]+)@(sha256:[0-9a-f]{64})""")
ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])  # fmt: skip


def split(ref):
    """(registry host, repository, tag) of IMAGE:TAG, Docker Hub's rules for a bare name."""
    name, tag = ref.rsplit(":", 1)
    first = name.split("/", 1)[0]
    if "/" in name and ("." in first or ":" in first or first == "localhost"):
        host, repo = name.split("/", 1)
    else:
        host, repo = "registry-1.docker.io", name if "/" in name else f"library/{name}"
    if host == "docker.io":
        host = "registry-1.docker.io"
    return host, repo, tag


def _request(url, token=None, method="HEAD"):
    headers = {"Accept": ACCEPT, "User-Agent": "deepops-image-pins"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.urlopen(urllib.request.Request(url, method=method, headers=headers), timeout=30)


def _registry(url, method="HEAD"):
    """The registry's response to URL, through the anonymous token flow when it asks."""
    try:
        return _request(url, method=method)
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        e.close()  # the error is the response; only its headers are read
        # The registry names where to get an anonymous token for this repository.
        challenge = dict(re.findall(r'(\w+)="([^"]*)"', e.headers.get("WWW-Authenticate", "")))
        query = urllib.parse.urlencode({k: v for k, v in challenge.items() if k in ("service", "scope")})
        with urllib.request.urlopen(f"{challenge['realm']}?{query}", timeout=30) as t:
            body = json.load(t)
        return _request(url, body.get("token") or body.get("access_token"), method=method)


def digest(ref):
    """The index digest IMAGE:TAG points at now."""
    host, repo, tag = split(ref)
    return _registry(f"https://{host}/v2/{repo}/manifests/{tag}").headers["Docker-Content-Digest"]


def tags(ref):
    """Every tag of IMAGE's repository (IMAGE:TAG; the tag is ignored), across pages."""
    host, repo, _ = split(ref)
    found, url = [], f"https://{host}/v2/{repo}/tags/list?n=1000"
    while url:
        with _registry(url, method="GET") as response:
            found += json.load(response).get("tags") or []
            # Link: </v2/<repo>/tags/list?last=...&n=1000>; rel="next"
            link = re.search(r"<([^>]+)>;\s*rel=\"next\"", response.headers.get("Link", ""))
        url = urllib.parse.urljoin(f"https://{host}", link.group(1)) if link else None
    return found


def pins(root=ROOT):
    """[(image:tag, digest, file:line)] for every pin in the roles' defaults, vars and
    Dockerfiles (a build stage's base image), and the molecule scenarios' platform."""
    found = []
    for path in tracked(
        "roles/*/defaults/*",
        "roles/*/vars/*",
        "roles/**/Dockerfile",
        ".config/molecule/config.yml",
        root=root,
    ):
        rel = path.relative_to(root).as_posix()
        for number, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for ref, sha in PINNED.findall(line):
                found.append((ref, sha, f"{rel}:{number}"))
    return found


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("command", choices=["list", "check", "pin"])
    parser.add_argument("refs", nargs="*", metavar="IMAGE:TAG", help="pin: the images to resolve")
    args = parser.parse_args(argv)
    if args.refs and args.command != "pin":
        parser.error(f"{args.command} takes no IMAGE:TAG")
    if args.command == "pin":
        for ref in args.refs:
            print(f"{ref}@{digest(ref)}")
        return 0
    failed = 0
    for ref, sha, where in pins():
        if args.command == "list":
            print(f"{ref}@{sha}  {where}")
            continue
        now = digest(ref)
        if now != sha:
            failed += 1
            print(f"{where}: {ref} now points at {now}, pinned {sha}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
