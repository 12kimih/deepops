"""What changes how a host behaves without a package's or deepops' say, read-only: the
one audit core of the stale_files report (roles/stale_files, on demand) and the daily
drift check on every host (cluster_tools.host_drift, roles/host_drift). Nothing here
removes or changes anything.

    unowned_config(config_dirs, owned, claimed)  files no package owns and no record claims
    unit_overrides(owned)                        unit files and drop-ins no package owns
    prompt_copies()                              .dpkg-old, .ucf-dist, .rpmnew, .bak, ... under /etc
    superseded_copy(path, shipped)               why one of them holds nothing the host needs
    copy_diffs(paths)                            what each copy holds against that file
    shadowed(path)                               the file a hand copy was made of, by its name
    changed_conffiles()                          a package's conffiles changed (dpkg --verify)
    unclaimed(paths, claimed)                    those of paths no record claims (its edits)
    still_changed(paths)                         of those found earlier, the ones changed now
    settings_lines(paths)                        what those files set, for a person to read
    removed_packages()                           removed, not purged (dpkg rc)
    orphan_modules(owned)                        /lib/modules trees no package owns
    unclaimed_software(top, claimed)             what stands in the shared software tree unclaimed
    apt_insecure()                               apt settings that accept unsigned sources
    dnf_insecure()                               dnf repositories that accept unsigned packages
    audit(config_dirs, owned, claimed, files)    the eight above, by kind
    pam_drift(...)                               PAM stacks pam-auth-update would rewrite
    authselect_drift(...)                        PAM files authselect would rewrite
    hand_apt(paths, since, tools)                apt runs a person typed, not a tool's
    hand_dnf(path, since, tools, mark)           dnf runs a person typed, not a tool's
    record_claims(path)                          what the component record says deepops wrote

An item deepops wrote is marked "(deepops)" (labelled): its name or text says so
(module_utils/deepops_marks). Debian family for the dpkg, apt and pam-auth-update
readings; RHEL family for the dnf and authselect ones; rpm for the conffiles and their
shipped digests there. Each finds nothing where its tool is not. Python 3.9 or newer, standard library only: shipped as
ansible.module_utils.host_audit to the stale_files module and inside the cluster_tools
package (roles/cluster_tools_lib), the very same file.
"""

import configparser
import contextlib
import difflib
import filecmp
import fnmatch
import glob
import gzip
import hashlib
import json
import os
import pwd
import re
import sqlite3
import stat
import subprocess
import time

# Imported as modules (not their names), so the tests and Ansible's module packer can
# register the module_utils by path in any order; inside the cluster_tools package the
# copies shipped beside this file.
if __name__.startswith("ansible."):
    # module_utils.deepops_marks, module_utils.package_files: as the digests name them
    from ansible.module_utils import deepops_marks, dpkg_status, fstypes, package_files, path_placement
else:
    from . import deepops_marks, dpkg_status, fstypes, package_files, path_placement

# A copy's name: the file it sits beside (group "beside"), then what left it. A package's
# offer (group "offer") is the version dpkg, ucf or rpm would have installed over a
# changed file; a replaced version (group "replaced") is the file before dpkg, ucf, rpm
# or a package's script (adduser's .update-old) put the package's in its place, or before
# Ubuntu's installer wrote its own (curtin's .curtin.orig, .curtin.old before 24.04's
# release: https://bugs.launchpad.net/curtin/+bug/2058741). Neither is read again. rpm's: a %config(noreplace) file changed on the host gets the package's
# new version beside it as .rpmnew; a %config file changed on the host is kept as .rpmsave
# when the package's version replaces it, and a file that was there before the package
# as .rpmorig (rpm's "Configuration files" document).
# .dpkg-new and .dpkg-tmp are dpkg's working files: an unpacked package's configuration
# file waits as .dpkg-new, and dpkg skips the file when that is gone (dpkg's configure.c).
# .dpkg-bak is what dpkg-maintscript-helper(1) keeps for a package's scripts.
PROMPT_COPY = re.compile(
    r"(?P<beside>.+?)"
    r"(\.(?P<offer>dpkg-dist|ucf-dist|rpmnew)"
    r"|\.(?P<replaced>dpkg-old|ucf-old|update-old|curtin\.(orig|old)|rpmsave|rpmorig)"
    r"|\.dpkg-(new|bak|tmp)|\.ucf-new|\.bak|\.orig|\.save|\.old|~)"
)
# A copy named by its day, after the file it was made of: name.2025-01-31, name.20250131,
# name.20250131_120000 or -120000, name-2025-01-31; and Ansible's backup copies
# (<file>.<pid>.<YYYY-MM-DD@HH:MM:SS>~).
DATED_COPY = re.compile(
    r"(?P<beside>.+?)(?:[.-]\d{4}-?\d\d-?\d\d(?:[_-]?\d{4,6})?|\.\d+\.\d{4}-\d\d-\d\d@\d\d:\d\d:\d\d~)"
)
# Directories whose *.old files are a package's own working copies, not a person's.
PROMPT_COPY_SKIP = ("/etc/xml/",)
DEEPOPS = " (deepops)"


