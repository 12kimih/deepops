#!/usr/bin/python3
"""Find, and remove, what retired installs left on a host, by evidence.

A `make install`, a `pip install` or a `gem install` keeps no record a package manager
can undo, so what it put under /usr/local outlives its replacement: removal by the
names of the new packages missed whatever was named differently or deliberately
skipped (2026-11-20: Slurm's contrib commands, Perl modules, documentation and an old
pyxis plugin, besides the runtimes of interpreters gone with the previous OS).

Each rule names its evidence, never a guess from a file name alone:

    glob       paths a retired install is known to have used (trees go whole)
    packlist   Perl .packlist files: every file they list, then the list itself, and
               the perllocal.pod beside them once every module it records goes
    libtool    .la archives whose shared library is gone, with the static library
               they name (the archive is broken: libtool follows it to nothing)
    links      ELF files whose dynamic section needs a library matching `needed`
    scripts    scripts (#!) under `dirs` named one of `names` whose text matches
               `contains`
    runtime    a language runtime's tree (glob, version captured by `version`)
               whose interpreter (`interpreter`, {0} the version; a list names every
               place one may live, and any one there keeps the tree; a shell pattern
               where the interpreter's name carries more of the version than the tree's,
               as the RHEL family's perl5.32.1 for perl5/5.32) is gone, the
               files pip recorded installing from it elsewhere (dist-info/RECORD:
               its console scripts), and the scripts under `dirs` whose #! names
               that interpreter
    files      files under `dirs` whose name matches `pattern` (a regex on the
               whole name) and, with `contains`, whose text matches it: a file a tool is
               known to leave behind (an installer's temporary config, the copies
               Ansible's backup: true writes)
    kernel_trees  /lib/modules/<version> trees of kernels no package installs, never
               the running kernel's (an rc kernel's purge or a hand install left them), nor
               one whose kernel is still there to boot (in `boot`, /boot, or in the tree):
               built by hand for the next boot, it would come up without its modules
    ld_conf    files under `dirs` (ld.so.conf.d) every directory of which is gone: a
               removed install's library path (a CUDA runfile's /usr/local/cuda-X.Y); a
               directory on a filesystem fstab names and nothing mounted now is not gone
    obsolete_conffiles  the conffiles of `packages` dpkg marks obsolete (a later version
               no longer ships them; dpkg leaves them, still in the package's list) that
               hold what the package shipped and that no other package lists or ucf
               keeps: what the package's earlier version left (a changed one stays)
    unit_links an enable link (systemctl enable: a <unit>.wants, .requires or .upholds
               directory under `dirs`) to nothing, whose unit systemd itself no longer
               finds by its name (LoadState not-found): a removal that left it (a package
               removed, a role's unit deleted by hand) keeps the target pulling in a unit
               that is not there, listed failed at every boot
    prompt_copies  the copies a conffile prompt or an editor left beside a file under
               `dirs` (.dpkg-dist, .ucf-old, .rpmsave, .bak, ...; host_audit names them) that hold
               nothing the host needs (host_audit.superseded_copy): the version a package
               replaced, a package's offer beside a file that is what the package ships
               or that a role writes, or one equal to the file it sits beside. An offer
               beside a hand-changed file and a hand copy that differs stay (the audit
               and the drift check list them)

Nothing a package owns is touched, whatever a rule says, nor anything the manifest of
a staged install in `manifests` lists (roles/source_build: a build from source owns its
files that way), nor anything the component record claims. A rule with `owned: refuse`
(the site's own rules, roles/stale_files defaults) stops the run instead, before
anything is removed, naming each such path: a path the site declares for removal that a
package or a role holds is a mistake in the declaration, not a leftover. A unit
file among what goes is a service somebody installed by hand: it is stopped and disabled
first (its timer, socket or path unit before it), so no program runs on without its file
and no enable link is left to nothing, and systemd reads its units again afterwards.
A shared library (or a tree holding one) or a linker path file among what goes is
followed by ldconfig, so the linker cache names no file that is gone.
With report, files under
`report` that no package owns and no rule matched are listed too (counted per
directory), for a person to judge.

With audit, the report also lists what changes how the host behaves without a
package's or a rule's say, again only for a person to judge (nothing is removed;
module_utils/host_audit, the one audit core, also run daily by roles/host_drift):

    unowned_config     files in `config_dirs` that no package owns, no rule matched
                       and no component record claims; "(deepops)" marks one named
                       deepops-* or whose text names deepops or its role (roles/x)
    unit_overrides     unit files and drop-ins under /etc/systemd/system no package
                       owns (enable links and snapd's generated units left out),
                       marked "(deepops)" like unowned_config
    prompt_copies      copies conffile prompts and editors leave beside a file under
                       /etc (.dpkg-old, .dpkg-dist, .ucf-dist, .rpmnew, .bak, ...): a
                       -dist or .rpmnew one is the package's newer version that was never
                       merged
    changed_conffiles  a package's configuration files changed from what it ships
    removed_packages   packages removed without purging, whose files stay (dpkg rc)
    orphan_modules     /lib/modules trees no installed package owns, other than the
                       running kernel's
    apt_insecure       apt settings that accept unsigned sources (FILE: OPTION)
    dnf_insecure       dnf repositories that accept unsigned packages (FILE: [REPO]
                       gpgcheck off)

With copy_diffs, each path the rules match is shown against the file it is a copy of
(copy_diffs: a .bak, a dated copy beside a managed file), for a person to read before
the site declares it for removal; never a file that may hold a secret.
"""

