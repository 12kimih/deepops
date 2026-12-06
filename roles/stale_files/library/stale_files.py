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
               whose interpreter (`interpreter`, {0} the version) is gone, the
               files pip recorded installing from it elsewhere (dist-info/RECORD:
               its console scripts), and the scripts under `dirs` whose #! names
               that interpreter
    files      files under `dirs` whose name matches `pattern` (a regex on the
               whole name) and, with `contains`, whose text matches it: a file a tool is
               known to leave behind (an installer's temporary config, the copies
               Ansible's backup: true writes)
    kernel_trees  /lib/modules/<version> trees of kernels no package installs, never
               the running kernel's (an rc kernel's purge or a hand install left them)
    ld_conf    files under `dirs` (ld.so.conf.d) every directory of which is gone: a
               removed install's library path (a CUDA runfile's /usr/local/cuda-X.Y)
    prompt_copies  the copies a conffile prompt or an editor left beside a file under
               `dirs` (.dpkg-dist, .ucf-old, .bak, ...; host_audit names them) that hold
               nothing the host lacks: one equal to the file it sits beside, or a
               package's offer beside a file that is already what the package ships.
               One that differs otherwise stays, for a person to read (the audit and
               the daily drift check list it)

Nothing a package owns is touched, whatever a rule says, nor anything the manifest of
a staged install in `manifests` lists (roles/source_build: a build from source owns its
files that way), nor anything the component record claims. A rule with `owned: refuse`
(the site's own rules, roles/stale_files defaults) stops the run instead, before
anything is removed, naming each such path: a path the site declares for removal that a
package or a role holds is a mistake in the declaration, not a leftover. With report, files under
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
                       /etc (.dpkg-old, .dpkg-dist, .ucf-dist, .bak, ...): a -dist one
                       is the package's newer version that was never merged
    changed_conffiles  a package's configuration files changed from what it ships
    removed_packages   packages removed without purging, whose files stay (dpkg rc)
    orphan_modules     /lib/modules trees no installed package owns, other than the
                       running kernel's
    apt_insecure       apt settings that accept unsigned sources (FILE: OPTION)

With copy_diffs, each path the rules match is shown against the file it is a copy of
(copy_diffs: a .bak, a dated copy beside a managed file), for a person to read before
the site declares it for removal; never a file that may hold a secret.
"""

import difflib
import fnmatch
import glob
import os
import re
import shutil
import stat
import struct

from ansible.module_utils import deepops_diff
from ansible.module_utils.package_files import FS, canonical, owned_paths, shipped_checksums, staged_paths
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.host_audit import (
    audit,
    prompt_copies,
    record_claims,
    shadowed,
    superseded_copy,
    text_matches,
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


def files_in(dirs):
    for top in dirs:
        for root, _, names in os.walk(top):
            for name in names:
                path = os.path.join(root, name)
                if os.path.isfile(path) or os.path.islink(path):
                    yield path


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
}


def match_rule(rule):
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
        trees = {}  # tree -> its interpreter
        for tree in glob.glob(rule["glob"]):
            m = version.search(tree)
            if m:
                trees[tree] = rule["interpreter"].format(m.group(1))
        # What a living interpreter's packages installed (pip under the new Python put a
        # working script under the old name) is never a dead tree's leftover.
        living = set()
        for tree, interpreter in trees.items():
            if os.path.exists(interpreter):
                living.update(record_outside(tree))
        for tree, interpreter in trees.items():
            if os.path.exists(interpreter):
                continue
            found.append(tree)
            found += [p for p in record_outside(tree) if p not in living and os.path.lexists(p)]
            for path in files_in(rule.get("dirs", [])):
                if shebang(path) in (interpreter, os.path.basename(interpreter)):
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
                found += [os.path.join(top, v) for v in os.listdir(top) if v != running]
    elif kind == "ld_conf":
        for path in files_in(rule["dirs"]):
            if not path.endswith(".conf") or os.path.islink(path):
                continue
            with open(path, **FS) as f:
                dirs = [ln.split("#")[0].strip() for ln in f]
            dirs = [d for d in dirs if d and not d.startswith("include")]
            if dirs and not any(os.path.isdir(d) for d in dirs):
                found.append(path)
    elif kind == "prompt_copies":
        shipped = shipped_checksums()
        for top in rule["dirs"]:
            found += [path for path in prompt_copies(top) if superseded_copy(path, shipped)]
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


# --- audit ----------------------------------------------------------------------------
# Copies a conffile prompt (dpkg, ucf), an editor or a hand edit leaves beside a file.
class RuleError(Exception):
    pass


def plan(rules, owned, ignore, refused=None):
    """What each rule matches, split into what goes (by rule name), what stays because a
    package owns it or something under it, or because IGNORE names it or something under
    it (what deepops itself installs there), and how far up each removal prunes. A rule
    with owned: refuse that matches what stays raises RuleError, or, given REFUSED (a
    dict), adds it there by rule name (a report lists it)."""
    keep = owned | {canonical(p).rstrip("/") for p in ignore}
    stale, kept, within = {}, [], {}
    for rule in rules:
        try:
            paths = match_rule(rule)
        except (KeyError, ValueError, re.error) as err:
            raise RuleError(f"stale_files rule {rule.get('name', rule)}: {err}") from err
        mine = [p for p in paths if not owned_below(p, keep)]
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


# A diff longer than this many lines is cut, the rest counted.
DIFF_LINES = 200


def copy_diffs(paths, skip=(), limit=DIFF_LINES):
    """{path: what the copy at PATH holds against the file it shadows (host_audit.shadowed)}:
    {"shadows", "diff"} (a unified diff from that file to the copy, "" when equal), or
    {"shadows", "skipped": why}. Never shown: a copy or file not readable by everyone
    (the mode of one that may hold a secret, as every role writes its secrets) or under
    one of SKIP (shell patterns), a binary file, a tree."""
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
        try:
            if any(not os.stat(p).st_mode & stat.S_IROTH for p in (path, beside)):
                entry["skipped"] = "not readable by everyone: it may hold a secret"
                continue
            with open(beside, "rb") as f:
                old = f.read(1 << 20)
            with open(path, "rb") as f:
                new = f.read(1 << 20)
        except OSError as e:
            entry["skipped"] = f"unreadable: {e.strerror}"
            continue
        if b"\0" in old or b"\0" in new:
            entry["skipped"] = "binary"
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
            "diff_skip": {"type": "list", "elements": "str", "default": []},
        },
        supports_check_mode=True,
    )
    owned = {canonical(p) for p in owned_paths() | staged_paths(module.params["manifests"])}
    claimed_files, claimed_dirs = (
        record_claims(module.params["records"]) if module.params["records"] else (set(), ())
    )
    ignore = module.params["ignore"] + sorted(claimed_files) + [d.rstrip("/") for d in claimed_dirs]
    # A report lists what a site's rule refuses; a removal stops on it.
    refused = {} if module.params["state"] == "report" else None
    try:
        stale, kept, within = plan(module.params["rules"], owned, ignore, refused)
    except RuleError as err:
        module.fail_json(msg=str(err))
    every = sorted({p for paths in stale.values() for p in paths})
    # Read before anything goes.
    diffs = copy_diffs(every, module.params["diff_skip"]) if module.params["copy_diffs"] else {}
    removing = module.params["state"] == "absent" and every
    if removing and not module.check_mode:
        # A tree first, so a file inside it is not removed on its own afterwards.
        for path in sorted(every, key=len):
            if os.path.lexists(path):
                remove(path, within.get(path, ()))
    claimed = tuple(p.rstrip("/") + "/" for p in every) + tuple(p.rstrip("/") + "/" for p in ignore)
    ignored = set(every) | {p.rstrip("/") for p in ignore}
    unowned = {}
    if module.params["report"]:
        for path in files_in(module.params["report"]):
            if canonical(path) in owned or path in ignored or path.startswith(claimed):
                continue
            top = "/".join(path.split("/")[:5])
            unowned[top] = unowned.get(top, 0) + 1
    found = audit(module.params["config_dirs"], owned | ignored, claimed) if module.params["audit"] else {}
    module.exit_json(
        changed=bool(removing),
        diff=deepops_diff.actions(f"remove {p}" for p in every) if removing else {},
        stale=stale,
        owned_kept=sorted(kept),
        refused=refused or {},
        unowned=dict(sorted(unowned.items())),
        audit=found,
        diffs=diffs,
    )


if __name__ == "__main__":
    main()
