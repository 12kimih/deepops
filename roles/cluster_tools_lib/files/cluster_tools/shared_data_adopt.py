"""shared_data_adopt: data someone already has in their home, as it was published, made
shared data without a second download (cluster_tools.shared_data adopt and verify).

MANIFEST (scripts/deepops/data_manifest.py writes it) lists what was published:
{"url", "revision", "files": {path: proof}}, each file with the strongest proof its
publisher gives (PROOFS):

  git   {"size", "oid", "lfs"}  the Hugging Face Hub: git's name for the file, the SHA-1
                                of its content or of its LFS pointer, which holds the
                                content's sha256
  s3    {"size", "etag"}        an S3 object: the MD5 of its content, or for a multipart
                                upload the MD5 of its parts' MD5s and their count
  none  {} or {"size"}          a source that publishes neither (one behind a sign-in or
                                a request form): the file is taken as it is found

so a file proves itself against the publisher, whoever carried it here, where the
publisher gives a way to.

adopt, as root: every file of the manifest is looked up below SOURCE by its published
path: a plain file of the requester's own, of the published size, with no second name
(hard link). One that is not stops the run before anything moves; with PART, a file
SOURCE lacks is left out (a selection of a larger publication) and the entry records how
many the publication has. Then each is renamed into a hidden directory beside the entry's
place (one filesystem: at once, whatever the size), becomes the writer's, read-only to
everyone, and a link to its new place stays where it was, so what its owner runs goes on.
The hidden directory gets the entry's name last. Whatever else lies in SOURCE (a
download's cache, unpacked files, what its owner made from the data) is never touched.
A run cut short is finished by the same command.

The source is a person's: every directory is opened as itself, never through a link, and
a file is judged by the descriptor it was opened with and found again under the same
number after the rename, so nothing they do meanwhile moves anything else.

verify, as the writer: every file read whole, at VERIFY_RATE at most, and compared with
its proof; a file without one has its sha256 recorded, and a zip archive's members their
own CRC-32s checked (a copy cut short or changed since its download fails them). What was
found is kept per file, so a run cut short goes on where it was; the ledger says what it
found and how many files had no proof but their own.
Python 3.9 or newer, standard library only.
"""

import errno
import hashlib
import json
import os
import pwd
import re
import stat
import time
import zipfile
import zlib

from .exits import CannotRun
from .files import made_directory, made_link, rename_seen, write_atomic

CHUNK = 4 << 20
# Bytes a second verify reads: a fraction of what the shared disks give, as people work on them.
VERIFY_RATE = 192 << 20
OID = re.compile(r"[0-9a-f]{40}")
ETAG = re.compile(r"[0-9a-f]{32}(?:-[1-9][0-9]{0,4})?")
# What each proof's file holds besides its size (PROOFS[None]: none).
PROOFS = {"git": {"oid", "lfs"}, "s3": {"etag"}, None: set()}
# A multipart ETag names its parts' count, not their size: the sizes tried are the whole
# MiBs that give that count, as many at most (S3 takes parts of 5 MiB to 5 GiB, and the
# tools that upload them a whole number of MiB).
MIB = 1 << 20
PART_SIZES_TRIED = 64
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
# Rights an ACL gives beside the mode: its owner's own could keep writing.
_ACL = "system.posix_acl_access"


class Error(CannotRun):
    """A manifest or a source that is refused, said plainly."""


def account_of(login):
    """LOGIN's passwd entry, or Error: nothing is anybody's where the account is missing."""
    try:
        return pwd.getpwnam(login)
    except KeyError:
        raise Error(f"no account {login!r} on this host") from None


def proof(want):
    """The proof a manifest's file carries: "git", "s3" or None (PROOFS)."""
    return "git" if "oid" in want else "s3" if "etag" in want else None


def _well_formed(want):
    if not isinstance(want, dict):
        return False
    kind, size = proof(want), want.get("size")
    if set(want) - {"size"} != PROOFS[kind] or not (size is None and kind is None or _count(size)):
        return False
    if kind == "git":
        return bool(isinstance(want["oid"], str) and OID.fullmatch(want["oid"])) and isinstance(
            want["lfs"], bool
        )
    return kind is None or bool(isinstance(want["etag"], str) and ETAG.fullmatch(want["etag"]))


def _count(n):
    return isinstance(n, int) and not isinstance(n, bool) and n >= 0


