"""How the Pythons of the checks import: the checkout's modules by name, and an archive's code
compiled once.

scripts/check.sh puts this directory in PYTHONPATH, so every Python of a step runs it as it
starts (site, https://docs.python.org/3/library/site.html). Python lists each directory of
its path to look for a module, and a directory listed is an input of the step by all its
names (scripts/deepops/check_cache.py): one more tool in scripts/deepops ran the fifteen
hundred steps that import anything from there again (2026-12-26). What a step hangs on is
the name it asked for. So the finder of a directory of the checkout, which finds what
Python's own does, says each name to the kernel, in the one way the step cache's tracer
sees (a look at DIRECTORY/import:NAME, which is never there), and lists the directory as
DIRECTORY/. , which it knows for this. So does importlib.metadata's search of the same path for
an installed package (DIRECTORY/import:.dist-info), which Ansible starts with. A listing of any other kind counts as before, and so
does that of a Python that reads no PYTHONPATH (-I, -E).

Python keeps no compiled code of what it imports from a zip archive, and Ansible sends each
module as one, with the library all of them share: every task of every playbook a test runs
compiled the same hundred sources again, three fifths of a small module's time. Their code is
kept in the check's cache (XDG_CACHE_HOME, which check.sh puts on the scratch root), by the
source's own digest, so what runs is what the source says.

For every Python a test may start, the hosts' 3.9 too; standard library only.
"""

import os
import sys
import zipimport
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


def of_checkout(path):
    full = os.path.realpath(path or os.getcwd())
    return (full + os.sep).startswith(ROOT + os.sep) and os.path.isdir(full)


def hook(path):
    if not of_checkout(path):
        raise ImportError("not a directory of the checkout", path=path)
    return Finder(path or os.getcwd(), *machinery._get_supported_file_loaders())


sys.path_hooks.insert(0, hook)
sys.path_importer_cache.clear()


class Metadata:
    """Has importlib.metadata, once a program imports it, ask as the finder does."""

    def find_spec(self, name, path=None, target=None):
        if name != "importlib.metadata":
            return None
        sys.meta_path.remove(self)
        spec = machinery.PathFinder.find_spec(name, path)
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            children = module.FastPath.children

            def asked(self):
                if not of_checkout(self.root):
                    return children(self)
                os.path.lexists(os.path.join(self.root, "import:.dist-info"))
                return os.listdir(os.path.join(self.root or ".", "."))

            module.FastPath.children = asked

        spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, Metadata())

CODE = (
    os.path.join(os.environ["XDG_CACHE_HOME"], "deepops-zip-code") if os.environ.get("XDG_CACHE_HOME") else ""
)
compile_source = zipimport._compile_source


def compiled(pathname, source):
    """zipimport's own compiling of SOURCE, read at PATHNAME, done once on a host."""
    # Only where an archive is imported from: every Python starts by reading this file.
    import _blake2
    import _imp
    import marshal

    name = _blake2.blake2b(source, digest_size=20).hexdigest()
    kept = os.path.join(CODE, sys.implementation.cache_tag, name)
    try:
        with open(kept, "rb") as f:
            code = marshal.loads(f.read())
        _imp._fix_co_filename(code, pathname)
        return code
    except (OSError, ValueError, EOFError, TypeError):  # none yet, or cut short
        code = compile_source(pathname, source)
    try:
        os.makedirs(os.path.dirname(kept), mode=0o700, exist_ok=True)
        part = "%s.%d" % (kept, os.getpid())
        with open(part, "wb") as f:
            f.write(marshal.dumps(code))
        os.replace(part, kept)
    except OSError:
        pass  # a full or a closed cache costs the next one its compiling
    return code


if CODE:
    zipimport._compile_source = compiled