def run_lines(argv, codes=(0,)):
    """ARGV's output lines (package_files.query: package_files.Unread when it does not
    answer, exits with a code not in CODES or says error:)."""
    return package_files.query(argv, codes).splitlines()


# What a component record item claims as deepops' own (roles/component_record): the files
# a role writes (file:), the package's or system's files it edits in place (edit:), and
# the directories it owns (dir: and tree:, everything under them).
CLAIM_FILES = ("file", "edit")
CLAIM_DIRS = ("dir", "tree")


def record_claims(path):
    """(files, dirs) the component record at PATH claims: canonical file paths, and
    directory prefixes ending in "/". Nothing for a missing or unreadable record."""
    try:
        with open(path) as f:
            items = json.load(f).get("items", {})
    except (OSError, ValueError):
        return set(), ()
    split = [i.partition(":")[::2] for i in items]
    files = {package_files.canonical(ident) for kind, ident in split if kind in CLAIM_FILES and ident}
    dirs = tuple(ident.rstrip("/") + "/" for kind, ident in split if kind in CLAIM_DIRS and ident)
    return files, dirs


def text_matches(path, pattern):
    try:
        with open(path, errors="replace") as f:
            return re.search(pattern, f.read(1 << 20)) is not None
    except OSError:
        return False


def labelled(path, text=True):
    """path, marked "(deepops)" when its name, or its TEXT where that is read, says a deepops
    role wrote it."""
    ours = deepops_marks.named_deepops(os.path.basename(path)) or (text and deepops_marks.text_marked(path))
    return f"{path}{DEEPOPS}" if ours else path


def _shared():
    """The mount table of now, and the types that are another host's or shared by many."""
    return path_placement.mounts(path_placement.mount_text()), path_placement.network_types(
        fstypes.SHARED_PROMQL
    )


def placing():
    """What tells of a path where it leads and whether that is on another host's filesystem
    (path_placement.placement), by the mount table of now. What a link leads to there is
    never looked at: that waits for a file server that is gone, and the audit would find
    another thing while it is."""
    table, network = _shared()
    return lambda path: path_placement.placement(path, table, network)


def walk(root):
    """(directory, the names in it that are no directory) of ROOT and what is below it. As
    os.walk, no link is followed and one to a directory is no name; but os.walk looks at what
    each leads to, and here one into another host's filesystem is a name (placing); such a
    filesystem mounted below ROOT is not entered."""
    place, left = placing(), [root]
    shares = path_placement.below(root, *_shared())
    while left:
        top, names = left.pop(), []
        try:
            with os.scandir(top) as entries:
                for entry in entries:
                    if not entry.is_symlink():
                        if entry.is_dir(follow_symlinks=False):
                            left += [entry.path] if entry.path not in shares else []
                        else:
                            names.append(entry.name)
                    elif place(entry.path)["network"] or not os.path.isdir(entry.path):
                        names.append(entry.name)
        except OSError:  # gone meanwhile
            continue
        yield top, names


def unowned_config(config_dirs, owned, claimed):
    """The files and links in CONFIG_DIRS that no package owns and no record CLAIMED; a link
    into another host's filesystem by its name and its place alone (placing)."""
    found, place = [], placing()
    for top in config_dirs:
        if not os.path.isdir(top):
            continue
        for name in sorted(os.listdir(top)):
            path = os.path.join(top, name)
            if package_files.canonical(path) in owned or path.startswith(claimed):
                continue
            if os.path.islink(path):
                leads = place(path)
                # A link to a package's own file is its maintainer script's (landscape's motd).
                if package_files.canonical(leads["place"]) in owned:
                    continue
                if leads["network"]:
                    found.append(labelled(path, text=False))
                    continue
            elif os.path.isdir(path):
                continue
            if script_wrote(path) or snapd_wrote(path, owned):
                continue
            found.append(labelled(path))
    return found


# A file a package's maintainer script says it generated (package_files.DPKG_INFO).
GENERATED = re.compile(
    r"generated by /var/lib/dpkg/info/([a-z0-9][a-z0-9.+-]*(?::[a-z0-9]+)?\.(?:pre|post)inst)\b"
)


def _names(script, path):
    """Whether the maintainer script at SCRIPT names PATH, whole."""
    return text_matches(script, rf"(?<![\w./-]){re.escape(path)}(?![\w./-])")


def script_wrote(path):
    """Whether PATH says an installed package's script generated it, and that script names
    it: the package's file, written anew at its next configuration when it is missing
    (screen's /etc/tmpfiles.d/screen-cleanup.conf)."""
    try:
        with open(path, errors="replace") as f:
            match = GENERATED.search(f.read(4096))
    except OSError:
        return False
    return bool(match) and _names(os.path.join(package_files.DPKG_INFO, match.group(1)), path)


