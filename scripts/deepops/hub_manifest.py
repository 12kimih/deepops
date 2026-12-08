#!/usr/bin/env python3
"""The manifest of a dataset or model published on the Hugging Face Hub: one revision's
files with their sizes and git's names for them, which
`cluster-shared-data CONFIG adopt` (cluster_tools.shared_data_adopt) compares a copy with.

  uv run scripts/deepops/hub_manifest.py datasets/OWNER/NAME [--revision REV] > manifest.json

Only the Hub's public API, without a token: a gated repository lists its files too (its
sha256 sums are masked, the names git gives them are not). The revision is pinned: a
branch or tag (main by default) is written down as the commit it is now.
"""

import json
import re
import sys
import urllib.parse
import urllib.request

import cli

HUB = "https://huggingface.co"
TIMEOUT = 60


def read(url):
    """(the JSON at URL, the address of the next page or None)."""
    request = urllib.request.Request(url, headers={"User-Agent": "hub-manifest"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        more = re.search(r'<([^>]+)>; *rel="next"', answer.headers.get("Link") or "")
        return json.load(answer), more and more[1]


def manifest(repo, revision="main", read=read):
    kind, _, name = repo.partition("/")
    if kind not in ("datasets", "models") or not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
        raise ValueError(f"datasets/OWNER/NAME or models/OWNER/NAME, not {repo!r}")
    about, _ = read(f"{HUB}/api/{kind}/{name}/revision/{urllib.parse.quote(revision, safe='')}")
    name, commit = about["id"], about["sha"]
    files, url = {}, f"{HUB}/api/{kind}/{name}/tree/{commit}?recursive=true&limit=1000"
    while url:
        page, url = read(url)
        for f in page:
            if f["type"] == "file":
                files[f["path"]] = {"size": f["size"], "oid": f["oid"], "lfs": "lfs" in f}
    return {
        "url": f"{HUB}/{'datasets/' if kind == 'datasets' else ''}{name}",
        "revision": commit,
        "files": files,
    }


def main(argv=None):
    parser = cli.parser(__doc__)
    parser.add_argument("repo")
    parser.add_argument("--revision", default="main")
    args = parser.parse_args(argv)
    try:
        json.dump(manifest(args.repo, args.revision), sys.stdout, indent=1, sort_keys=True)
    except (OSError, ValueError, KeyError) as e:
        print(f"hub_manifest: {args.repo}: {e}", file=sys.stderr)
        return 1
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
