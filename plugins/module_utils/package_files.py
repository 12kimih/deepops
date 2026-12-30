"""What the host's packages and deepops' staged installs own: the one reading of dpkg,
rpm, ucf and the staged_install manifests, for every module that must not take a path
something else owns (stale_files' removals, staged_install's overwrites).

    owned = {canonical(p) for p in owned_paths() | staged_paths(manifests)}
    canonical(path) in owned
    shipped_checksums()   each configuration file's md5 as its package ships it
"""

import glob
import json
import os
import subprocess
import sys

# dpkg's per-package files (<package>.list, its scripts): the one place it is named.
DPKG_INFO = "/var/lib/dpkg/info"
UCF_REGISTRY = "/var/lib/ucf/registry"
UCF_HASHFILE = "/var/lib/ucf/hashfile"
# Paths read from a file or a command are decoded as the OS decodes file names
# (os.fsdecode), so a name that is not UTF-8 equals the one os.walk yields: decoded with
# errors="replace", a package's own file would not match itself and count as unowned.
# How long a whole-database query (rpm -qal, dpkg --verify) may take: a held rpm lock
# or a hung NFS path must end the run with an error, not hold it forever.
QUERY_TIMEOUT = 900
FS = {"encoding": sys.getfilesystemencoding(), "errors": sys.getfilesystemencodeerrors()}


class Unread(OSError):
    """A package database query that did not answer: never read as "none found"."""


def query(argv, codes=(0,)):
    """ARGV's standard output, the one way a package database is asked. Unread when it
    cannot start, outlasts QUERY_TIMEOUT, exits with a code not in CODES (None: any; the
    verify commands exit non-zero when they find what is asked for), or says `error:`
    on standard error (rpm with a damaged or locked database does, and may still exit 0
    with nothing on standard output)."""
    try:
        done = subprocess.run(argv, capture_output=True, check=False, timeout=QUERY_TIMEOUT, **FS)
    except subprocess.TimeoutExpired:
        raise Unread(f"{argv[0]} did not answer within {QUERY_TIMEOUT} s") from None
    except OSError as e:
        raise Unread(f"{argv[0]} could not run: {e}") from e
    stderr = (done.stderr or "").strip().splitlines()
    errors = [ln for ln in stderr if ln.startswith("error:")]
    if errors or (codes is not None and done.returncode not in codes):
        said = "; ".join(errors or stderr[:3]) or "nothing on standard error"
        raise Unread(f"{' '.join(argv[:2])} exited {done.returncode}: {said}")
    return done.stdout


def owned_paths():
    """Every path a package owns (dpkg, else rpm). On Debian that includes the
    configuration files a package's scripts keep through ucf (/etc/ssh/sshd_config,
    /etc/default/grub): dpkg does not list them, ucf's registry does. Unread when the
    database does not answer, or answers that no package owns anything: every caller
    reads the set as "what must stay", so an empty one from a damaged database would
    let stale_files remove every kernel's modules but the running one's. Empty only
    where neither dpkg nor rpm is."""
    paths = set()
    info = DPKG_INFO
    if os.path.isdir(info):
        for name in os.listdir(info):
            if name.endswith(".list"):
                with open(os.path.join(info, name), **FS) as listing:
                    paths.update(line.rstrip("\n") for line in listing if line.strip())
        if not paths:
            raise Unread(f"{info} lists no package's files: the dpkg database is damaged")
        return paths | ucf_paths()
    try:
        out = query(["rpm", "-qal"])
    except Unread as e:
        if isinstance(e.__cause__, FileNotFoundError):
            return paths  # no rpm either: nothing is owned
        raise
    paths.update(line for line in out.splitlines() if line.startswith("/"))
    if not paths:
        raise Unread("rpm -qal named no file: the rpm database is damaged")
    return paths


def ucf_paths():
    """The configuration files packages' scripts keep through ucf (its registry), which
    dpkg does not list."""
    if not os.path.isfile(UCF_REGISTRY):
        return set()
    with open(UCF_REGISTRY, **FS) as registry:
        return {line.split()[-1] for line in registry if len(line.split()) > 1}