# What snapd writes as it mounts and connects each snap, by its own marks: a revision's
# mount unit names the snap's file in snapd's directory (snapd 2.78 writes no X-Snappy
# line there; its service units keep one), and a snap's udev rules open with snapd's
# line. Its own while snapd is installed; once it is gone, leftovers.
SNAPD = "/usr/lib/snapd/snapd"
SNAPD_UNIT = r"(?m)^(X-Snappy=yes|What=/var/lib/snapd/snaps/[^/\n]+\.snap)$"
SNAPD_RULES = re.compile(r"70-snap\.[^/]+\.rules")


def snapd_wrote(path, owned):
    """Whether the installed snapd wrote PATH for a snap (SNAPD_UNIT, SNAPD_RULES)."""
    if package_files.canonical(SNAPD) not in owned:
        return False
    if SNAPD_RULES.fullmatch(os.path.basename(path)):
        return text_matches(path, r"\A# This file is automatically generated\.\n")
    return text_matches(path, SNAPD_UNIT)


def script_keeps(path):
    """Whether an installed package's script names the copy at PATH: its own, kept to put
    back when the package goes (systemd-resolved's /etc/.resolv.conf.systemd-resolved.bak)."""
    scripts = glob.glob(os.path.join(package_files.DPKG_INFO, "*.postinst")) + glob.glob(
        os.path.join(package_files.DPKG_INFO, "*.preinst")
    )
    return any(_names(script, path) for script in scripts)


def script_left_empty(path):
    """Whether PATH holds no line but comments and a package's script names it: a file the
    script puts there on every configuration (mariadb-server's
    mariadb.service.d/migrated-from-my.cnf-settings.conf). It changes nothing; with a line
    of its own it is somebody's."""
    return not text_matches(path, r"(?m)^[ \t]*[^\s#;]") and script_keeps(path)


def unit_overrides(owned, root="/etc/systemd/system"):
    found = []
    for top, names in walk(root):
        if top != root and not top.endswith(".d"):
            continue  # .wants/.requires hold enable links
        for name in sorted(names):
            path = os.path.join(top, name)
            if package_files.canonical(path) in owned or os.path.islink(path) or snapd_wrote(path, owned):
                continue
            if script_left_empty(path):
                continue
            found.append(path)
    return [labelled(p) for p in sorted(found)]


# The copies a running service keeps of its own configuration, written anew as it changes
# it: 389 Directory Server's dse.ldif.bak, in each instance's directory.
SERVICE_COPIES = re.compile(r"/dirsrv/slapd-[^/]+/dse\.ldif\.bak")


def prompt_copies(root="/etc"):
    found = []
    for top, names in walk(root):
        if (top + "/").startswith(PROMPT_COPY_SKIP):
            continue
        for name in names:
            match, path = PROMPT_COPY.fullmatch(name), os.path.join(top, name)
            if SERVICE_COPIES.fullmatch(path[len(root.rstrip("/")) :]):
                continue
            if match and (match.group("offer") or match.group("replaced") or not script_keeps(path)):
                found.append(path)
    return sorted(found)


# The digest a package database records, by its length in hex: dpkg's and ucf's md5,
# rpm's per package (FILEDIGESTALGO: sha256 since rpm 4.6's default; md5 in an old
# package).
DIGESTS = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}


def _md5(path):
    return _digest(path, "md5")  # the checksum dpkg and ucf record


def _digest(path, algorithm):
    digest = hashlib.new(algorithm, usedforsecurity=False)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def shipped_as(path, recorded):
    """Whether the file at PATH is what its package ships: RECORDED (shipped_checksums'
    digest of it), read in the algorithm its length names; never without one."""
    algorithm = DIGESTS.get(len(recorded or ""))
    return algorithm is not None and _digest(path, algorithm) == recorded


def superseded_copy(path, shipped, claimed=frozenset()):
    """Why the prompt copy at PATH holds nothing the host needs, or None while it may:
    it is the version a package or the installer replaced (.dpkg-old, .ucf-old,
    .update-old, .curtin.orig, .rpmsave, .rpmorig), which nothing reads; or a package's
    offer (.dpkg-dist, .ucf-dist, .rpmnew) beside a file that is already what the
    installed package ships (SHIPPED: package_files.shipped_checksums()) or that a
    role writes (CLAIMED: record_claims' files); or it equals the file it sits beside. An
    offer beside a file changed by hand stays, the sign of that change, and so does a
    hand copy that differs. Never without the file itself (a package's script may be
    between moving it away and writing the new one), never dpkg's working files."""
    match = PROMPT_COPY.fullmatch(path)
    if not match or re.search(r"\.(dpkg-(new|tmp|bak)|ucf-new)$", path):
        return None
    beside = match.group("beside")
    if (
        os.path.islink(path)
        or os.path.islink(beside)
        or not (os.path.isfile(path) and os.path.isfile(beside))
    ):
        return None
    try:
        if filecmp.cmp(path, beside, shallow=False):
            return f"equals {beside}"
        if match.group("replaced"):
            return f"the version {beside} replaced"
        if match.group("offer") and package_files.canonical(beside) in claimed:
            return f"a role writes {beside}"
        if match.group("offer") and shipped_as(beside, shipped.get(beside)):
            return f"{beside} is its package's current version"
    except OSError:
        return None
    return None