def load_manifest(path):
    """PATH's manifest, its paths plain and below the entry and each file's proof well
    formed (PROOFS), or Error."""
    try:
        with open(path) as f:
            doc = json.load(f)
        files = doc["files"]
        ok = isinstance(doc["url"], str) and isinstance(doc["revision"], str) and bool(files)
        ok = ok and ("of" not in doc or _count(doc["of"]) and doc["of"] >= len(files))
        for name, want in files.items():
            parts = name.split("/")
            ok = (
                ok
                and all(p not in ("", ".", "..") for p in parts)
                and "\0" not in name
                and _well_formed(want)
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Error(f"{path}: not a manifest: {e!r}") from None
    if not ok:
        raise Error(
            f"{path}: not a manifest: url, revision and files {{path: {{size, oid, lfs}}, {{size, etag}} or {{}}}}"
        )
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
    """The directories below an open one, each opened as itself; MAKE: made, UID's and
    GID's, when missing. Open are the one asked for last and those above it, however many
    there are: the paths come sorted, so few are opened twice."""

    def __init__(self, fd, make=None):
        self.open, self.make = [("", fd)], make

    def dir(self, rel):
        """REL's descriptor, open until another directory is asked for."""
        while not (rel + "/").startswith(self.open[-1][0] + "/") and self.open[-1][0]:
            os.close(self.open.pop()[1])
        at, fd = self.open[-1]
        for name in rel[len(at) :].split("/"):
            if name:
                at = f"{at}/{name}" if at else name
                fd = self.below(fd, name)
                self.open.append((at, fd))
        return fd

    def below(self, above, name):
        """The directory NAME of the open one ABOVE, open."""
        if self.make:
            try:
                return made_directory(name, *self.make, 0o2755, dir_fd=above)
            except FileExistsError:
                pass
        fd = os.open(name, _DIR, dir_fd=above)
        if self.make and os.fstat(fd).st_uid != self.make[0]:  # made by a run cut short right there
            os.fchown(fd, *self.make)
            os.fchmod(fd, 0o2755)
        return fd

    def at(self, path):
        """(the open directory of PATH, its last name)."""
        up, _, name = path.rpartition("/")
        return self.dir(up), name

    def close(self):
        for _, fd in self.open:
            os.close(fd)


def stat_at(tree, path):
    """(PATH's stat below TREE, never through a link, or None; the errno it was not found
    with, or 0)."""
    try:
        up, name = tree.at(path)
        return os.stat(name, dir_fd=up, follow_symlinks=False), 0
    except OSError as e:
        return None, e.errno


def judge(st, want, uid, dev):
    """Why the file ST is not the published WANT of UID's, or ""."""
    if not stat.S_ISREG(st.st_mode):
        return "not a plain file"
    if "size" in want and st.st_size != want["size"]:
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
        if not rename_seen(name, name, st, src_dir_fd=up, dst_dir_fd=to):
            raise Error(f"{path}: changed while it was moved")
        _hand_over(fd, writer)
    finally:
        os.close(fd)
    made_link(link, name, uid, st.st_gid, dir_fd=up)


def _hand_over(fd, writer):
    """The open file FD the WRITER's (uid, gid), read-only to everyone else."""
    os.fchown(fd, *writer)
    os.fchmod(fd, 0o644)
    try:
        os.removexattr(fd, _ACL)
    except OSError:  # none
        pass


def finish(source, staged, path, owner, writer, link):
    """What take() does after its rename, for a file that a run cut short brought: made the
    writer's, and LINK left where it was when nothing is there (OWNER, its (uid, gid))."""
    up, name = staged.at(path)
    fd = os.open(name, _FILE, dir_fd=up)
    try:
        _hand_over(fd, writer)
    finally:
        os.close(fd)
    try:
        up, name = source.at(path)
        made_link(link, name, *owner, dir_fd=up)
    except (FileExistsError, FileNotFoundError, NotADirectoryError):
        pass  # the link, or what its owner did there since


def _not_as_published(wrong, total):
    return Error(
        f"{len(wrong)} of {total} files are not as published, nothing more was moved: " + "; ".join(wrong[:5])
    )


def survey(where, partial, source, manifest, requester, writer, part=False):
    """The manifest of what adopt moves from SOURCE (REQUESTER's) to WHERE: MANIFEST's
    files as published (or brought into PARTIAL by a run cut short), each with the size it
    has (none published, the size found), and, with PART, only those SOURCE has, "of" the
    publication's count; Error when a file is not as published (without PART, a missing
    one too) or none is there. Nothing moves."""
    uid, files = account_of(requester).pw_uid, manifest["files"]
    above = open_dir(os.path.dirname(where))
    trees = []
    try:
        dev = os.fstat(above).st_dev
        src = Tree(open_dir(source))
        trees.append(src)
        staged = Staged(Tree(os.dup(above)), os.path.basename(partial))
        trees.append(staged.tree)
        chosen, wrong = {}, []
        for path in sorted(files):
            want = files[path]
            st = staged.stat(path, want, (writer[0], uid))
            if st is None:
                st, err = stat_at(src, path)
                if st is None and part and err in (errno.ENOENT, errno.ENOTDIR):
                    continue
                why = judge(st, want, uid, dev) if st else os.strerror(err)
                if why:
                    wrong.append(f"{path}: {why}")
                    continue
            chosen[path] = {**want, "size": st.st_size}
    finally:
        for tree in trees:
            tree.close()
        os.close(above)
    if wrong:
        raise _not_as_published(wrong, len(files))
    if not chosen:
        raise Error(f"{source} has none of the {len(files)} published files")
    doc = {"url": manifest["url"], "revision": manifest["revision"], "files": chosen}
    if len(chosen) < manifest.get("of", len(files)):
        doc["of"] = manifest.get("of", len(files))
    return doc


def adopt(where, partial, source, manifest, requester, writer):
    """MANIFEST's files (survey's: each there, of its size) from SOURCE (REQUESTER's) to
    WHERE by way of PARTIAL, WRITER's (uid, gid); {"files", "bytes"}."""
    account, files = account_of(requester), manifest["files"]
    uid = account.pw_uid
    above = open_dir(os.path.dirname(where))
    src = out = None
    try:
        dev = os.fstat(above).st_dev
        src = Tree(open_dir(source))
        out = Tree(above, writer)
        at = Staged(out, os.path.basename(partial))
        todo = [p for p in sorted(files) if at.stat(p, files[p], (writer[0], uid)) is None]
        wrong = [f"{p}: {why}" for p in todo if (why := _why(src, p, files[p], uid, dev))]
        if wrong:
            raise _not_as_published(wrong, len(files))
        for path in sorted(set(files) - set(todo)):
            finish(src, at, path, (uid, account.pw_gid), writer, os.path.join(where, path))
        for path in todo:
            take(src, at, path, files[path], uid, dev, writer, os.path.join(where, path))
        os.rename(os.path.basename(partial), os.path.basename(where), src_dir_fd=above, dst_dir_fd=above)
        os.fsync(above)  # before the ledger, which is synced, says so; the renames before it go with it
    finally:
        for tree in (src, out):
            if tree:
                tree.close()
        if out is None:
            os.close(above)
    return {"files": len(files), "bytes": sum(f["size"] for f in files.values())}


def _why(tree, path, want, uid, dev):
    st, err = stat_at(tree, path)
    return judge(st, want, uid, dev) if st else os.strerror(err)


class Staged:
    """The hidden directory NAME of TREE, by the published paths."""

    def __init__(self, tree, name):
        self.tree, self.name = tree, name

    def at(self, path):
        return self.tree.at(f"{self.name}/{path}")

    def stat(self, path, want, owners):
        """PATH's stat where an earlier run brought it (a plain file of the published size, of
        one of OWNERS: the writer, and the requester where it stopped right after the
        rename; nobody else can put a file there), or None."""
        st, _ = stat_at(self, path)  # where no run made it, its directory is not there either
        ok = st and stat.S_ISREG(st.st_mode) and st.st_uid in owners
        return st if ok and st.st_size == want.get("size", st.st_size) else None


def read_whole(path, sinks, pace):
    """PATH read once from start to end, each chunk to every one of SINKS; PACE told each
    chunk's size. Its size."""
    size = 0
    with open(path, "rb", buffering=0) as f:
        while chunk := f.read(CHUNK):
            for sink in sinks:
                sink(chunk)
            size += len(chunk)
            pace(len(chunk))
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)  # nobody else asked for these pages
    return size


