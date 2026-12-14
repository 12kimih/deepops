"""What the docs site toolkit's tests share: the toolkit on sys.path, the facts of
config.example as a site's data (scripts/docs/site_facts.py, as every site's
data/site.json is written), and the fixture site (site/) filled from them in a
temporary git checkout, as a docs site's own repository holds it."""

import contextlib
import functools
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLKIT = ROOT / "scripts/docs/site"
FIXTURE = Path(__file__).resolve().parent / "site"
sys.path[:0] = [str(TOOLKIT), str(ROOT / "scripts/docs")]


@functools.cache
def _data_text():
    import site_facts

    facts = site_facts.facts(str(ROOT / "config.example"))
    # config.example names no cluster; the fixture site is the Lab cluster's.
    facts["names"] = facts["names"] or site_facts.cluster_site.names("lab-cluster", "Lab cluster")
    return site_facts.render(site_facts.public(facts))


def data():
    """config.example's public facts, a fresh copy each call."""
    return json.loads(_data_text())


@contextlib.contextmanager
def site(fill=True):
    """A copy of the fixture site with its data/site.json, in a git checkout of its own;
    FILL writes its generated blocks and workflow (the docs-site hook's fix)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "site"
        shutil.copytree(FIXTURE, root)
        (root / "data").mkdir()
        (root / "data/site.json").write_text(_data_text())
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        if fill:
            import docs_site

            docs_site.fill(root)
        yield root
