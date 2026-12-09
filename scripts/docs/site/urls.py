"""Where a docs site checkout is, where it is published, and how a Markdown link written
in a docs/ page maps to a published URL: shared by every script of the docs site toolkit.

A docs site is a repository of its own (one per cluster) that runs this toolkit through
deepops' pre-commit hooks, so the scripts work on the checkout they are run in: the
working directory, as pre-commit runs a hook, unless a root is given."""

import os
import re
import tomllib
from pathlib import Path

LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
CONFIG = "zensical.toml"
DATA = Path("data") / "site.json"


def site_root(root=None):
    """The docs site checkout: ROOT when given, else the working directory."""
    return Path(root) if root else Path.cwd()


def project(root=None):
    """The [project] table of the site's zensical.toml."""
    return tomllib.loads((site_root(root) / CONFIG).read_text())["project"]


def docs_dir(root=None):
    """The directory of the site's pages (project.docs_dir, docs by default)."""
    return site_root(root) / project(root).get("docs_dir", "docs")


def data_file(root=None):
    """The site's data file, the facts deepops scripts/docs/site_facts.py writes."""
    return site_root(root) / DATA


def site_url(root=None):
    return project(root)["site_url"].rstrip("/") + "/"


def page_url(base, page, target):
    """Absolute URL of `target` as linked from docs page `page` (path under docs/)."""
    if re.match(r"[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
        return target
    path, _, anchor = target.partition("#")
    resolved = os.path.normpath(Path(page).parent / path).replace(os.sep, "/")
    resolved = re.sub(r"(^|/)index\.md$", r"\1", resolved)
    resolved = re.sub(r"\.md$", "/", resolved)
    url = base + ("" if resolved in (".", "") else resolved)
    return url + (f"#{anchor}" if anchor else "")


def absolute_links(markdown, base, page, fmt="[{text}]({url})"):
    """Rewrite every relative Markdown link to an absolute site URL, in `fmt`."""
    return LINK.sub(lambda m: fmt.format(text=m.group(1), url=page_url(base, page, m.group(2))), markdown)
