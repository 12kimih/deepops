"""shared_data_adopt: a published dataset or model someone already has in their home, made
shared data without a second download (cluster_tools.shared_data adopt and verify).

MANIFEST (scripts/deepops/hub_manifest.py writes it) is the publisher's own list of one
revision: {"url", "revision", "files": {path: {"size", "oid", "lfs"}}}, oid being git's
name for the file: the SHA-1 of its content, or of its LFS pointer, which holds the
content's sha256. So a file proves itself against the publisher, whoever carried it here.

adopt, as root: every file of the manifest is looked up below SOURCE by its published
path: a plain file of the requester's own, of the published size, with no second name
(hard link). One that is not stops the run before anything moves. Then each is renamed
into a hidden directory beside the entry's place (one filesystem: at once, whatever the
size), becomes the writer's, read-only to everyone, and a link to its new place stays
where it was, so what its owner runs goes on. The hidden directory gets the entry's name
last. Whatever else lies in SOURCE (a download's cache, unpacked files) is never touched.
A run cut short is finished by the same command.

The source is a person's: every directory is opened as itself, never through a link, and
a file is judged by the descriptor it was opened with and found again under the same
number after the rename, so nothing they do meanwhile moves anything else.

verify, as the writer: every file read whole and compared with its oid, at VERIFY_RATE at
most, kept per file so a run cut short goes on where it was; the ledger says what it found.
Python 3.9 or newer, standard library only.
"""

import hashlib
import json
import os
import pwd
import re
import stat
import time

from .exits import CannotRun
from .files import write_atomic

CHUNK = 4 << 20
# Bytes a second verify reads: a fraction of what the shared disks give, as people work on them.
VERIFY_RATE = 200 * 1000**2
OID = re.compile(r"[0-9a-f]{40}")
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
# Rights an ACL gives beside the mode: its owner's own could keep writing.
_ACL = "system.posix_acl_access"


class Error(CannotRun):
    """A manifest or a source that is refused, said plainly."""


