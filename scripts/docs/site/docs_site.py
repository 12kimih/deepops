#!/usr/bin/env -S uv run --no-config --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6"]
# ///
"""The docs site toolkit: what every cluster's user docs site runs, through deepops'
pre-commit hooks, on its own checkout (the working directory, or --root).

    docs_site.py check [--fix]
                    every check of checks.py, and the files the toolkit keeps (kept():
                    the site's CI workflow, its README pair) are its own; exit 1 with
                    each problem on a line. --fix first writes every generated block
                    from data/site.json and every kept file, and a file it changed fails
                    the run, as a formatter's (the docs-site hook)
    docs_site.py build    after `zensical build`: check every link and anchor of the built
                    site, then write its exports into it: agents/AGENTS.md, llms.txt,
                    llms-full.txt, notices.json where the chat has an announce channel, and
                    channels.json where the site has slack/
                    (the docs-site-build hook, manual; CI runs it)

A site is a repository of its own holding its pages (docs/, snippets/, slack/), its
zensical.toml and its data/site.json (scripts/docs/site_facts.py, from the cluster's
config). Everything else, the scripts, their checks and its CI, is here, once for every
site (docs/deepops/docs-site.md).

It needs Python 3.11 (tomllib) and PyYAML, which the script declares (PEP 723) and uv
provides: a hook runs it as git starts it, with whatever python3 comes first on PATH, and
a host's own (Rocky 9's is 3.9) has neither. --no-config: the script sits in pre-commit's
copy of deepops, whose uv settings (its required-version) are not the site's.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agent_rules  # noqa: E402
import blocks  # noqa: E402
import channels  # noqa: E402
import checks  # noqa: E402
import links  # noqa: E402
import llms  # noqa: E402
import notices  # noqa: E402
import readme  # noqa: E402
import urls  # noqa: E402

sys.path.insert(0, str(HERE.parents[1] / "deepops"))
import cli  # noqa: E402  (scripts/deepops: every tool's parser)

# The site's CI, one file for every site: checks, build, exports, publish.
WORKFLOW = HERE / "workflow.yml"
WORKFLOW_AT = Path(".github") / "workflows" / "docs.yml"


def kept(root):
    """{path: text} of the files the toolkit keeps in every site, the same layout in
    each: the CI workflow (a copy of WORKFLOW) and the README pair (readme.py, written
    from the site's own data and settings)."""
    root = urls.site_root(root)
    data = json.loads(urls.data_file(root).read_text())
    return {WORKFLOW_AT: WORKFLOW.read_text(), **{Path(f): t for f, t in readme.texts(root, data).items()}}


def stale(root):
    """The kept files that differ from the toolkit's, as problems."""
    root = urls.site_root(root)
    try:
        files = kept(root)
    except ValueError as err:
        return [f"README.md: {err}"]
    return [
        f"{path}: not what deepops' toolkit keeps (scripts/docs/site/docs_site.py kept()); "
        "the docs-site hook writes it"
        for path, text in files.items()
        if not (root / path).is_file() or (root / path).read_text() != text
    ]


def fill(root):
    """Write every stale generated block and kept file; the files written."""
    root = urls.site_root(root)
    data = json.loads(urls.data_file(root).read_text())
    written = blocks.stale_pages(data, root, write=True)
    try:
        files = kept(root)
    except ValueError:
        files = {WORKFLOW_AT: WORKFLOW.read_text()}  # stale() says why the READMEs are not
    for path, text in files.items():
        if not (root / path).is_file() or (root / path).read_text() != text:
            write(root / path, text)
            written.append(path)
    return written


def check(root, fix=False):
    written = fill(root) if fix else []
    for path in written:
        print(f"{path}: written from data/site.json and deepops' toolkit")
    problems = checks.run(root) + stale(root)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems or written else 0


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def build(root):
    root = urls.site_root(root)
    site = links.built(root)
    if not site.is_dir():
        print(f"{site}: not built; run `uv run zensical build --strict` first", file=sys.stderr)
        return 1
    count, broken = links.broken(root)
    for err in broken:
        print(err, file=sys.stderr)
    print(f"{count} pages checked, {len(broken)} broken links")
    if not count:  # no page, no broken link: an empty build must not be published
        print(f"{site}: holds no page: the build made none", file=sys.stderr)
    if broken or not count:
        return 1
    data = json.loads(urls.data_file(root).read_text())
    write(site / "agents" / "AGENTS.md", agent_rules.export(root, agent_rules.revision(root)))
    write(site / "llms.txt", llms.llms(root))
    write(site / "llms-full.txt", llms.llms_full(root))
    if notices.export(site / "notices.json", root):
        return 1
    if (root / channels.SOURCES).is_dir():
        write(
            site / "channels.json",
            json.dumps(channels.document(data, root), ensure_ascii=False, indent=1) + "\n",
        )
    return 0


def main(argv=None):
    ap = cli.parser(__doc__)
    ap.add_argument("command", choices=("check", "build"))
    ap.add_argument("--root", help="the docs site checkout (default: the working directory)")
    ap.add_argument("--fix", action="store_true", help="check: write the generated files first")
    args = ap.parse_args(argv)
    return check(args.root, args.fix) if args.command == "check" else build(args.root)


if __name__ == "__main__":
    sys.exit(main())
