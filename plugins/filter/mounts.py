"""Mounts: the mount point a path lives on, and the entries of an fstab.

"/var/spool/slurmd-private" | mount_point(ansible_facts.mount_points)  -> "/" (or "/var" ...)
fstab_text | fstab_entries   -> [{src, path, fstype, opts, dump, passno}, ...]
projects | project_filesystems(ansible_facts.mount_points) -> each with its "filesystem"
declared | mount_options_pending(ansible_facts.mount_points) -> mount points still without
    an option the kernel takes only when it mounts (an XFS quota)
entries | mount_atime(policy, declared) -> {mount point: options} with only the
    access-time option of each entry's options set to the policy's
fstype | network_fstype -> whether another host serves it, or many share it
fstype | parallel_fstype -> whether many hosts share it and none of them serves it
    (plugins/module_utils/fstypes.py, the one list, which cluster_tools ships too)
nfs_mounts | nfs_mounts_of(host, required=true) -> the entries HOST mounts: never one it
    serves itself; with required, those no node may work without
"served" | fstype_patterns -> the served kinds and every FUSE type, as regular
    expressions (node_exporter_fs_types_exclude)

The deepest mount at or above the path, by whole path components: /var/tmpfoo is
not under /var/tmp. The path need not exist yet. Tools that check a filesystem by
its mount point (NHC's check_fs_free, df's mount column) need this one: given any
other directory, NHC's check matches nothing and passes.

MOUNTS is always ansible_facts.mount_points, the kernel's mounts by mount point that
roles/facts tasks_from: mounts reads (ansible.builtin.mount_facts). Ansible's own
ansible_facts.mounts leaves out every filesystem whose source is no device path (a tmpfs
or overlay root, IBM Storage Scale's), so a list of it is refused.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from fstypes import FUSE_PATTERN, NETWORK_FSTYPES, SERVED_FSTYPES, network_fstype, parallel_fstype  # noqa: E402,F401


def _parts(path):
    return [p for p in str(path).split("/") if p]


def _points(mounts):
    """MOUNTS, the mount_points mapping ({mount point: entry}); a list is refused."""
    if not isinstance(mounts, dict):
        raise ValueError(
            "give the kernel's mounts, ansible_facts.mount_points (roles/facts tasks_from: mounts): "
            "ansible_facts.mounts leaves out tmpfs, overlay and Storage Scale filesystems"
        )
    return mounts


def mount_point(path, mounts):
    if not str(path).startswith("/"):
        raise ValueError(f"{path!r} is not an absolute path")
    want = _parts(path)
    best = None
    for mount in _points(mounts):
        parts = _parts(mount)
        if want[: len(parts)] == parts and (best is None or len(parts) > len(_parts(best))):
            best = mount
    if best is None:
        raise ValueError(f"no mount holds {path!r} (is / among the mounts?)")
    return best


def project_filesystems(projects, mounts):
    """PROJECTS ({path: settings}) with each one's "filesystem": the mount point its
    path lives on, which project quotas are set on (cluster_tools.disk_quota)."""
    return {
        path: {**(settings or {}), "filesystem": mount_point(path, mounts)}
        for path, settings in (projects or {}).items()
    }


def fstab_entries(text):
    """The entries of fstab(5) TEXT in order, comments and blank lines skipped; dump and
    passno default to 0 as mount(8) reads them. Octal escapes (\\040 for a space) are
    kept as written, so an entry is written back exactly. A comment is a line whose first
    character that is not a blank is '#' (fstab(5): "Lines starting with '#' are
    comments"); a '#' inside a field is data (its own example: sshfs#example.com), and
    cutting there wrote truncated options back. A line libmount cannot parse (more than
    six fields, as a trailing "# note" makes, or a dump or passno that is no number) is
    one it ignores ("parse error at line N -- ignored", findmnt --tab-file, util-linux
    2.39): skipped here too, never read as another entry."""
    entries = []
    for line in str(text).splitlines():
        fields = [] if line.lstrip().startswith("#") else line.split()
        if len(fields) < 3 or len(fields) > 6 or not all(f.isdigit() for f in fields[4:6]):
            continue
        fields += ["defaults", "0", "0"][len(fields) - 3 :]
        src, path, fstype, opts, dump, passno = fields[:6]
        entries.append(
            {
                "src": src,
                "path": path,
                "fstype": fstype,
                "opts": opts,
                "dump": dump,
                "passno": passno,
                # Another host serves it: its options are the mounting role's (nfs_client).
                "network": network_fstype(fstype),
            }  # fmt: skip
        )
    return entries


# Options XFS reads only when it mounts: a remount with them returns success and leaves
# them off, so a remount alone never shows they are missing. Each as the kernel lists it.
MOUNT_TIME_ONLY = {
    "xfs": {
        "usrquota": "usrquota", "uquota": "usrquota", "quota": "usrquota", "uqnoenforce": "usrquota",
        "grpquota": "grpquota", "gquota": "grpquota", "gqnoenforce": "grpquota",
        "prjquota": "prjquota", "pquota": "prjquota", "pqnoenforce": "prjquota",
    },
}  # fmt: skip


def mount_options_pending(declared, mounts):
    """The mount points of DECLARED ({mount point: options}) whose mounted filesystem
    lacks an option of MOUNT_TIME_ONLY that the declaration names: they take it only at
    the next mount (a reboot)."""
    live = _points(mounts)
    pending = []
    for path, options in sorted((declared or {}).items()):
        entry = live.get(path)
        if entry is None:
            continue
        only = MOUNT_TIME_ONLY.get(entry.get("fstype"), {})
        want = {only[o] for o in str(options).split(",") if o in only}
        have = set(str(entry.get("options", "")).split(","))
        if want - have:
            pending.append(path)
    return pending


# How long systemd waits for an fstab mount (systemd.mount(5): x-systemd.mount-timeout=,
# else DefaultTimeoutStartSec, 90 s). "The first time quota accounting is turned on (at
# mount time), XFS does an automatic quotacheck internally" (xfs_quota(8)), as long as
# the filesystem has files to count: the boot gave up on such a mount at 90 s and left
# the unit failed while the kernel went on mounting it.
MOUNT_TIMEOUT = "x-systemd.mount-timeout="


def mount_quota_timeout(declared, entries):
    """DECLARED ({mount point: options}) with x-systemd.mount-timeout=infinity on each
    XFS entry (ENTRIES, fstab_entries) whose options turn a quota on (MOUNT_TIME_ONLY),
    so the boot waits for the quotacheck its mount runs. A timeout given is kept."""
    fstypes = {e["path"]: e["fstype"] for e in entries or []}
    out = {}
    for path, options in (declared or {}).items():
        opts = str(options).split(",")
        only = MOUNT_TIME_ONLY.get(fstypes.get(path), {})
        if any(o in only for o in opts) and not any(o.startswith(MOUNT_TIMEOUT) for o in opts):
            opts.append(MOUNT_TIMEOUT + "infinity")
        out[path] = ",".join(opts)
    return out


# The access-time options of mount(8): one decides, and a policy sets only it.
ATIME = ("atime", "noatime", "relatime", "norelatime", "strictatime", "nostrictatime")
ATIME_MODES = ("noatime", "relatime", "strictatime")


def mount_atime(entries, policy, declared=None):
    """{mount point: options} for each entry (fstab_entries) POLICY ({mount point:
    noatime|relatime|strictatime}) names: the entry's own options with its access-time
    option replaced, or added, and the rest (errors=, quotas, a filesystem's own) kept.
    A mount point DECLARED in full (host_baseline_mount_options) is left to that."""
    bad = {p: m for p, m in (policy or {}).items() if m not in ATIME_MODES}
    if bad:
        raise ValueError(f"access-time modes are {', '.join(ATIME_MODES)}: {bad}")
    out = {}
    for entry in entries or []:
        mode = (policy or {}).get(entry["path"])
        if mode is None or entry["path"] in (declared or {}) or entry.get("network"):
            continue
        opts = [o for o in str(entry["opts"]).split(",") if o and o not in ATIME]
        out[entry["path"]] = ",".join([*(opts or ["defaults"]), mode])
    return out


def nfs_mounts_of(mounts, host, required=False):
    """The entries of MOUNTS (nfs_mounts) HOST mounts: those another host serves, so one
    list does for a whole cluster whose servers mount each other's exports. With REQUIRED,
    those a node may not take jobs without (an entry's `required`, true unless it says
    false: a share a few people use must not take every node away with its server)."""
    out = []
    for entry in mounts or []:
        needed = entry.get("required", True)
        if not isinstance(needed, bool):
            raise ValueError(
                f"nfs_mounts {entry.get('mountpoint')}: required is true or false, not {needed!r}"
            )
        if entry["server"] != host and (needed or not required):
            out.append(entry)
    return out


def fstype_patterns(kind):
    """The filesystem types of KIND as regular expressions, each matched whole, with
    every FUSE type: "served" (another host serves it, fstypes.SERVED_FSTYPES), what
    node_exporter leaves out of its filesystem collector (node_exporter_fs_types_exclude);
    "network" (no host's own, fstypes.NETWORK_FSTYPES), the trees os-updates-metrics
    reports no package of (roles/os_updates) and the paths break-glass-check refuses
    under a last-resort login (roles/break_glass, roles/root_access)."""
    kinds = {"served": SERVED_FSTYPES, "network": NETWORK_FSTYPES}
    if kind not in kinds:
        raise ValueError(f"fstype_patterns knows the kinds {', '.join(kinds)}, not {kind!r}")
    return [*kinds[kind], FUSE_PATTERN]


class FilterModule:
    def filters(self):
        return {
            "mount_point": mount_point,
            "fstab_entries": fstab_entries,
            "project_filesystems": project_filesystems,
            "mount_options_pending": mount_options_pending,
            "mount_atime": mount_atime,
            "mount_quota_timeout": mount_quota_timeout,
            "network_fstype": network_fstype,
            "parallel_fstype": parallel_fstype,
            "nfs_mounts_of": nfs_mounts_of,
            "fstype_patterns": fstype_patterns,
        }
