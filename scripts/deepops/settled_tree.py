"""What the checkout's paths are, asked of the kernel once.

    settled_tree.start()

Ansible asks whether each of a role's files is there, and resolves each part of its path,
every time it loads the role: a test that loads every role as often as it is included asked
two hundred thousand times about eight hundred paths, and under the step cache's tracer
(scripts/deepops/check_cache.py), which stops a process at each question, that was two
thirds of its time (2026-12-26). In a process that changes nothing in the checkout, start()
has os.path answer from what it said before, for a path under the checkout alone.

    path(REST)

is REST, a PATH, with an ansible-playbook first that does so (settled/ansible-playbook): for
a syntax check, which asks three hundred thousand times over the whole Slurm deploy.
"""

import functools
import os
import sys
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[2]) + os.sep
ROOTS = {str: ROOT, bytes: os.fsencode(ROOT)}
ASKED = ("exists", "isdir", "isfile", "realpath")


def _once(function):
    known = {}

    @functools.wraps(function)
    def ask(path, *args, **options):
        root = ROOTS.get(type(path))
        if args or options or root is None or not path.startswith(root):
            return function(path, *args, **options)
        if path not in known:
            known[path] = function(path)
        return known[path]

    return ask


def path(rest):
    here = [str(Path(__file__).resolve().with_name("settled")), str(Path(sys.executable).parent)]
    return os.pathsep.join([*here, rest])


def start():
    for name in ASKED:
        function = getattr(os.path, name)
        if not hasattr(function, "__wrapped__"):
            setattr(os.path, name, _once(function))