def shadowed(path):
    """The file the copy at PATH was made of, by its name (a prompt or editor copy, a dated
    copy, Ansible's backup), when that file is there beside it; else None."""
    for pattern in (PROMPT_COPY, DATED_COPY):
        match = pattern.fullmatch(path)
        if match and os.path.isfile(match.group("beside")):
            return match.group("beside")
    return None


# A diff longer than this many lines is cut, the rest counted.
DIFF_LINES = 200


# The highest directory hidden() reads the mode of (the root; a test's own tree).
TOP = "/"


def hidden(path):
    """Why a person may not be shown PATH, or None: what this report shows is what any
    account on the host could read, so a file is shown only when its mode lets everyone
    read it and every directory above it lets everyone through (a web
    login's database, 0644 in a directory only its service enters, was shown whole, its
    refresh tokens with it), and only text (a NUL byte in the first MiB: binary)."""
    try:
        if not os.stat(path).st_mode & stat.S_IROTH:
            return "not readable by everyone: it may hold a secret"
        parent = os.path.dirname(os.path.abspath(path))
        while True:
            if not os.stat(parent).st_mode & stat.S_IXOTH:
                return f"in {parent}, which not everyone may enter: it may hold a secret"
            if parent in (TOP, os.path.dirname(parent)):
                break
            parent = os.path.dirname(parent)
        with open(path, "rb") as f:
            if b"\0" in f.read(1 << 20):
                return "binary"
    except OSError as e:
        return f"unreadable: {e.strerror}"
    return None


def copy_diffs(paths, skip=(), limit=DIFF_LINES):
    """{path: what the copy at PATH holds against the file it shadows (shadowed)}:
    {"shadows", "diff"} (a unified diff from that file to the copy, "" when equal), or
    {"shadows", "skipped": why}. Never shown: a copy or file hidden() keeps from a person
    (not everyone's to read, or binary), one under one of SKIP (shell patterns), a tree."""
    out = {}
    for path in sorted(paths):
        beside = shadowed(path)
        entry = {"shadows": beside}
        out[path] = entry
        if os.path.isdir(path) and not os.path.islink(path):
            entry["skipped"] = "a tree"
            continue
        if beside is None:
            entry["skipped"] = "no file of the name it copies beside it"
            continue
        if any(fnmatch.fnmatchcase(p, pattern) for p in (path, beside) for pattern in skip):
            entry["skipped"] = "the site keeps it from diffs (stale_files_diff_skip)"
            continue
        why = next(filter(None, map(hidden, (path, beside))), None)
        if why:
            entry["skipped"] = why
            continue
        try:
            with open(beside, "rb") as f:
                old = f.read(1 << 20)
            with open(path, "rb") as f:
                new = f.read(1 << 20)
        except OSError as e:
            entry["skipped"] = f"unreadable: {e.strerror}"
            continue
        lines = list(
            difflib.unified_diff(
                old.decode(errors="replace").splitlines(),
                new.decode(errors="replace").splitlines(),
                fromfile=beside,
                tofile=path,
                lineterm="",
            )
        )
        if len(lines) > limit:
            lines = lines[:limit] + [f"({len(lines) - limit} more lines)"]
        entry["diff"] = "\n".join(lines)
    return out


def changed_conffiles():
    if os.path.isdir(package_files.DPKG_INFO):
        # dpkg --verify: "??5?????? c /etc/x" for a conffile whose checksum differs; it
        # exits 1 when one does, 2 when it could not check.
        lines = run_lines(["dpkg", "--verify"], codes=(0, 1))
        found = sorted({ln.split()[-1] for ln in lines if ln[2:3] == "5" and " c " in ln})
        # It holds a file to every package that lists it, one removed but not purged too:
        # fuse's old checksum of /etc/fuse.conf, which fuse3 ships now. The installed
        # package's word counts, as in still_changed: judged two ways, such a file left
        # the kept list and was new again at each full read.
        shipped = package_files.shipped_checksums() if found else {}
        return [p for p in found if not (os.path.isfile(p) and shipped_as(p, shipped.get(p)))]
    # rpm -V exits with the number of packages that differ: only its error: tells a
    # database that did not answer.
    lines = run_lines(["rpm", "-Va", "--configfiles"], codes=None)
    return sorted({ln.split()[-1] for ln in lines if ln[2:3] == "5"})