import fnmatch
import glob
import functools
import hashlib
import os
import re
import shutil
import struct

from ansible.module_utils import deepops_command, deepops_diff
from ansible.module_utils import fstypes, package_files, path_placement
from ansible.module_utils.package_files import FS, canonical, owned_paths, shipped_checksums, staged_paths
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.host_audit import (
    audit,
    changed_conffiles,
    copy_diffs,
    prompt_copies,
    record_claims,
    settings_lines,
    superseded_copy,
    text_matches,
    unclaimed,
    walk,
)

DOCUMENTATION = r"""
module: stale_files
short_description: Find and remove the leftovers of retired installs, by evidence
options:
  rules: {type: list, elements: dict, required: true}
  state: {type: str, choices: [absent, report], default: absent}
  report: {type: list, elements: path, default: []}
  ignore:
    type: list
    elements: path
    default: []
    description: What deepops itself installs there; never removed (nor anything above it), never counted.
  records:
    type: path
    description: The component record (roles/component_record); what it claims (file, edit and dir items) is deepops' own, like ignore.
  audit: {type: bool, default: false}
  copy_diffs:
    type: bool
    default: false
    description: Each matched copy against the file it shadows (copy_diffs()), read-only.
  conffiles:
    type: bool
    default: false
    description: What each package's configuration file changed by no role sets (host_audit.settings_lines), read-only.
  diff_skip: {type: list, elements: str, default: [], description: Shell patterns never diffed.}
  config_dirs: {type: list, elements: path, default: []}
  manifests: {type: path, description: The directory of staged_install manifests (*.json).}
"""


def owned_below(path, owned):
    """Whether OWNED (canonical paths) holds PATH or anything under it."""
    path = canonical(path).rstrip("/")
    prefix = path + "/"
    return path in owned or any(p.startswith(prefix) for p in owned)


