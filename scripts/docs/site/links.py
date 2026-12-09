"""Check every internal link and #anchor in a docs site's built pages (its site_dir, after
`zensical build`). Standard library only.

The generator reports missing pages but not missing anchors; a renamed heading would
silently break links such as policy/#디버깅.
"""

import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import urls  # noqa: E402

BASE = "http://site.invalid/"


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.links = set(), []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])


def built(root=None):
    """The directory the site is built into (project.site_dir, site by default)."""
    return urls.site_root(root) / urls.project(root).get("site_dir", "site")


def broken(root=None):
    """(pages checked, [broken link]) of the built site."""
    site = built(root)
    # Absolute links (e.g. on 404.html) carry the site_url path prefix.
    prefix = urlparse(urls.site_url(root)).path

    def page_file(url_path):
        if url_path.startswith(prefix):
            url_path = "/" + url_path[len(prefix) :]
        path = site / unquote(url_path).lstrip("/")
        return path / "index.html" if url_path.endswith("/") or path.is_dir() else path

    pages = {}
    for html in site.rglob("*.html"):
        parser = Page()
        parser.feed(html.read_text(errors="replace"))
        pages[html] = parser
    errors = []
    for html, parser in pages.items():
        here = BASE + str(html.relative_to(site))
        for href in parser.links:
            url = urlparse(urljoin(here, href))
            if f"{url.scheme}://{url.netloc}/" != BASE:
                continue
            target = page_file(url.path)
            if target not in pages:
                if not target.exists():
                    errors.append(f"{html.relative_to(site)}: missing page {href}")
                continue
            if url.fragment and unquote(url.fragment) not in pages[target].ids:
                errors.append(f"{html.relative_to(site)}: missing anchor {href}")
    return len(pages), sorted(set(errors))