def unclaimed(paths, claimed):
    """Those of PATHS (changed conffiles) not in CLAIMED, the canonical files a component
    record claims: a package's file a role edits in place (edit:) is deepops' own."""
    return [p for p in paths if package_files.canonical(p) not in claimed]


def still_changed(paths):
    """Those of PATHS (an earlier changed_conffiles) changed now, read file by file: on
    dpkg against the checksum its database holds (one it holds none for stays while the
    file is there), elsewhere by rpm's word on the packages of these files."""
    if not paths:
        return []
    if not os.path.isdir(package_files.DPKG_INFO):
        # A file gone since is no change, as on dpkg below: rpm -Vf refuses a path that
        # does not exist (error:), and the whole run went unread with it.
        present = [p for p in paths if os.path.lexists(p)]
        if not present:
            return []
        lines = run_lines(["rpm", "-Vf", "--", *present], codes=None)
        return sorted({ln.split()[-1] for ln in lines if ln[2:3] == "5"} & set(present))
    shipped, left = package_files.shipped_checksums(), []
    for path in paths:
        # Gone: dpkg --verify says missing, not changed. Asked first: without a checksum
        # (its package purged) the file is never read, and no error says it is gone.
        if not os.path.lexists(path):
            continue
        try:
            if not shipped_as(path, shipped.get(path)):
                left.append(path)
        except OSError:  # gone meanwhile
            continue
    return left


def removed_packages():
    if not os.path.isdir(package_files.DPKG_INFO):
        return []  # no dpkg: rpm removes a package's files with it
    lines = run_lines(["dpkg-query", "-W", "-f", "${db:Status-Abbrev} ${binary:Package}\n"])
    return sorted(dpkg_status.packages(lines, dpkg_status.CONFIG_FILES))


def orphan_modules(owned, root="/lib/modules"):
    if not os.path.isdir(root):
        return []
    keep = {os.uname().release}
    prefix = package_files.canonical("/lib/modules") + "/"  # where packages put modules, ROOT or not
    for path in owned:
        if path.startswith(prefix) and path.count("/") > prefix.count("/"):
            keep.add(path[len(prefix) :].split("/")[0])
    return [os.path.join(root, v) for v in sorted(os.listdir(root)) if v not in keep]


# What a filesystem itself keeps at the top of a tree: its snapshots (IBM Storage Scale's
# mmsnapdir, NFS servers', ZFS's) and what fsck found.
FILESYSTEMS_OWN = frozenset((".snapshots", ".snapshot", ".zfs", "lost+found"))


def unclaimed_software(top, claimed):
    """What stands right below TOP, the shared software tree (roles/deepops_paths sm_prefix),
    that no component record CLAIMED, whole or in part: an install nothing updates and
    nothing removes. Every host sees the tree and one has the claims on it, so the caller
    says who looks (roles/host_drift); an empty directory is no item."""
    if not os.path.isabs(top):
        return []
    try:
        names = sorted(set(os.listdir(top)) - FILESYSTEMS_OWN)
    except OSError:  # no such tree here
        return []
    found = []
    for path in (os.path.join(top, name) for name in names):
        whole = path + "/"
        if any(whole.startswith(own) or own.startswith(whole) for own in claimed):
            continue
        if os.path.isdir(path) and not os.path.islink(path) and not os.listdir(path):
            continue
        found.append(path)
    return found


# What makes apt take packages it cannot authenticate (apt-secure(8)): the apt.conf
# options (apt.conf(5), apt-get(8); TrustCDROM: /usr/share/doc/apt/examples/configure-index)
# and the sources.list(5) options of one source, each read as apt reads a boolean.
APT_INSECURE_OPTIONS = (
    "APT::Get::AllowUnauthenticated",
    "Acquire::AllowInsecureRepositories",
    "Acquire::AllowWeakRepositories",
    "Acquire::AllowDowngradeToInsecureRepositories",
    "APT::Authentication::TrustCDROM",
)
APT_INSECURE_SOURCE = ("trusted", "allow-insecure", "allow-weak", "allow-downgrade-to-insecure")
# apt's true (apt-config shell NAME OPTION/b answers 'true' for each).
APT_TRUE = ("yes", "true", "1", "on", "with", "enable")


def _apt_files(apt_dir, conf, single, glob_suffix):
    out = [os.path.join(apt_dir, single)]
    directory = os.path.join(apt_dir, conf)
    if os.path.isdir(directory):
        out += [os.path.join(directory, n) for n in sorted(os.listdir(directory)) if n.endswith(glob_suffix)]
    return [p for p in out if os.path.isfile(p)]