# --- evidence -------------------------------------------------------------------------
def elf_needed(path):
    """The DT_NEEDED names of an ELF file, or None for anything else."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head[:4] != b"\x7fELF":
                return None
            is64, little = head[4] == 2, head[5] == 1
            end = "<" if little else ">"
            if is64:
                shoff, shentsize, shnum = (
                    struct.unpack(end + "Q", head[40:48])[0],
                    *struct.unpack(end + "HH", head[58:62]),
                )
            else:
                shoff, shentsize, shnum = (
                    struct.unpack(end + "I", head[32:36])[0],
                    *struct.unpack(end + "HH", head[46:50]),
                )
            sections = []
            for i in range(shnum):
                f.seek(shoff + i * shentsize)
                raw = f.read(shentsize)
                if is64:
                    _, stype, _, _, off, size, link, _, _, entsize = struct.unpack(
                        end + "IIQQQQIIQQ", raw[:64]
                    )
                else:
                    _, stype, _, _, off, size, link, _, _, entsize = struct.unpack(
                        end + "IIIIIIIIII", raw[:40]
                    )
                sections.append((stype, off, size, link, entsize))
            names = []
            for stype, off, size, link, entsize in sections:
                if stype != 6 or not entsize:  # SHT_DYNAMIC
                    continue
                _, stroff, strsize, _, _ = sections[link]
                f.seek(stroff)
                strtab = f.read(strsize)
                f.seek(off)
                dyn = f.read(size)
                fmt = end + ("qQ" if is64 else "iI")
                for j in range(0, len(dyn) - entsize + 1, entsize):
                    tag, val = struct.unpack(fmt, dyn[j : j + struct.calcsize(fmt)])
                    if tag == 0:
                        break
                    if tag == 1:  # DT_NEEDED
                        names.append(strtab[val : strtab.index(b"\0", val)].decode(errors="replace"))
            return names
    except (OSError, struct.error, IndexError, ValueError):
        return None


def record_outside(tree):
    """What TREE's packages installed outside it, by their RECORD files (entry scripts)."""
    out = set()
    for record in glob.glob(os.path.join(tree, "**", "*.dist-info", "RECORD"), recursive=True):
        site = os.path.dirname(os.path.dirname(record))
        with open(record, **FS) as f:
            for line in f:
                listed = os.path.normpath(os.path.join(site, line.split(",")[0]))
                if not listed.startswith(tree.rstrip("/") + "/"):
                    out.add(listed)
    return out


def shebang(path):
    try:
        with open(path, "rb") as f:
            first = f.readline(256)
    except OSError:
        return None
    if not first.startswith(b"#!"):
        return None
    words = first[2:].decode(errors="replace").split()
    if words and os.path.basename(words[0]) == "env" and len(words) > 1:
        return words[1]
    return words[0] if words else None


@functools.lru_cache(maxsize=1)
def _look():
    return path_placement.Look(path_placement.network_types(fstypes.SHARED_PROMQL))


def silent(path):
    """Whether PATH leads to a share whose file server gives no answer (the software tree's):
    a look at it would not return, and what is not seen there is not gone."""
    return bool(_look().silent(path))


def interpreter_present(place):
    """Whether an interpreter is at PLACE, a path or a shell pattern of one; so where only a
    share that does not answer could say."""
    if silent(re.split(r"[*?[]", place, maxsplit=1)[0]):
        return True
    return any(silent(p) or os.path.exists(p) for p in glob.glob(place))


def files_in(dirs):
    """Each file below DIRS, and each link to one or to nothing; none that leads to a share
    that does not answer."""
    for top in dirs:
        for root, names in () if silent(top) else walk(top):
            for name in names:
                path = os.path.join(root, name)
                if not silent(path) if os.path.islink(path) else os.path.isfile(path):
                    yield path


def bootable(version, tree, boot="/boot"):
    """Whether a kernel image of VERSION is in BOOT or in its module TREE."""
    places = [os.path.join(boot, f"{name}-{version}") for name in ("vmlinuz", "vmlinux")]
    return any(os.path.exists(p) for p in (*places, os.path.join(tree, "vmlinuz")))


def unmounted(path, fstab="/etc/fstab"):
    """Whether PATH lies on a filesystem FSTAB names that is not mounted now (its server
    down, a boot still going): what is not seen there is not gone."""
    try:
        with open(fstab, **FS) as f:
            entries = [line.split() for line in f if not line.lstrip().startswith("#")]
    except OSError:
        return False
    points = [e[1] for e in entries if len(e) > 2 and e[1].startswith("/") and e[1] != "/"]
    mounted = {point for point, _ in _look().table}  # ismount() asks the point itself
    return any(
        (path == p or path.startswith(p.rstrip("/") + "/")) and (p.rstrip("/") not in mounted) for p in points
    )


# The lists each rule type needs: an empty one (a name list computed from packages not
# built yet) would make the rule match nothing, silently.
REQUIRED_LISTS = {
    "glob": ("globs",),
    "packlist": ("globs",),
    "libtool": ("globs",),
    "links": ("dirs",),
    "scripts": ("dirs", "names"),
    "files": ("dirs",),
    "prompt_copies": ("dirs",),
    "unit_links": ("dirs",),
    "obsolete_conffiles": ("packages",),
}

