"""Python's import of the checkout's modules, asked for by name.

scripts/check.sh puts this directory in PYTHONPATH, so every Python of a step runs it as it
starts (site, https://docs.python.org/3/library/site.html). Python lists each directory of
its path to look for a module, and a directory listed is an input of the step by all its
names (scripts/deepops/check_cache.py): one more tool in scripts/deepops ran the fifteen
hundred steps that import anything from there again (2026-12-26). What a step hangs on is
the name it asked for. So the finder of a directory of the checkout, which finds what
Python's own does, says each name to the kernel, in the one way the step cache's tracer
sees (a look at DIRECTORY/import:NAME, which is never there), and lists the directory as
DIRECTORY/. , which it knows for this. A listing of any other kind counts as before, and so
does that of a Python that reads no PYTHONPATH (-I, -E).

For every Python a test may start, the hosts' 3.9 too; standard library only.
"""

import os
import sys
from importlib import _bootstrap_external as machinery

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))


class Finder(machinery.FileFinder):
    def _fill_cache(self):
        try:
            self._path_cache = set(os.listdir(os.path.join(self.path, ".")))
        except OSError:  # gone, or not this account's: as FileFinder's own
            self._path_cache = set()

    def find_spec(self, fullname, target=None):
        os.path.lexists(os.path.join(self.path, "import:" + fullname.rpartition(".")[2]))
        return super().find_spec(fullname, target)


def hook(path):
    full = os.path.realpath(path or os.getcwd())
    if not (full + os.sep).startswith(ROOT + os.sep) or not os.path.isdir(full):
        raise ImportError("not a directory of the checkout", path=path)
    return Finder(path or os.getcwd(), *machinery._get_supported_file_loaders())


sys.path_hooks.insert(0, hook)
sys.path_importer_cache.clear()