def apt_insecure(apt_dir="/etc/apt", config_lines=None):
    """What makes apt accept unsigned or unverifiable sources, as "FILE: OPTION": an
    apt.conf option apt reads as true (apt-config, CONFIG_LINES its output in tests), by
    the files that name it, and a source's option (trusted, allow-insecure, allow-weak,
    allow-downgrade-to-insecure) set to yes, in one-line and deb822 sources alike. []
    where there is no apt."""
    if config_lines is None:
        if not os.path.isdir(apt_dir):
            return []
        argv = ["apt-config", "shell"]
        for n, option in enumerate(APT_INSECURE_OPTIONS):
            argv += [f"V{n}", f"{option}/b"]
        config_lines = run_lines(argv)
    found = set()
    on = {int(m.group(1)) for m in (re.fullmatch(r"V(\d+)='true'", ln.strip()) for ln in config_lines) if m}
    confs = _apt_files(apt_dir, "apt.conf.d", "apt.conf", "")
    for n in sorted(on):
        option = APT_INSECURE_OPTIONS[n]
        last = option.rsplit("::", 1)[-1]
        named = [p for p in confs if text_matches(p, rf"(?i)\b{re.escape(last)}\b")]
        found.update(f"{p}: {option}" for p in (named or ["apt.conf"]))
    for path in _apt_files(apt_dir, "sources.list.d", "sources.list", (".list", ".sources")):
        try:
            with open(path, errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        if path.endswith(".sources"):
            pairs = re.findall(r"(?im)^([A-Za-z-]+):[ \t]*(\S+)", text)
        else:
            pairs = [
                tuple(o.split("=", 1))
                for line in text.splitlines()
                if not line.lstrip().startswith("#")
                for options in re.findall(r"^\s*deb(?:-src)?\s+\[([^\]]*)\]", line)
                for o in options.split()
                if "=" in o
            ]
        for key, value in pairs:
            if key.lower() in APT_INSECURE_SOURCE and value.lower() in APT_TRUE:
                found.add(f"{path}: {key.lower()}")
    return sorted(found)


def audit(config_dirs, owned, claimed, files=frozenset()):
    """Every kind above; CLAIMED the directory prefixes and FILES the files a component
    record claims (record_claims), none of them an item."""
    return {
        "unowned_config": unowned_config(config_dirs, owned, claimed),
        "unit_overrides": unit_overrides(owned),
        "prompt_copies": prompt_copies(),
        "changed_conffiles": unclaimed(changed_conffiles(), files),
        "removed_packages": removed_packages(),
        "orphan_modules": orphan_modules(owned),
        "apt_insecure": apt_insecure(),
        "dnf_insecure": dnf_insecure(),
    }


def settings_lines(paths):
    """{path: its lines that are neither blank nor a comment} of PATHS, for a person to
    read: dpkg keeps no copy of what it shipped to compare with. A file hidden() keeps
    from a person (not everyone's to read, or binary) is named, with why, and never shown."""
    out = {}
    for path in paths:
        why = hidden(path)
        if why:
            out[path] = [f"({why}: never shown)"]
            continue
        try:
            with open(path, errors="replace") as f:
                lines = [ln.rstrip() for ln in f.read(1 << 20).splitlines()]
        except OSError as e:
            out[path] = [f"(unreadable: {e.strerror})"]
            continue
        out[path] = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith(("#", ";"))][:DIFF_LINES]
    return out


# --- PAM ------------------------------------------------------------------------------
# pam-auth-update writes every /etc/pam.d/common-<type> from the profiles it records
# (debconf libpam-runtime/profiles), and keeps what it wrote in /var/lib/pam/<type>. A
# hand edit of a common-* file, or a record that differs from it, is undone or redone by
# its next run, whoever runs it: break_glass's run once put pam_systemd back on
# every compute node, where an old hand edit had commented it out while the record still
# named it, and SSH logins left their jobs' cgroups.
PAM_TYPES = ("auth", "account", "password", "session", "session-noninteractive")
_CONTROL = re.compile(r"^(\[[^\]]*\]|\S+)\s+")


def _module_line(line, typed):
    """LINE's module and arguments, whitespace collapsed (the control field differs
    between the saved state and the file: pam-auth-update turns "end" into jumps)."""
    words = line.strip()
    if typed:
        words = words.split(None, 1)[1] if len(words.split(None, 1)) > 1 else ""
    words = _CONTROL.sub("", words, count=1)
    return " ".join(words.split())


def pam_saved(text):
    """{profile: [module lines]} of a /var/lib/pam/<type> file's TEXT."""
    saved, current = {}, None
    for line in text.splitlines():
        if line.startswith("Module: "):
            current = line[len("Module: ") :].strip()
            saved.setdefault(current, [])
        elif line.strip() and current:
            saved[current].append(_module_line(line, typed=False))
    return saved


def pam_active(text):
    """The module lines of a common-* file's TEXT between pam-auth-update's markers that
    are not comments."""
    lines, inside = set(), False
    for line in text.splitlines():
        if line.startswith("# here are the per-package modules"):
            inside = True
        elif line.startswith("# end of pam-auth-update config"):
            inside = False
        elif inside and line.strip() and not line.lstrip().startswith("#"):
            lines.add(_module_line(line, typed=True))
    return lines