# The directories of a unit's enable links (systemd.unit(5): .wants/, .requires/, .upholds/).
DEPENDENCY_DIRS = (".wants", ".requires", ".upholds")


def unit_load_state(module, name):
    """systemd's LoadState of the unit NAME ("" where systemctl cannot say, as in a
    container without systemd: then nothing is taken)."""
    rc, out, _ = deepops_command.run(
        module, ["systemctl", "show", "--property=LoadState", "--value", "--", name]
    )
    return out.strip() if rc == 0 else ""


def obsolete_conffiles(packages):
    """The conffiles of PACKAGES dpkg marks obsolete, each still as its package shipped it,
    named by no other package's list and not kept through ucf: what an earlier version of
    the package left behind, which its own version no longer reads."""
    marked = package_files.obsolete_conffiles(packages)
    others, ucf = package_files.listed_by(marked), package_files.ucf_paths()
    found = []
    for path, (package, md5) in sorted(marked.items()):
        if (
            path in ucf
            or others.get(path, set()) - {package}
            or os.path.islink(path)
            or not os.path.isfile(path)
        ):
            continue
        with open(path, "rb") as f:
            if hashlib.md5(f.read(), usedforsecurity=False).hexdigest() == md5:
                found.append(path)
    return found


def match_rule(rule, claimed=frozenset(), unit_state=lambda name: ""):
    """The paths RULE matches; UNIT_STATE(name) is systemd's LoadState of a unit (unit_links)."""
    kind = rule["type"]
    empty = [key for key in REQUIRED_LISTS.get(kind, ()) if not rule[key]]
    if empty:
        raise ValueError(f"empty {', '.join(empty)}: the rule would match nothing")
    found = []
    if kind == "glob":
        for pattern in rule["globs"]:
            found += glob.glob(pattern)
    elif kind == "packlist":
        modules = {}
        for pattern in rule["globs"]:
            for packlist in glob.glob(pattern):
                with open(packlist, **FS) as listing:
                    found += [
                        line.split()[0]
                        for line in listing
                        if line.strip() and os.path.lexists(line.split()[0])
                    ]
                found.append(packlist)
                # <perl dir>/auto/<Module path>/.packlist
                tree, _, module = os.path.dirname(packlist).partition("/auto/")
                modules.setdefault(tree, set()).add(module.replace("/", "::"))
        for tree, gone in modules.items():
            pod = os.path.join(tree, "perllocal.pod")
            if os.path.isfile(pod):
                with open(pod, errors="replace") as f:
                    recorded = set(re.findall(r"^=head2 .*?L<([^|>]+)\|", f.read(), re.M))
                if recorded and recorded <= gone:
                    found.append(pod)
    elif kind == "libtool":
        for pattern in rule["globs"]:
            for archive in glob.glob(pattern):
                with open(archive, **FS) as f:
                    fields = dict(re.findall(r"^(\w+)='([^']*)'", f.read(), re.M))
                lib = os.path.dirname(archive)
                if fields.get("dlname") and not os.path.lexists(os.path.join(lib, fields["dlname"])):
                    found.append(archive)
                    if fields.get("old_library") and os.path.lexists(
                        os.path.join(lib, fields["old_library"])
                    ):
                        found.append(os.path.join(lib, fields["old_library"]))
    elif kind == "links":
        needed = re.compile(rule["needed"])
        for path in files_in(rule["dirs"]):
            names = None if os.path.islink(path) else elf_needed(path)
            if names and any(needed.search(n) for n in names):
                found.append(path)
    elif kind == "scripts":
        names = set(rule["names"])
        for path in files_in(rule["dirs"]):
            if os.path.basename(path) in names and shebang(path) and text_matches(path, rule["contains"]):
                found.append(path)
    elif kind == "runtime":
        version = re.compile(rule["version"])
        # Every place an interpreter of the version may live: a tree is live while any
        # one is there (a `make altinstall` Python in /usr/local/bin keeps
        # /usr/local/lib/python3.X, whatever the OS's /usr/bin holds).
        places = rule["interpreter"]
        places = [places] if isinstance(places, str) else list(places)
        if not places:
            raise ValueError("empty interpreter: every tree would read as dead")
        trees = {}  # tree -> the paths its interpreter may have
        for tree in glob.glob(rule["glob"]):
            m = version.search(tree)
            if m:
                trees[tree] = [place.format(m.group(1)) for place in places]
        # What a living interpreter's packages installed (pip under the new Python put a
        # working script under the old name) is never a dead tree's leftover.
        living = set()
        for tree, interpreters in trees.items():
            if any(interpreter_present(i) for i in interpreters):
                living.update(record_outside(tree))
        for tree, interpreters in trees.items():
            if any(interpreter_present(i) for i in interpreters):
                continue
            found.append(tree)
            found += [p for p in record_outside(tree) if p not in living and os.path.lexists(p)]
            names = set(interpreters) | {os.path.basename(i) for i in interpreters}
            for path in files_in(rule.get("dirs", [])):
                said = shebang(path)
                if said and any(fnmatch.fnmatchcase(said, name) for name in names):
                    found.append(path)
    elif kind == "files":
        pattern = re.compile(rule["pattern"])
        for path in files_in(rule["dirs"]):
            if pattern.fullmatch(os.path.basename(path)) and (
                "contains" not in rule or text_matches(path, rule["contains"])
            ):
                found.append(path)
    elif kind == "kernel_trees":
        running = os.uname().release
        for top in rule.get("dirs", ["/lib/modules"]):
            if os.path.isdir(top):
                found += [
                    os.path.join(top, v)
                    for v in os.listdir(top)
                    if v != running and not bootable(v, os.path.join(top, v), rule.get("boot", "/boot"))
                ]
    elif kind == "ld_conf":
        for path in files_in(rule["dirs"]):
            if not path.endswith(".conf") or os.path.islink(path):
                continue
            with open(path, **FS) as f:
                dirs = [ln.split("#")[0].strip() for ln in f]
            dirs = [d for d in dirs if d and not d.startswith("include")]
            fstab = rule.get("fstab", "/etc/fstab")
            if dirs and not any(silent(d) or os.path.isdir(d) or unmounted(d, fstab) for d in dirs):
                found.append(path)
    elif kind == "obsolete_conffiles":
        found += obsolete_conffiles(rule["packages"])
    elif kind == "unit_links":
        for top in rule["dirs"]:
            for wants in sorted(glob.glob(os.path.join(top, "*"))):
                if not wants.endswith(DEPENDENCY_DIRS) or os.path.islink(wants) or not os.path.isdir(wants):
                    continue
                for name in sorted(os.listdir(wants)):
                    link = os.path.join(wants, name)
                    # A link to something there is a unit file; one to nothing may still
                    # name a unit found elsewhere by its name, which stays.
                    if (
                        os.path.islink(link)
                        and not silent(link)
                        and not os.path.exists(link)
                        and unit_state(name) == "not-found"
                    ):
                        found.append(link)
    elif kind == "prompt_copies":
        shipped = shipped_checksums()
        for top in rule["dirs"]:
            found += [path for path in prompt_copies(top) if superseded_copy(path, shipped, claimed)]
    else:
        raise ValueError(f"unknown rule type {kind!r}")
    return sorted(set(found))


