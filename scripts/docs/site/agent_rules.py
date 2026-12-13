"""Export a docs site's agent rules as one self-contained Markdown file for AI agents.

The rules are one text: snippets/agent-prompt.md where the site keeps it (then
policy/ai-agents.md is the people's page, which says why and shows this same text in a
code block, blocks agents:prompt), else the page itself. Agents cannot follow site links
or render snippet includes, so this resolves `--8<--` includes from snippets/, turns
admonitions into plain quotes and makes every link absolute, as written for PAGE. The build (docs_site.py build)
publishes the result on the site (agents/AGENTS.md); the cluster installs it into each
agent's system-wide instruction channel (roles/ai_agent_rules, which pins its hash and
finds MARKER). Standard library only.
"""

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blocks  # noqa: E402
import urls  # noqa: E402

PAGE = "policy/ai-agents.md"  # the base of the rules' links, wherever their text is
PROMPT = "snippets/agent-prompt.md"
SNIPPET = re.compile(r'^--8<-- "([^"]+)"[ \t]*$', re.M)
ADMONITION = re.compile(r'^!!! \w+(?: "([^"]*)")?\n((?:    .*\n|\n(?=    ))+)', re.M)
# The export's first line, which the cluster's role finds: its default, read here so the
# two never differ (roles/ai_agent_rules ai_agent_rules_marker).
ROLE_DEFAULTS = Path(__file__).resolve().parents[3] / "roles/ai_agent_rules/defaults/main.yml"
MARKER = re.search(r'^ai_agent_rules_marker: "(.*)"$', ROLE_DEFAULTS.read_text(), re.M).group(1)


def include(text, root, used=None):
    """TEXT with each `--8<--` include replaced by the snippet it names (snippets/ of the
    site at ROOT), recursively; USED collects the snippet files read."""

    def repl(m):
        path = root / "snippets" / m.group(1)
        if not path.is_file():
            raise FileNotFoundError(f"snippet {m.group(1)} not found")
        if used is not None:
            used.append(path)
        return include(path.read_text().rstrip("\n"), root, used)

    return SNIPPET.sub(repl, text)


def plain_admonitions(text):
    def repl(m):
        body = re.sub(r"^    ", "", m.group(2).rstrip("\n"), flags=re.M)
        title = f"**{m.group(1)}**\n" if m.group(1) else ""
        return "\n".join("> " + line if line else ">" for line in (title + body).split("\n")) + "\n"

    return ADMONITION.sub(repl, text)


def source(root=None):
    """The file that holds the rules' text: the prompt (PROMPT), or the page (PAGE)."""
    root = urls.site_root(root)
    prompt = root / PROMPT
    return prompt if prompt.is_file() else urls.docs_dir(root) / PAGE


def sources(root=None):
    """The files the export is made of: the rules' text and every snippet it includes."""
    root, used, text = urls.site_root(root), [], source(root)
    include(text.read_text(), root, used)
    return [text, *dict.fromkeys(used)]


def revision(root=None):
    """The last commit that changed the export's sources, not HEAD: a commit elsewhere in
    the repository leaves the published bytes, and so the cluster's pinned hash, alone."""
    root = urls.site_root(root)
    paths = [str(p.relative_to(root)) for p in sources(root)]
    return subprocess.run(
        ["git", "log", "-1", "--format=%h", "--", *paths],
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",  # a hash and nothing else
    ).stdout.strip()


def published(text, root, page, absolute=True):
    """A page's text as an export hands it out: snippets included, generated blocks as
    their values (blocks.plain), admonitions as quotes, links absolute. The one
    reading for every export (this file and llms-full.txt). ABSOLUTE false keeps the links
    as written, for a page of the repository: the site's address is not written there."""
    text = plain_admonitions(blocks.plain(include(text, root)))
    return urls.absolute_links(text, urls.site_url(root), page) if absolute else text


def prompt(root=None, absolute=True):
    """The rules as agents get them, linked from PAGE."""
    root = urls.site_root(root)
    return published(source(root).read_text(), root, PAGE, absolute)


def export(root=None, revision=""):
    root = urls.site_root(root)
    base = urls.site_url(root)
    page = base + PAGE.removesuffix(".md") + "/"
    stamp = f" ({revision})" if revision else ""
    edit = PROMPT if source(root) == root / PROMPT else "the page"
    return f"{MARKER}\n<!-- Generated from {page}{stamp}. Edit {edit}, not this file. -->\n\n{prompt(root)}"