def oid_of(path, want, pace):
    """Git's name for the file PATH as it is now: its content's, or its LFS pointer's."""
    size = os.path.getsize(path)
    content = hashlib.sha256() if want["lfs"] else hashlib.sha1(b"blob %d\0" % size, usedforsecurity=False)
    read_whole(path, [content.update], pace)
    if not want["lfs"]:
        return content.hexdigest()
    pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{content.hexdigest()}\nsize {size}\n".encode()
    return hashlib.sha1(b"blob %d\0" % len(pointer) + pointer, usedforsecurity=False).hexdigest()


class _Parts:
    """The MD5s of a stream's parts of SIZE bytes, as S3 makes a multipart upload's ETag."""

    def __init__(self, size):
        self.size, self.left, self.part, self.digests = size, size, hashlib.md5(usedforsecurity=False), []

    def update(self, data):
        while data:
            here, data = data[: self.left], data[self.left :]
            self.part.update(here)
            self.left -= len(here)
            if not self.left:
                self.close()

    def close(self):
        if self.left < self.size:
            self.digests.append(self.part.digest())
        self.part, self.left = hashlib.md5(usedforsecurity=False), self.size

    def etag(self):
        self.close()
        return f"{hashlib.md5(b''.join(self.digests), usedforsecurity=False).hexdigest()}-{len(self.digests)}"