def obsolete_conffiles(packages):
    """{path: (package, md5)} of the conffiles of the installed PACKAGES (names, without
    an architecture) that dpkg marks obsolete: a later version of the package no longer
    ships them, and dpkg leaves them where they are, still in the package's list. {}
    where dpkg is not."""
    if not os.path.isdir(DPKG_INFO):
        return {}
    found, package = {}, None
    for line in query(["dpkg-query", "-W", "-f", "${Package}\n${Conffiles}\n"]).splitlines():
        words = line.split()
        if line and not line[0].isspace():
            package = line.strip()
        elif package in packages and len(words) == 3 and words[2] == "obsolete":
            found[words[0]] = (package, words[1])
    return found


def listed_by(paths):
    """{path: {package}} of the dpkg packages whose list names each of PATHS."""
    wanted, found = set(paths), {}
    for name in os.listdir(DPKG_INFO) if os.path.isdir(DPKG_INFO) else ():
        if name.endswith(".list"):
            with open(os.path.join(DPKG_INFO, name), **FS) as listing:
                for line in listing:
                    if line.rstrip("\n") in wanted:
                        found.setdefault(line.rstrip("\n"), set()).add(name[: -len(".list")].split(":")[0])
    return found


# rpm's line per file of every installed package (rpm(8) --queryformat, [] iterating
# over the file tags): its flags (FILEFLAGS:fflags, "c" a configuration file), the
# digest it ships (FILEDIGESTS, in the package's FILEDIGESTALGO; empty for a directory or
# a ghost) and the path, which may hold spaces.
RPM_FILES = "[%{FILEFLAGS:fflags} %{FILEDIGESTS} %{FILENAMES}\n]"


def shipped_checksums(run=subprocess.run):
    """{path: digest} of every configuration file as its installed package ships it: dpkg's
    conffiles (md5; one a package no longer ships, marked obsolete, left out) and the files
    a package's scripts keep through ucf (its hashfile); where dpkg is not, rpm's %config
    files (their digests in the package's algorithm, host_audit.shipped_as). Nothing where
    neither answers."""
    shipped = {}
    if not os.path.isdir(DPKG_INFO):
        try:
            out = run(["rpm", "-qa", "--queryformat", RPM_FILES], capture_output=True, check=False,
                      timeout=QUERY_TIMEOUT, **FS).stdout  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            return shipped
        for line in out.splitlines():
            flags, _, rest = line.partition(" ")
            digest, _, path = rest.partition(" ")
            if "c" in flags and digest and path.startswith("/"):
                shipped[path] = digest
        return shipped
    try:
        out = run(
            ["dpkg-query", "-W", "-f", "${Conffiles}\n"],
            capture_output=True,
            check=False,
            timeout=QUERY_TIMEOUT,
            **FS,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return shipped
    for line in out.splitlines():
        words = line.split()
        if len(words) == 2 and words[0].startswith("/"):
            shipped[words[0]] = words[1]
    if os.path.isfile(UCF_HASHFILE):
        with open(UCF_HASHFILE, **FS) as hashes:
            for line in hashes:
                words = line.split(None, 1)
                if len(words) == 2 and words[1].strip().startswith("/"):
                    shipped[words[1].strip()] = words[0]
    return shipped


# What a build names its record, beside the program or tree it installed (roles/build_record).
BUILD_RECORD = ".built-from"


def staged_paths(manifests):
    """Every file and directory a staged install's manifest in MANIFESTS lists, and the
    record of the build beside one."""
    paths = set()
    if not manifests:
        return paths
    for manifest in glob.glob(os.path.join(manifests, "*.json")):
        files, dirs = manifest_paths(manifest)
        paths.update(files, dirs)
    paths.update({p + BUILD_RECORD for p in paths if os.path.isfile(p + BUILD_RECORD)})
    return paths


def manifest_paths(manifest):
    """The files and the directories one staged_install manifest lists (none if absent)."""
    try:
        with open(manifest, **FS) as f:
            data = json.load(f)
    except FileNotFoundError:
        return set(), set()
    return set(data.get("files", [])), set(data.get("dirs", []))


# Merged /usr: /lib, /bin and /sbin are links into /usr, and dpkg lists a file under
# whichever name its package was built with (a kernel's modules under /lib/modules, a
# newer one's under /usr/lib/modules). Every path is compared spelled one way, or an
# installed kernel's module tree reads as nobody's.
MERGED = tuple(f"/{d}" for d in ("bin", "sbin", "lib", "lib32", "lib64", "libx32") if os.path.islink(f"/{d}"))


def canonical(path):
    """PATH with a merged-/usr alias spelled through /usr (/lib/x -> /usr/lib/x)."""
    for alias in MERGED:
        if path == alias or path.startswith(alias + "/"):
            return "/usr" + path
    return path
