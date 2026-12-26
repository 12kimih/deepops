"""What a person can do in a directory of their own while root works in it, at the worst
moment: right after a call of root's, before its next one. And what root then gives away."""

import os
import stat
from contextlib import contextmanager
from unittest import mock

from cluster_tools import files


@contextmanager
def after(call, act, when=lambda *args: True):
    """ACT(the call's arguments) once, right after the first os.CALL for which WHEN holds,
    however it ends."""
    real, done = getattr(os, call), []

    def swapped(*args, **kwargs):
        try:
            return real(*args, **kwargs)
        finally:
            if not done and when(*args):
                done.append(True)
                act(*args)

    with mock.patch.object(os, call, swapped):
        yield done


@contextmanager
def given():
    """The inodes given to an account meanwhile, by whatever call; none is really given."""
    found = []

    def by_fd(fd, *_):
        found.append(os.fstat(fd).st_ino)

    def by_name(name, *_, dir_fd=None, follow_symlinks=True):
        found.append(os.stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks).st_ino)

    def link(name, *_):
        found.append(os.lstat(name).st_ino)

    with (
        mock.patch.object(os, "fchown", by_fd),
        mock.patch.object(os, "chown", by_name),
        mock.patch.object(os, "lchown", link),
        mock.patch.object(files, "give", by_fd, create=True),
    ):
        yield found


@contextmanager
def anothers(path):
    """PATH as every look at it by descriptor sees it: another account's."""
    ino, real = os.lstat(path).st_ino, os.fstat

    def fstat(fd):
        st = real(fd)
        if st.st_ino != ino:
            return st
        fields = list(st)
        fields[stat.ST_UID] += 1
        return os.stat_result(fields, {"st_mtime": st.st_mtime})

    with mock.patch.object(os, "fstat", fstat):
        yield ino