def part_sizes(size, count):
    """The whole-MiB part sizes, S3's least first, that cut SIZE bytes into COUNT parts."""
    found, n = [], max(5, -(-size // count // MIB))
    while n * MIB * (count - 1) < size and len(found) < PART_SIZES_TRIED and n <= 5 << 10:
        if -(-size // (n * MIB)) == count:
            found.append(n * MIB)
        n += 1
    return found


def etag_of(path, want, pace):
    """The S3 ETag of the file PATH as it is now, in the form of the published one: the
    MD5 of its content, or of its parts' (each part size that gives the published count
    tried in the one read: the published ETag if one gives it)."""
    count = int(want["etag"].partition("-")[2] or 0)
    if not count:
        whole = hashlib.md5(usedforsecurity=False)
        read_whole(path, [whole.update], pace)
        return whole.hexdigest()
    tried = [_Parts(n) for n in part_sizes(os.path.getsize(path), count)]
    if not tried:
        return f"no part size of whole MiBs cuts it into {count} parts"
    read_whole(path, [t.update for t in tried], pace)
    etags = [t.etag() for t in tried]
    return want["etag"] if want["etag"] in etags else etags[0]


class _PacedFile:
    """A file whose reads are held to PACE: what a zip archive's check reads through."""

    def __init__(self, f, pace):
        self.f, self.pace = f, pace

    def read(self, n=-1):
        data = self.f.read(n)
        self.pace(len(data))
        return data

    def seek(self, *args):
        return self.f.seek(*args)

    def tell(self):
        return self.f.tell()

    def seekable(self):
        return True


# How many damaged members of an archive its fault names.
FAULTS_NAMED = 5


def zip_fault(path, pace):
    """Why the zip archive PATH fails its own checks (its directory, each member's CRC-32),
    or "". Every member is read, not up to the first bad one (ZipFile.testzip): whoever
    decides on the file needs how much of it is damaged."""
    bad, members = [], 0
    try:
        with open(path, "rb") as raw, zipfile.ZipFile(_PacedFile(raw, pace)) as archive:
            for member in archive.infolist():
                members += 1
                try:
                    with archive.open(member) as f:
                        while f.read(1 << 20):
                            pass
                except (zipfile.BadZipFile, zlib.error, EOFError, UnicodeDecodeError):
                    bad.append(member.filename)
    except (zipfile.BadZipFile, OSError, NotImplementedError, RuntimeError, UnicodeDecodeError) as e:
        return f"not a whole zip archive: {e}"
    if not bad:
        return ""
    more = f" and {len(bad) - FAULTS_NAMED} more" if len(bad) > FAULTS_NAMED else ""
    return f"{len(bad)} of its {members} members damaged (CRC-32): {', '.join(bad[:FAULTS_NAMED])}{more}"


def fingerprint(path, pace):
    """What a file without a proof is found to be: "sha256:HEX", or why it fails its own
    checks (a zip archive's)."""
    digest = hashlib.sha256()
    read_whole(path, [digest.update], pace)
    fault = zip_fault(path, pace) if zipfile.is_zipfile(path) else ""
    return fault or f"sha256:{digest.hexdigest()}"


def expected(want):
    """What a file's check must find: its proof (git's name, the ETag), or None: anything
    but a fault (fingerprint)."""
    return want.get("oid") or want.get("etag")


def found_good(found, want):
    want_found = expected(want)
    return found == want_found if want_found else bool(found) and found.startswith("sha256:")


def check(path, want, pace):
    """What the file PATH is found to be against WANT's proof (PROOFS)."""
    kind = proof(want)
    if kind == "git":
        return oid_of(path, want, pace)
    if kind == "s3":
        return etag_of(path, want, pace)
    return fingerprint(path, pace)


def pacer(rate, clock=time.monotonic, sleep=time.sleep):
    """A function told the bytes just read, which waits so that they come at RATE a second."""
    due = [clock()]

    def pace(size):
        due[0] = max(due[0], clock() - 1) + size / rate
        if (ahead := due[0] - clock()) > 0:
            sleep(ahead)

    return pace


def verify(where, manifest, progress, pace):
    """{"files", "bad": [path: why], "unproved"} of MANIFEST's files below WHERE: each
    checked against its proof, "unproved" those without one (fingerprint). PROGRESS keeps
    {path: what was found}: a file found good is not read again."""
    try:
        with open(progress) as f:
            found = json.load(f)
    except (OSError, ValueError):
        found = {}
    files = manifest["files"]
    for path, want in sorted(files.items()):
        if not found_good(found.get(path), want):
            try:
                found[path] = check(os.path.join(where, path), want, pace)
            except OSError as e:
                found[path] = e.strerror
            write_atomic(progress, json.dumps(found) + "\n")
    return {
        "files": len(files),
        "bad": [f"{p}: {found[p]}" for p in sorted(files) if not found_good(found[p], files[p])],
        "unproved": sum(proof(w) is None for w in files.values()),
    }