def load_manifest(path):
    """PATH's manifest, its paths plain and below the entry, or Error."""
    try:
        with open(path) as f:
            doc = json.load(f)
        files = doc["files"]
        ok = isinstance(doc["url"], str) and isinstance(doc["revision"], str) and bool(files)
        for name, f in files.items():
            parts = name.split("/")
            ok = ok and all(p not in ("", ".", "..") for p in parts) and "\0" not in name
            ok = (
                ok
                and isinstance(f["size"], int)
                and bool(OID.fullmatch(f["oid"]))
                and isinstance(f["lfs"], bool)
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Error(f"{path}: not a manifest: {e!r}") from None
    if not ok:
        raise Error(f"{path}: not a manifest: url, revision and files {{path: size, oid, lfs}}")
    return doc


def open_dir(path):
    """The directory PATH (absolute), each step opened as itself."""
    if not path.startswith("/"):
        raise Error(f"{path} is not an absolute path")
    fd = os.open("/", _DIR)
    for part in [p for p in path.split("/") if p]:
        try:
            below = os.open(part, _DIR, dir_fd=fd)
        except OSError as e:
            raise Error(f"{path}: {part}: {e.strerror}") from None
        finally:
            os.close(fd)
        fd = below
    return fd


class Tree:
    """The directories below an open one, each opened once and as itself; MAKE: made,
    UID's and GID's, when missing."""

    def __init__(self, fd, make=None):
        self.fds, self.make = {"": fd}, make

    def dir(self, rel):
        if rel not in self.fds:
            up, _, name = rel.rpartition("/")
            above = self.dir(up)
            if self.make:
                try:
                    os.mkdir(name, 0o755, dir_fd=above)
                    made = os.open(name, _DIR, dir_fd=above)
                    os.fchown(made, *self.make)
                    os.fchmod(made, 0o2755)  # mkdir's mode passes the umask
                    os.close(made)
                except FileExistsError:
                    pass
            self.fds[rel] = os.open(name, _DIR, dir_fd=above)
        return self.fds[rel]

    def at(self, path):
        """(the open directory of PATH, its last name)."""
        up, _, name = path.rpartition("/")
        return self.dir(up), name

    def close(self):
        for fd in self.fds.values():
            os.close(fd)


def look(tree, path, want, uid, dev):
    """Why the file PATH below TREE is not the published one of UID's, or ""."""
    try:
        up, name = tree.at(path)
        st = os.stat(name, dir_fd=up, follow_symlinks=False)
    except OSError as e:
        return e.strerror
    return judge(st, want, uid, dev)


def judge(st, want, uid, dev):
    if not stat.S_ISREG(st.st_mode):
        return "not a plain file"
    if st.st_size != want["size"]:
        return f"{st.st_size} bytes, published with {want['size']}"
    if st.st_uid != uid:
        return f"belongs to UID {st.st_uid}"
    if st.st_nlink != 1:
        return f"has {st.st_nlink} names (hard links)"
    return "" if st.st_dev == dev else "on another filesystem"


def take(source, staged, path, want, uid, dev, writer, link):
    """Rename PATH from the tree SOURCE into the tree STAGED, the writer's from then on, and
    leave LINK (its place in the end) where it was."""
    up, name = source.at(path)
    to, _ = staged.at(path)
    fd = os.open(name, _FILE, dir_fd=up)
    try:
        st = os.fstat(fd)
        why = judge(st, want, uid, dev)
        if why:
            raise Error(f"{path}: {why}")
        os.rename(name, name, src_dir_fd=up, dst_dir_fd=to)
        if os.stat(name, dir_fd=to, follow_symlinks=False).st_ino != st.st_ino:
            os.rename(name, name, src_dir_fd=to, dst_dir_fd=up)
            raise Error(f"{path}: changed while it was moved")
        os.fchown(fd, *writer)
        os.fchmod(fd, 0o644)
        try:
            os.removexattr(fd, _ACL)
        except OSError:  # none
            pass
    finally:
        os.close(fd)
    os.symlink(link, name, dir_fd=up)
    os.chown(name, uid, st.st_gid, dir_fd=up, follow_symlinks=False)


def adopt(where, partial, source, manifest, requester, writer):
    """MANIFEST's files from SOURCE (REQUESTER's) to WHERE by way of PARTIAL, WRITER's
    (uid, gid); {"files", "bytes"}."""
    uid, files = pwd.getpwnam(requester).pw_uid, manifest["files"]
    above = open_dir(os.path.dirname(where))
    src = out = None
    try:
        dev = os.fstat(above).st_dev
        src = Tree(open_dir(source))
        hidden = os.path.basename(partial)
        out = Tree(above, writer)
        at = Staged(out, hidden)
        todo = [p for p in sorted(files) if not at.has(p, files[p], writer[0])]
        wrong = [f"{p}: {why}" for p in todo if (why := look(src, p, files[p], uid, dev))]
        if wrong:
            raise Error(f"{len(wrong)} of {len(files)} files are not as published, nothing more was moved: "
                        + "; ".join(wrong[:5]))  # fmt: skip
        for path in todo:
            take(src, at, path, files[path], uid, dev, writer, os.path.join(where, path))
        os.rename(hidden, os.path.basename(where), src_dir_fd=above, dst_dir_fd=above)
    finally:
        for tree in (src, out):
            if tree:
                tree.close()
        if out is None:
            os.close(above)
    return {"files": len(files), "bytes": sum(f["size"] for f in files.values())}


class Staged:
    """The hidden directory NAME of TREE, by the published paths."""

    def __init__(self, tree, name):
        self.tree, self.name = tree, name

    def at(self, path):
        return self.tree.at(f"{self.name}/{path}")

    def has(self, path, want, writer):
        """Whether an earlier run brought PATH."""
        up, name = self.at(path)
        try:
            st = os.stat(name, dir_fd=up, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return stat.S_ISREG(st.st_mode) and st.st_size == want["size"] and st.st_uid == writer


def oid_of(path, want, pace):
    """Git's name for the file PATH as it is now: its content's, or its LFS pointer's. PACE
    is told each chunk's size."""
    size = os.path.getsize(path)
    content = hashlib.sha256() if want["lfs"] else hashlib.sha1(b"blob %d\0" % size, usedforsecurity=False)
    with open(path, "rb", buffering=0) as f:
        while chunk := f.read(CHUNK):
            content.update(chunk)
            pace(len(chunk))
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)  # nobody else asked for these pages
    if not want["lfs"]:
        return content.hexdigest()
    pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{content.hexdigest()}\nsize {size}\n".encode()
    return hashlib.sha1(b"blob %d\0" % len(pointer) + pointer, usedforsecurity=False).hexdigest()


def pacer(rate, clock=time.monotonic, sleep=time.sleep):
    """A function told the bytes just read, which waits so that they come at RATE a second."""
    due = [clock()]

    def pace(size):
        due[0] = max(due[0], clock() - 1) + size / rate
        if (ahead := due[0] - clock()) > 0:
            sleep(ahead)

    return pace


def verify(where, manifest, progress, pace):
    """{"files", "bad": [path: why]} of MANIFEST's files below WHERE. PROGRESS keeps
    {path: oid found}: what an earlier run read is not read again."""
    try:
        with open(progress) as f:
            found = json.load(f)
    except (OSError, ValueError):
        found = {}
    for path, want in sorted(manifest["files"].items()):
        if found.get(path) != want["oid"]:
            try:
                found[path] = oid_of(os.path.join(where, path), want, pace)
            except OSError as e:
                found[path] = e.strerror
            write_atomic(progress, json.dumps(found) + "\n")
    files = manifest["files"]
    return {
        "files": len(files),
        "bad": [f"{p}: {found[p]}" for p in sorted(files) if found[p] != files[p]["oid"]],
    }