def prune_within(rule):
    """The directories a rule's removals may empty out below: a Perl tree's
    auto/<Module> directories (packlist). No other rule prunes: a directory it
    empties may be one the system made (/usr/local/src), and stays."""
    if rule["type"] != "packlist":
        return ()
    return tuple(
        sorted(
            {packlist.partition("/auto/")[0] for pattern in rule["globs"] for packlist in glob.glob(pattern)}
        )
    )


def remove(path, within=()):
    """Remove a file or a whole tree, then the directories that leaves empty, but only
    strictly below one of `within`."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)
    parent = os.path.dirname(path)
    while (
        any(parent.startswith(top.rstrip("/") + "/") for top in within)
        and os.path.isdir(parent)
        and not os.listdir(parent)
    ):
        os.rmdir(parent)
        parent = os.path.dirname(parent)


# --- the linker cache -------------------------------------------------------------------
# ld.so.cache lists each shared library by path, and /usr/local/lib is on the linker's
# path (Debian's libc.conf): a removed library stays in the cache until ldconfig runs.
SHARED_LIBRARY = re.compile(r"\.so(\.\d+)*$")
LD_CONF = "/etc/ld.so.conf"


def linker_touched(paths):
    """Whether removing PATHS (files or whole trees) takes a shared library or a linker
    path file with it, so ldconfig must run after."""
    for path in paths:
        if path.startswith(LD_CONF):
            return True
        if os.path.isdir(path) and not os.path.islink(path):
            names = (name for _, _, files in os.walk(path) for name in files)
        else:
            names = [os.path.basename(path)]
        if any(SHARED_LIBRARY.search(name) for name in names):
            return True
    return False


# --- units ----------------------------------------------------------------------------
# Where systemd reads a host's unit files (systemd.unit(5)): an administrator's, and the
# packages' places, where a hand install may have put one no package owns.
UNIT_DIRS = (
    "/etc/systemd/system",
    "/usr/local/lib/systemd/system",
    "/usr/lib/systemd/system",
    "/lib/systemd/system",
)
# What starts a service goes before it, or it could start the service again in between.
STARTERS = (".socket", ".timer", ".path")
UNIT_TYPES = (*STARTERS, ".service", ".mount", ".automount", ".swap", ".target", ".slice")


def units(paths):
    """The units whose own files are among PATHS, in the order they stop. A link is an
    alias, an enablement or a mask, no unit of its own."""
    found = {
        os.path.basename(p)
        for p in paths
        if os.path.dirname(p) in UNIT_DIRS and p.endswith(UNIT_TYPES) and not os.path.islink(p)
    }
    return sorted(found, key=lambda unit: (not unit.endswith(STARTERS), unit))


def retire_units(module, names, running):
    """Stop (while systemd is RUNNING) and disable each unit; one that will not stop
    fails the run with its file still there."""
    for unit in names:
        # A template stops by its instances' pattern: the template itself never runs.
        commands = [["disable", unit]]
        if running:
            commands.insert(0, ["stop", unit.replace("@.", "@*.")])
        for command in commands:
            rc, _, err = deepops_command.run(module, ["systemctl", *command])
            if rc:
                module.fail_json(msg=f"systemctl {' '.join(command)}: {err.strip()}; nothing was removed")


# --- audit ----------------------------------------------------------------------------
# Copies a conffile prompt (dpkg, ucf), an editor or a hand edit leaves beside a file.
class RuleError(Exception):
    pass


def plan(rules, owned, ignore, refused=None, unit_state=lambda name: ""):
    """What each rule matches, split into what goes (by rule name), what stays because a
    package owns it or something under it, or because IGNORE names it or something under
    it (what deepops itself installs there), and how far up each removal prunes. A rule
    with owned: refuse that matches what stays raises RuleError, or, given REFUSED (a
    dict), adds it there by rule name (a report lists it)."""
    claimed = {canonical(p).rstrip("/") for p in ignore}
    keep = owned | claimed
    stale, kept, within = {}, [], {}
    for rule in rules:
        try:
            paths = match_rule(rule, claimed, unit_state)
        except (KeyError, ValueError, re.error) as err:
            raise RuleError(f"stale_files rule {rule.get('name', rule)}: {err}") from err
        # An obsolete conffile is still in its own package's list, the one owner the rule
        # itself vouches for (no other package lists it).
        held_by = (keep - set(paths)) | claimed if rule["type"] == "obsolete_conffiles" else keep
        mine = [p for p in paths if not owned_below(p, held_by)]
        held = [p for p in paths if p not in mine]
        if held and rule.get("owned", "keep") == "refuse" and refused is not None:
            refused[rule.get("name", rule["type"])] = held
        elif held and rule.get("owned", "keep") == "refuse":
            raise RuleError(
                f"stale_files rule {rule.get('name', rule['type'])}: a package, a build's manifest or a "
                f"component record holds {', '.join(held)}; nothing was removed"
            )
        kept += held
        if mine:
            stale[rule.get("name", rule["type"])] = mine
            for path in mine:
                within[path] = within.get(path, ()) + prune_within(rule)
    return stale, kept, within


def main():
    module = AnsibleModule(
        argument_spec={
            "rules": {"type": "list", "elements": "dict", "required": True},
            "state": {"type": "str", "choices": ["absent", "report"], "default": "absent"},
            "report": {"type": "list", "elements": "path", "default": []},
            "ignore": {"type": "list", "elements": "path", "default": []},
            "records": {"type": "path"},
            "audit": {"type": "bool", "default": False},
            "config_dirs": {"type": "list", "elements": "path", "default": []},
            "manifests": {"type": "path"},
            "copy_diffs": {"type": "bool", "default": False},
            "conffiles": {"type": "bool", "default": False},
            "diff_skip": {"type": "list", "elements": "str", "default": []},
        },
        supports_check_mode=True,
    )
    try:
        owned = {canonical(p) for p in owned_paths() | staged_paths(module.params["manifests"])}
    except OSError as err:  # package_files.Unread: nothing is known to stay, so nothing goes
        module.fail_json(msg=f"what the packages own could not be read, nothing was removed: {err}")
    claimed_files, claimed_dirs = (
        record_claims(module.params["records"]) if module.params["records"] else (set(), ())
    )
    ignore = module.params["ignore"] + sorted(claimed_files) + [d.rstrip("/") for d in claimed_dirs]
    # A report lists what a site's rule refuses; a removal stops on it.
    refused = {} if module.params["state"] == "report" else None
    try:
        stale, kept, within = plan(
            module.params["rules"], owned, ignore, refused, lambda name: unit_load_state(module, name)
        )
    except RuleError as err:
        module.fail_json(msg=str(err))
    every = sorted({p for paths in stale.values() for p in paths})
    # Read before anything goes.
    diffs = copy_diffs(every, module.params["diff_skip"]) if module.params["copy_diffs"] else {}
    removing = module.params["state"] == "absent" and every
    stopped = units(every) if removing else []
    if removing and not module.check_mode:
        running = os.path.isdir("/run/systemd/system")  # sd_booted(3)
        relink = linker_touched(every)  # read before the files go
        retire_units(module, stopped, running)
        # A tree first, so a file inside it is not removed on its own afterwards.
        for path in sorted(every, key=len):
            if os.path.lexists(path):
                remove(path, within.get(path, ()))
        if running and any(p.startswith(tuple(f"{d}/" for d in UNIT_DIRS)) for p in every):
            rc, _, err = deepops_command.run(module, ["systemctl", "daemon-reload"])
            if rc:
                module.fail_json(msg=f"systemctl daemon-reload: {err.strip()}", changed=True)
        if relink:
            rc, _, err = deepops_command.run(module, ["ldconfig"])
            if rc:
                module.fail_json(msg=f"ldconfig: {err.strip()}", changed=True)
    claimed = tuple(p.rstrip("/") + "/" for p in every) + tuple(p.rstrip("/") + "/" for p in ignore)
    ignored = set(every) | {p.rstrip("/") for p in ignore}
    unowned = {}
    if module.params["report"]:
        for path in files_in(module.params["report"]):
            if canonical(path) in owned or path in ignored or path.startswith(claimed):
                continue
            top = "/".join(path.split("/")[:5])
            unowned[top] = unowned.get(top, 0) + 1
    found = (
        audit(module.params["config_dirs"], owned | ignored, claimed, claimed_files)
        if module.params["audit"]
        else {}
    )
    changed = unclaimed(changed_conffiles(), claimed_files) if module.params["conffiles"] else []
    module.exit_json(
        changed=bool(removing),
        diff=deepops_diff.actions([f"stop and disable {u}" for u in stopped] + [f"remove {p}" for p in every])
        if removing
        else {},
        stale=stale,
        owned_kept=sorted(kept),
        refused=refused or {},
        unowned=dict(sorted(unowned.items())),
        audit=found,
        diffs=diffs,
        conffiles=settings_lines(changed),
    )


if __name__ == "__main__":
    main()
