"""pin_watch: whether each download a role pins by its SHA-256 is still the one published.

    pin-watch DECLARED_DIR TEXTFILE [KEPT]

A role that installs a file it downloads by a pinned digest (an admin read that version
and wrote its hash, as roles/ai_agent_rules does with the site's agent rules) declares it
in DECLARED_DIR: <name>.json with {"url": "https://...", "sha256": "<64 hex>"}, written
by roles/pin_watch. Each run fetches every URL and publishes, per name:

    pinned_download_readable{name}                1, or 0 when the URL did not answer
    pinned_download_published_matches{name}       1 when its SHA-256 is the pin's, else 0
    pinned_download_info{name, pinned, published} 1, both digests' first 12 characters

so the alerts (roles/prometheus rules/pin-watch.yml) say when the published file moved
past what the cluster installs: nothing else tells anyone a pin fell behind (2026-12-09:
the installed agent rules still named a command removed days before). An unreadable URL
publishes no match: a made-up one would read as current or as moved.

The whole textfile is written each run (and KEPT, its copy that roles/textfile_keep
restores at boot): a declaration that went takes its series with it. Exit 1 when a
declaration is malformed, so the deploy that wrote it fails; a URL that does not answer
is a metric, not a failure. Python 3.9 or newer, standard library only.
"""

import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

from .files import listed, write_textfile
from .prom import key, render

NAME = re.compile(r"[a-z_][a-z0-9_]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
TIMEOUT = 30
SHORT = 12  # a digest in a label, as git shortens a commit: enough to tell two apart


def declarations(directory):
    """{name: {url, sha256}} from DIRECTORY, and the problems with what is there."""
    out, problems = {}, []
    for path in map(Path, listed(directory, ".json")):
        try:
            entry = json.loads(path.read_text())
            url, sha = entry.get("url"), entry.get("sha256")
        except (OSError, ValueError, AttributeError) as e:
            problems.append(f"{path}: {e}")
            continue
        if not NAME.fullmatch(path.stem):
            problems.append(f"{path}: {path.stem!r} is not a name (lowercase, digits, underscores)")
        elif not isinstance(url, str) or not url.startswith("https://"):
            problems.append(f"{path}: url must be an https URL")
        elif not isinstance(sha, str) or not SHA256.fullmatch(sha):
            problems.append(f"{path}: sha256 must be 64 lowercase hex digits")
        else:
            out[path.stem] = {"url": url, "sha256": sha}
    return out, problems


def fetch(url):
    """The SHA-256 of what URL serves now; OSError when it does not answer."""
    request = urllib.request.Request(url, headers={"User-Agent": "deepops-pin-watch"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return hashlib.sha256(response.read()).hexdigest()
    except urllib.error.HTTPError as e:
        with e:  # an HTTPError holds the response open
            raise OSError(f"HTTP {e.code} {e.reason}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise OSError(str(getattr(e, "reason", e))) from None


def collect(declared, get=None):
    """{prom key: value} for DECLARED (each URL read by GET, fetch by default), and why any
    could not be read."""
    get = get or fetch
    values, unread = {}, []
    for name, entry in sorted(declared.items()):
        try:
            published = get(entry["url"])
        except OSError as e:
            unread.append(f"{name}: {entry['url']}: {e}")
            values[key("pinned_download_readable", name=name)] = 0
            continue
        values[key("pinned_download_readable", name=name)] = 1
        values[key("pinned_download_published_matches", name=name)] = int(published == entry["sha256"])
        values[key("pinned_download_info", name=name, pinned=entry["sha256"][:SHORT],
                   published=published[:SHORT])] = 1  # fmt: skip
    return values, unread


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (2, 3):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    declared, problems = declarations(argv[0])
    values, unread = collect(declared)
    write_textfile(argv[1], render(values), argv[2] if len(argv) == 3 else "")
    for line in problems + unread:
        print(line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
