"""The steps of tests/check-cache judged by the inputs the cases control.

A fake step reads the host too: the loader's cache, libraries, locales, /proc and /sys.
A deploy or a package update on the host changes those while a case runs (ldconfig
rewrote /etc/ld.so.cache during a push's check, 2026-12-15), and check_cache rightly
keeps no pass then; but no case is about the host. Here a path outside TOP (the case's
own directory, which holds its tree and its outside files) is no input.

  own_inputs.py TOP CHECK_CACHE ARGS...   check_cache.py's command line so (run_one's)
"""

import os
import sys
import unittest.mock
from pathlib import Path


def only_under(cc, top):
    """A patch of cc.Places.place (start it) that drops the host's paths outside TOP."""
    top = os.path.realpath(top)
    real = cc.Places.place

    def place(places, path):
        found = real(places, path)
        if found and found[0] in ("O", "P") and not cc._under(found[1], top):
            return None
        return found

    return unittest.mock.patch.object(cc.Places, "place", place)


if __name__ == "__main__":
    top, script, *args = sys.argv[1:]
    sys.path.insert(0, str(Path(script).resolve().parent))
    import check_cache

    only_under(check_cache, top).start()
    sys.exit(check_cache.main(args))
