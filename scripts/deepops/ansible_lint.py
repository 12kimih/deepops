#!/usr/bin/env python3
"""ansible-lint as scripts/check.sh runs it: the same tool and rules, without a
syntax check of the same playbook over and over.

    ansible_lint.py PATH... [--exclude PATH...]    ansible-lint -q of a part (lint_paths.py)

For each playbook a linted one imports, ansible-lint starts an ansible-playbook
--syntax-check of its own (ansible_compat's Runtime.has_playbook) to decide whether to go
on into it; a failure there is no finding, only a line in its log. The whole Slurm deploy
imports 114, and that was 72 s of its 95 (2026-12-26), after a syntax check of the deploy
with all it imports. An imported playbook that is a part of its own (lint_paths.py: a step
that lints it, and checks its syntax as a finding) is taken as there; any other, a
submodule's, is asked about as before.

What it asks of ansible's own commands at every start (the settings, the release, the become
plugins' names) is answered in this process, which has the same ansible loaded: three starts
of Ansible less in each of the 420 parts.

The checkout does not change under a lint: this process and the ansible-playbook it starts
for each syntax check ask the kernel once about each of its paths (settled_tree.py).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import lint_paths  # noqa: E402
import repo_files  # noqa: E402
import settled_tree  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def own_parts(root=ROOT):
    """The playbooks that are parts of their own."""
    tracked = [p.relative_to(root).as_posix() for p in repo_files.tracked("playbooks", root=root)]
    return {
        (root / p).resolve()
        for p in lint_paths.linted(tracked, lint_paths.patterns(root))
        if lint_paths.part(p) == p
    }


def ask_once(runtime, own):
    """RUNTIME (ansible_compat's class) answering for the playbooks OWN without a run."""
    asked = runtime.has_playbook

    def has_playbook(self, playbook, *, basedir=None):
        path = Path(basedir or ".", playbook).resolve()
        return path in own or asked(self, playbook, basedir=basedir)

    runtime.has_playbook = has_playbook


def settings():
    """What `ansible-config dump` prints."""
    from ansible import context
    from ansible.cli.config import ConfigCLI

    said, before = [], context.CLIARGS
    dump = ConfigCLI(["ansible-config", "dump"])
    dump.pager = said.append
    try:
        dump.run()
    finally:
        context.CLIARGS = before
    return "".join(said)


def plugins(kind):
    """The names `ansible-doc --list --type KIND` lists."""
    from ansible.plugins.list import list_plugins

    return [name for name in list_plugins(kind) if not name.startswith("ansible._protomatter.")]


def ask_here(runtime, config):
    """RUNTIME and CONFIG (ansible_compat's classes) answering from this process what they
    start ansible, ansible-config and ansible-doc for; all else as before."""
    started, made = runtime.run, config.__init__

    def run(self, args, *others, **named):
        said = None
        if args == ["ansible", "--version"]:
            from ansible.release import __version__

            said = f"ansible [core {__version__}]"
        elif args[:-1] == ["ansible-doc", "--json", "-l", "-t"]:
            said = json.dumps(dict.fromkeys(plugins(args[-1]), ""))
        if said is None:
            return started(self, args, *others, **named)
        return subprocess.CompletedProcess(args, 0, said, "")

    def __init__(self, config_dump=None, data=None, cache_dir=None):
        made(self, config_dump or (None if data else settings()), data, cache_dir)

    runtime.run, config.__init__ = run, __init__


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("paths", nargs="+", help="what to lint, as lint_paths.py names it")
    parser.add_argument("--exclude", nargs="*", default=[])
    args = parser.parse_args(argv)
    # None of scripts/deepops' modules for its imports.
    sys.path[:] = [p for p in sys.path if Path(p).resolve() != Path(__file__).resolve().parent]
    from ansible_compat.config import AnsibleConfig
    from ansible_compat.runtime import Runtime
    from ansiblelint.__main__ import _run_cli_entrypoint

    ask_once(Runtime, own_parts())
    ask_here(Runtime, AnsibleConfig)
    settled_tree.start()
    os.environ["PATH"] = settled_tree.path(os.environ.get("PATH", os.defpath))
    sys.argv = ["ansible-lint", "-q", *args.paths, *(["--exclude", *args.exclude] if args.exclude else [])]
    return _run_cli_entrypoint()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