def pam_recorded(text):
    """The profiles `debconf-show libpam-runtime` TEXT records (a seen question is
    marked "* "), or None when it names none (no record to compare)."""
    for line in (text or "").splitlines():
        line = line.strip().lstrip("*").strip()
        if line.startswith("libpam-runtime/profiles:"):
            return {p.strip() for p in line.split(":", 1)[1].split(",") if p.strip()}
    return None


def pam_drift(pam_dir="/etc/pam.d", state_dir="/var/lib/pam", recorded=None, adopts=None):
    """What pam-auth-update's next run would change, or should not have: for each type,
    a saved profile's line that is not active in the common-* file (edited by hand); the
    profiles RECORDED (pam_recorded) that differ from those it last wrote; and on a host
    whose sshd adopts logins into Slurm jobs (ADOPTS, default: /etc/pam.d/sshd names
    pam_slurm_adopt) pam_systemd on or recorded."""
    found, written = [], set()
    for kind in PAM_TYPES:
        path = os.path.join(pam_dir, f"common-{kind}")
        try:
            with open(os.path.join(state_dir, kind)) as f:
                saved = pam_saved(f.read())
            with open(path) as f:
                active = pam_active(f.read())
        except OSError:
            continue
        written |= set(saved) - {"null"}
        for profile, lines in sorted(saved.items()):
            for line in lines:
                if line not in active:
                    found.append(f"{path}: {profile} line not active: {line}")
    if recorded is not None and written:
        for profile in sorted(recorded - written):
            found.append(f"pam-auth-update records {profile}, which its files lack")
        for profile in sorted(written - recorded):
            found.append(f"pam-auth-update wrote {profile}, which it no longer records")
    if adopts is None:
        adopts = text_matches(os.path.join(pam_dir, "sshd"), r"(?m)^[^#\n]*pam_slurm_adopt\.so")
    if adopts:
        session = os.path.join(pam_dir, "common-session")
        if text_matches(session, r"(?m)^[^#\n]*pam_systemd\.so"):
            found.append(f"{session}: pam_systemd on where sshd adopts logins into Slurm jobs")
        if recorded and "systemd" in recorded:
            found.append("pam-auth-update records systemd where sshd adopts logins into Slurm jobs")
    return found


# --- apt ------------------------------------------------------------------------------
def _apt_blocks(text):
    block = {}
    for line in text.splitlines():
        if not line.strip():
            if block:
                yield block
            block = {}
            continue
        key, _, value = line.partition(": ")
        block[key] = value.strip()
    if block:
        yield block


