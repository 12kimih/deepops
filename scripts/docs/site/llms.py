"""Write llms.txt and llms-full.txt (https://llmstxt.org/) for the site, for AI agents.

llms.txt is the site's map: every page of the navigation, in its order and sections,
with its absolute URL and its first sentence. llms-full.txt is every page in full, in
the same order, self-contained as the agent rules export makes them (snippets
included, admonitions as quotes, links absolute). The build (docs_site.py build) writes both
into the built site's root. Standard library only.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blocks  # noqa: E402
import urls  # noqa: E402
from agent_rules import published  # noqa: E402


def nav(root=None):
    """([(section, page)] in the navigation's order, the project table); top-level pages
    have section ""."""
    project = urls.project(root)
    out = []
    for entry in project["nav"]:
        for title, target in entry.items():
            if isinstance(target, str):
                out.append(("", target))
            else:
                out.extend((title, page) for page in target)
    return out, project


def page_text(root, page):
    return published((urls.docs_dir(root) / page).read_text(), urls.site_root(root), page)


def summary(text):
    """The page's title (its first heading) and its first plain sentence."""
    text = blocks.plain(text)
    title = next((m.group(1) for m in re.finditer(r"^# (.+)$", text, re.M)), "")
    for block in re.split(r"\n\s*\n", text):
        line = " ".join(block.split())
        if line and not re.match(r"^(#|>|!!!|\||```|-|\d+\.|<|--8<--)", line):
            sentence = re.split(r"(?<=[.!?다요])\s", line, maxsplit=1)[0]
            return title, re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", sentence).replace("**", "")
    return title, ""


def llms(root=None):
    pages, project = nav(root)
    base = urls.site_url(root)
    lines = [f"# {project['site_name']}", "", f"> {project.get('site_description', '')}", ""]
    section = None
    for sec, page in pages:
        if sec != section:
            lines += ["", f"## {sec or project['site_name']}", ""]
            section = sec
        title, first = summary((urls.docs_dir(root) / page).read_text())
        lines.append(f"- [{title}]({urls.page_url(base, 'index.md', page)}): {first}".rstrip(": "))
    return "\n".join(lines).replace("\n\n\n", "\n\n") + "\n"


def llms_full(root=None):
    pages, project = nav(root)
    base = urls.site_url(root)
    parts = [f"# {project['site_name']}\n\n> {project.get('site_description', '')}\n"]
    for _, page in pages:
        parts.append(
            f"<!-- {urls.page_url(base, 'index.md', page)} -->\n\n{page_text(root, page).rstrip()}\n"
        )
    return "\n\n".join(parts)
