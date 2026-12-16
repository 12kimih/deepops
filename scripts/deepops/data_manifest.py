#!/usr/bin/env python3
"""The manifest of published data: the files of one release with the strongest proof
their publisher gives of each, which `cluster-shared-data CONFIG adopt` compares a copy
with (cluster_tools.shared_data_adopt, PROOFS).

  uv run scripts/deepops/data_manifest.py hub datasets/OWNER/NAME [--revision REV] > manifest.json
  uv run scripts/deepops/data_manifest.py url URL [--as PATH] > manifest.json
  uv run scripts/deepops/data_manifest.py files URL PATH... > manifest.json

hub: a dataset or model on the Hugging Face Hub, by its public API without a token (a
gated repository lists its files too: its sha256 sums are masked, the names git gives
them are not). The revision is pinned: a branch or tag (main by default) is written down
as the commit it is now. Its pages are read a second apart, and a 429 waits as long as
the Hub asks, RETRIES times at most.

url: one file served over https (an S3 object), by a HEAD request: its size, its ETag
where it is S3's (the MD5 of the content, or of its parts', and their count) and its
Last-Modified as the revision. PATH is the file's name in the entry (the URL's last part
by default).

files: files from a source that publishes no proof (one behind a sign-in or a request
form): URL is where it is published, PATH each file's path in the entry; the copy is
taken as it is found, and verify records its sha256 and checks a zip archive's CRC-32s.
"""

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import cli

HUB = "https://huggingface.co"
TIMEOUT = 60
AGENT = {"User-Agent": "deepops-data-manifest"}
# Between two pages of a listing, and the most a 429 is waited for, as often.
PAGE_PAUSE = 1.0
RETRY_AFTER_MAX = 300
RETRIES = 3
# S3's ETag: the content's MD5, or its parts' and their count (shared_data_adopt.ETAG).
ETAG = re.compile(r'"?([0-9a-f]{32}(?:-[1-9][0-9]{0,4})?)"?')


def _open(request, sleep=time.sleep):
    """The answer to REQUEST; a 429 waited out as the server asks (RETRIES times)."""
    for attempt in range(RETRIES + 1):
        try:
            return urllib.request.urlopen(request, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            wait = e.headers.get("Retry-After", "") if e.code == 429 else ""
            if not wait.isdigit() or int(wait) > RETRY_AFTER_MAX or attempt == RETRIES:
                raise
            e.close()  # its connection, before the wait
            sleep(int(wait))
    raise AssertionError("unreachable")


def read(url):
    """(the JSON at URL, the address of the next page or None)."""
    with _open(urllib.request.Request(url, headers=AGENT)) as answer:
        more = re.search(r'<([^>]+)>; *rel="next"', answer.headers.get("Link") or "")
        return json.load(answer), more and more[1]


def head(url):
    """The headers of URL's HEAD answer, after any redirect."""
    with _open(urllib.request.Request(url, headers=AGENT, method="HEAD")) as answer:
        return answer.headers


def hub(repo, revision="main", read=read, sleep=time.sleep):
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
        if url:
            sleep(PAGE_PAUSE)
    return {
        "url": f"{HUB}/{'datasets/' if kind == 'datasets' else ''}{name}",
        "revision": commit,
        "files": files,
    }


def served(url, path=None, head=head):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError(f"an https URL, not {url!r}")
    headers = head(url)
    size = headers.get("Content-Length", "")
    if not size.isdigit():
        raise ValueError(f"{url}: the server gives no size")
    etag = ETAG.fullmatch((headers.get("ETag") or "").strip().lower())
    path = path or urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    if not path:
        raise ValueError(f"{url}: no file name; give one with --as")
    return {
        "url": url,
        "revision": headers.get("Last-Modified") or (etag and etag[1]) or "-",
        "files": {path: {"size": int(size), **({"etag": etag[1]} if etag else {})}},
    }


def unproved(url, paths):
    if urllib.parse.urlsplit(url).scheme not in ("https", "http") or not paths:
        raise ValueError("the URL the files are published at, and their paths")
    return {"url": url, "revision": "-", "files": {p: {} for p in paths}}


def main(argv=None):
    parser = cli.parser(__doc__)
    sub = parser.add_subparsers(dest="how", required=True)
    on_hub = sub.add_parser("hub")
    on_hub.add_argument("repo")
    on_hub.add_argument("--revision", default="main")
    by_url = sub.add_parser("url")
    by_url.add_argument("url")
    by_url.add_argument("--as", dest="path")
    listed = sub.add_parser("files")
    listed.add_argument("url")
    listed.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.how == "hub":
            doc = hub(args.repo, args.revision)
        elif args.how == "url":
            doc = served(args.url, args.path)
        else:
            doc = unproved(args.url, args.paths)
        json.dump(doc, sys.stdout, indent=1, sort_keys=True)
    except (OSError, ValueError, KeyError) as e:
        print(f"data_manifest: {e}", file=sys.stderr)
        return 1
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