def hand_apt(paths, since, tools):
    """The apt runs in the history files PATHS (/var/log/apt/history.log and its rotated
    copies) since SINCE ("YYYY-MM-DD"), as "DATE TIME BY: COMMAND", whose command line no
    pattern of TOOLS (regexes: unattended-upgrades, Ansible's apt module, deepops'
    scripts) matches: a person's `apt install` on the host, which no role declares."""
    tools = [re.compile(t) for t in tools]
    found = set()
    for path in paths:
        try:
            opener = gzip.open if path.endswith(".gz") else open
            with opener(path, "rt", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for block in _apt_blocks(text):
            when, command = block.get("Start-Date", ""), block.get("Commandline", "")
            if not command or when[:10] < since or any(t.search(command) for t in tools):
                continue
            by = block.get("Requested-By", "root").split(" (")[0]
            found.add(f"{' '.join(when.split())} {by}: {command}")
    return sorted(found)


# --- dnf ------------------------------------------------------------------------------
# dnf's main configuration, its history database, and where it reads repositories when
# the configuration names none (dnf config-manager --dump, dnf 4.14 on Rocky Linux 9).
DNF_CONF = "/etc/dnf/dnf.conf"
DNF_HISTORY = "/var/lib/dnf/history.sqlite"
DNF_REPOSDIR = ("/etc/yum.repos.d", "/etc/yum/repos.d", "/etc/distro.repos.d")
# dnf's true for a boolean option ("1, 0, True, False, yes, no", dnf.conf(5); libdnf also
# reads on and off).
DNF_TRUE = ("1", "yes", "true", "on")


def _dnf_bool(value):
    return str(value).strip().lower() in DNF_TRUE


def _ini(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path)
    except configparser.Error:
        return None
    return parser


def dnf_insecure(conf=DNF_CONF):
    """The enabled repositories dnf takes unsigned packages from, as "FILE: [REPO]
    gpgcheck off": neither its packages' signatures are checked (gpgcheck) nor its
    metadata's (repo_gpgcheck; the signed metadata holds each package's checksum, which
    dnf verifies: how a vendor publishes whose packages carry no signature). Each is the
    repository's, else dnf.conf's own, and "The default is False" (dnf.conf(5)); enabled
    "The default is True". The repositories of dnf.conf and of each .repo file under its
    reposdir. [] where there is no dnf."""
    main = _ini(conf) if os.path.isfile(conf) else None
    if main is None:
        return []
    default = {key: main.get("main", key, fallback="0") for key in ("gpgcheck", "repo_gpgcheck")}
    reposdir = main.get("main", "reposdir", fallback=None)
    dirs = [d.strip() for d in re.split(r"[,\s]+", reposdir) if d.strip()] if reposdir else DNF_REPOSDIR
    files = [(conf, main)]
    for directory in dirs:
        for path in sorted(glob.glob(os.path.join(directory, "*.repo"))):
            parser = _ini(path)
            if parser is not None:
                files.append((path, parser))
    found = []
    for path, parser in files:
        for repo in parser.sections():
            if repo == "main" or not _dnf_bool(parser.get(repo, "enabled", fallback="1")):
                continue
            if not any(_dnf_bool(parser.get(repo, key, fallback=unset)) for key, unset in default.items()):
                found.append(f"{path}: [{repo}] gpgcheck off")
    return found


def hand_dnf(path, since, tools, mark, history=None):
    """The dnf runs its history database PATH holds since SINCE ("YYYY-MM-DD", the host's
    calendar), as "DATE TIME BY: COMMAND", that a person typed. dnf's command line keeps
    each run's arguments; the dnf API (Ansible's dnf module, dnf-automatic) keeps none,
    so a run without one is a tool's. So is one whose comment starts with MARK= (dnf
    --comment, deepops' own: roles/deepops_paths deepops_package_mark; none: no run is
    told by its comment) or whose command
    line a pattern of TOOLS matches. BY is the run's login user (its user_id, the audit
    login UID dnf records), "(no login)" for a run outside a login session. HISTORY:
    the rows (dt_begin, user_id, cmdline, comment), in tests. [] where there is none."""
    if history is None:
        if not os.path.isfile(path):
            return []
        try:
            with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
                history = db.execute("SELECT dt_begin, user_id, cmdline, comment FROM trans").fetchall()
        except sqlite3.Error:
            return []
    tools = [re.compile(t) for t in tools]
    found = set()
    for begin, uid, command, comment in history:
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(begin or 0))
        command = (command or "").strip()
        if (not command or when[:10] < since or (mark and (comment or "").startswith(f"{mark}="))
                or any(t.search(command) for t in tools)):  # fmt: skip
            continue
        found.add(f"{when} {_login(uid)}: dnf {command}")
    return sorted(found)


def _login(uid):
    """The login of UID, its number when no account has it; "(no login)" for the audit
    login UID of a process outside any login session (-1, as 4294967295 unsigned)."""
    if uid is None or uid < 0 or uid == 0xFFFFFFFF:
        return "(no login)"
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


# --- authselect (the RHEL family's PAM writer) ----------------------------------------
# The stack sshd and crond include: the account and session lines pam_slurm_adopt names
# (https://slurm.schedmd.com/pam_slurm_adopt.html), which roles/slurm takes out of it
# through authselect's profile (roles/pam_profile) where sshd adopts logins into jobs.
AUTHSELECT_ADOPT_CONFLICTS = (("session", "pam_systemd.so"), ("account", "pam_localuser.so"))
# How long `authselect check` may take: it reads a dozen files.
AUTHSELECT_TIMEOUT = 60


def authselect_drift(pam_dir="/etc/pam.d", adopts=None, check_lines=None):
    """What authselect would rewrite, or should not be on: each file `authselect check`
    finds edited outside it ("[error] [FILE] has unexpected content!"), and on a host
    whose sshd adopts logins into Slurm jobs (ADOPTS, default: /etc/pam.d/sshd names
    pam_slurm_adopt) a line of password-auth pam_slurm_adopt conflicts with.
    CHECK_LINES: the check's output, in tests. [] where authselect is not."""
    if check_lines is None:
        try:
            done = subprocess.run(
                ["authselect", "check"],
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
                timeout=AUTHSELECT_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        check_lines = (done.stdout + done.stderr).splitlines()
    found = [
        f"authselect: {line[len('[error] ') :].strip()}"
        for line in check_lines
        if line.startswith("[error] ")
    ]
    if adopts is None:
        adopts = text_matches(os.path.join(pam_dir, "sshd"), r"(?m)^[^#\n]*pam_slurm_adopt\.so")
    if adopts:
        stack = os.path.join(pam_dir, "password-auth")
        for kind, name in AUTHSELECT_ADOPT_CONFLICTS:
            if text_matches(stack, rf"(?m)^\s*-?{kind}\s+\S+\s+{re.escape(name)}"):
                found.append(f"{stack}: {name} in {kind} where sshd adopts logins into Slurm jobs")
    return found
