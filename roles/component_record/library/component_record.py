#!/usr/bin/python
"""Keep the host's record of the components deepops installed and what each needs."""

DOCUMENTATION = r"""
module: component_record
short_description: Record a component's state and the items it needs, with owner sets
description:
  - Keeps one JSON file (an Ansible local fact) per host. C(components) maps a component
    to its state (C(installing) or C(present)) and version. C(items) maps every item a
    component needs (C(package:NAME), C(unit:NAME), C(container:NAME), C(file:PATH),
    C(dir:PATH), C(tree:PATH) for a directory the component owns with everything in it,
    C(mount:MOUNTPOINT) for an fstab entry, C(edit:PATH) for a file of a
    package or of the system a role edits in place) to the set of owners that need it:
    components, and the claims of roles that are no component.
  - An C(edit:) item is only a claim: the file is the package's or the system's, so an
    owner that lets go of it leaves it on the host (a component's removal never deletes
    /etc/login.defs). Readers of the record (module_utils/host_audit.py record_claims:
    the hand-change report, stale_files) count it as deepops' own.
  - A C(tree:) item is the one kind removed with its contents. It is at least two levels
    below /, a real directory (or not there yet), and no package's. C(absent) takes it
    only where the record holds the component: every other host may see the same tree on
    shared storage. It stays while the record still names a path in it or a tree around it.
  - An item that no component needs any longer is an orphan. A path the record still names
    under another kind (a tree recorded as C(file:) before) is not one to remove. Orphans leave the record
    and are returned, so the caller removes exactly them and nothing another component
    still needs (docs/deepops/component-state.md).
  - Supports check mode; nothing is written then.
options:
  path:
    description: The record file.
    type: path
    default: /etc/ansible/facts.d/deepops_components.fact
  name:
    description: The component (not with C(sources)).
    type: str
    default: ""
  action:
    description:
      - C(begin) records the component as installing and adds I(items) to what it needs,
        before anything is installed, so a failed run leaves items absent can find.
      - C(present) records it as present at I(version); I(items) is the whole set it now
        needs, so items only an earlier version needed become orphans.
      - C(absent) drops the component; I(items) adopts what it installed before the
        record existed (only items no other component needs become orphans), and only
        what shows deepops made it, so a site's own file or service of the same name is
        never removed: a file whose name or text says deepops or names I(role)
        (module_utils/deepops_marks.py: made_by; "Ansible managed" is any Ansible's);
        a unit whose unit file does; a container named deepops, or named as such a unit;
        a directory named deepops or holding an adopted file; a package named in
        I(exclusive_packages) (another role may install it unrecorded); an fstab entry as
        named (only explicit removals have them); a file whose whole content an earlier
        deepops version wrote unmarked, by I(legacy).
      - C(claim) records that I(name), an owner that is no component (a managed role, or one
        instance of a shared writer such as an apt repository or a cluster command), writes
        exactly I(items): what it claimed before and no longer lists leaves its claim.
        Nothing is ever removed and no component changes; an owner's files that go are
        the owner's own business (its retired paths, roles/stale_files).
      - C(play) records the end of a play (component_record tasks_from sources), in one
        write. What it deployed, each of I(sources) for a component the record holds
        present, each of I(managed) beside the components (C(managed), never a change),
        and I(record_source). And the packages its install tasks named (plugins/action/
        repo_package.py), by the role that asked (C(named), never a change), where
        I(named) is added to what each role named before, and for a role in I(whole), one
        the play applied whole in a run that ran all of it, it is everything that role
        names now, so a package the role no longer installs leaves. What a role names is
        what the host is meant to have (host_baseline never takes it for a hand install).
        Then, when this call or the play before it (I(wrote)) wrote the record, I(readers)
        run, so what a deploy recorded shows in Prometheus at once.
    type: str
    required: true
    choices: [begin, present, absent, claim, play]
  named:
    description: For C(play), {role: [package, ...]} as this run's installs named them.
    type: dict
    default: {}
  whole:
    description: For C(play), the roles whose packages I(named) lists in full.
    type: list
    elements: str
    default: []
  sources:
    description:
      - For C(play), {component: digest} of the components the play applied. In a node
        image a digest may be C({node: digest}), where the nodes that boot it differ
        (scripts/deepops/component_source.py image_digests); each node reads its own, and
        a play on the running node writes one digest again.
    type: dict
    default: {}
  wrote:
    description: For C(play), whether the play wrote the record before this call.
    type: bool
    default: false
  readers:
    description: For C(play), the textfile producers that export the record, as the
      filter C(textfile_keep_producer) gives each (module_utils/textfile_producers.py).
    type: list
    elements: dict
    default: []
  textfile_dir:
    description: For C(play), where the readers write (C(node_exporter_prom_dir)).
    type: path
  host:
    description: The host's name, for a reader's warning (C(play)) and I(host_view)'s refusal.
    type: str
    default: ""
  without:
    description:
      - For C(play), {component: {kind, fact}} of the components that need hardware this host
        lacks, with what they need and the host's fact of it. Each is noted under C(looked),
        with the digest the play had, and the host is no longer one it was never deployed to;
        a version the record holds of it (from the image the host boots) is asked of nobody.
        The exporter (roles/os_updates) goes by the note only while the fact reads the same,
        so a host that gets the hardware waits for the deploy again.
    type: dict
    default: {}
  managed:
    description: For C(play), {role: digest} of the roles that are no component.
    type: dict
    default: {}
  items:
    description: Items as KIND:ID.
    type: list
    elements: str
    default: []
  exclusive_packages:
    description: Packages only this component installs, which C(absent) may adopt.
    type: list
    elements: str
    default: []
  legacy:
    description:
      - For a C(file:) item an earlier deepops version wrote without a mark, regular
        expressions of which one must match the file's WHOLE content (fullmatch) for
        C(absent) to adopt it. Shaped on deepops' own text, so a site's file of the same
        name, or one edited by hand, never matches. The component declares them beside
        its items (C(<role>_legacy) in its vars/main.yml).
    type: dict
    default: {}
  role:
    description: The role that writes the component's files ("# Managed by roles/ROLE").
    type: str
    default: ""
  defer:
    description:
      - With orphans, write nothing (C(deferred) is returned true). The role calls it so
        first, removes the orphans, then calls again without it - a removal that fails
        midway leaves the record as it was, so the next run finds the same orphans again.
        Without orphans, as nearly always, the one call is the whole of it.
    type: bool
    default: false
  host_view:
    description:
      - Refuse a login that has mounts of its own (pam_namespace, a Slurm job's /tmp),
        before anything else. From there the services' /tmp is out of sight and a mount
        never reaches the host, so a package whose /var/tmp directory was "missing" was
        about to be reinstalled (2026-12-09).
    type: bool
    default: false
  version:
    description: The component's version, for C(begin) and C(present).
    type: str
    default: ""
  source:
    description:
      - The digest of what decides the component on this host
        (scripts/deepops/component_source.py), recorded with C(present). Empty keeps the
        one recorded before: a run that may have skipped part of the role (--tags,
        --check, failed hosts) must not mark the component current.
    type: str
    default: ""
  record_source:
    description: The digest of component_record itself, kept beside the components
      (C(record_source)), or C({node: digest}) as in C(sources); empty keeps the one
      recorded before.
    type: raw
    default: ""
"""

RETURN = r"""
orphans:
  description: Items no component needs any longer, to remove, grouped by kind
    (package, unit, container, file, dir, tree, mount).
  type: dict
  returned: always
dropped:
  description: Malformed items the record held that nothing needs any longer, left out
    of the record and never removed (they name nothing real).
  type: list
  returned: always
before:
  description: The component's entry before this call (empty when it had none).
  type: dict
  returned: always
written:
  description: Whether the record file was written (a new source digest alone too,
    which is not a change).
  type: bool
  returned: always
"""

import json
import os
import re
import stat
import tempfile

from ansible.module_utils import deepops_command, deepops_diff, fstypes, package_files
from ansible.module_utils import path_placement, textfile_producers
from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.deepops_marks import made_by, named_deepops

KINDS = ("package", "unit", "container", "file", "dir", "tree", "mount", "edit")
PATHS = ("file", "dir", "tree", "mount", "edit")
# What a name of each kind is: a package (or a shell pattern of packages, as host_baseline
# takes them, with an architecture), a systemd unit (systemd.unit(5) names, escapes
# included), a container.
NAMES = {
    "package": re.compile(r"[A-Za-z0-9*?\[][A-Za-z0-9+._~:*?\[\]-]*"),
    "unit": re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.\\@-]*"),  # a name without a suffix is a service
    "container": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*"),
}


def malformed(item):
    """Why ITEM is no item a removal may act on, or "" (a pure function, for the tests).
    A path is absolute and normalised, never / itself; a name is its kind's shape. A
    record item that is neither (a template's text, a task result's repr) once made a
    component's real file an orphan, and the file was removed."""
    kind, sep, ident = str(item).partition(":")
    if not sep or kind not in KINDS:
        return f"not KIND:ID with KIND one of {', '.join(KINDS)}"
    if not ident or any(c in ident for c in "\n\r\t\0"):
        return "an empty name, or one with a control character"
    if kind in PATHS:
        if (
            not ident.startswith("/")
            or ident.startswith("//")
            or os.path.normpath(ident) != ident
            or ident == "/"
        ):
            return "not an absolute, normalised path below /"
        if kind == "tree" and ident.count("/") < 2:
            return "a tree directly below /"
        return ""
    return "" if NAMES[kind].fullmatch(ident) else f"not the name of a {kind}"


def silent_shares(items):
    """The mounts below which ITEMS name a file, a directory or a tree (a CUDA tree on the
    shared software prefix) and which do not answer: each is looked at from here on, and a
    look there would not return."""
    table = path_placement.mounts(path_placement.mount_text())
    network = path_placement.network_types(fstypes.SHARED_PROMQL)
    paths = {i.partition(":")[2] for i in items if i.startswith(("file:/", "dir:/", "tree:/"))}
    found = [path_placement.placement(path, table, network) for path in paths]
    return path_placement.silent({f["mount"] for f in found if f["network"]}, path_placement.ANSWER_SECONDS)


def a_directory(path):
    """Whether PATH is a directory on this host, its link not followed."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def still_named(kind, path, items):
    """Whether ITEMS, what the record still holds, name PATH, an orphan of KIND, under
    another kind; for a tree, also a path in it or a tree around it."""
    for other, _, ident in (i.partition(":") for i in items):
        if other not in PATHS or other == "mount" and kind != "tree":
            continue
        if ident == path or (kind == "tree" and ident.startswith(path + "/")):
            return True
        if kind == "tree" and other == "tree" and path.startswith(ident + "/"):
            return True
    return False


def dump(record):
    """The record file's text: what is written and what a diff compares."""
    return json.dumps(record, indent=1, sort_keys=True) + "\n"


def load(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except ValueError as e:  # cut short, or edited by hand
        raise ValueError(f"{path} is not JSON ({e}): mend it, or restore it from a backup") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a component record: a mapping is expected")
    data.setdefault("components", {})
    data.setdefault("items", {})
    if (
        not isinstance(data["components"], dict)
        or not isinstance(data["items"], dict)
        or not all(
            isinstance(owners, list) and all(isinstance(o, str) for o in owners)
            for owners in data["items"].values()
        )
    ):
        raise ValueError(f"{path} is not a component record: components and items must be mappings")
    return data


def legacy_match(text, patterns):
    """Whether TEXT, a file's whole content, is what an earlier deepops version wrote:
    one of PATTERNS matches all of it (a pure function, for the tests)."""
    return any(re.fullmatch(pattern, text) for pattern in patterns or [])


def adoptable(items, owned, exclusive=(), evidence=lambda kind, ident: False, recorded=False):
    """The ITEMS absent may take on without a record of them (OWNED: those it has one
    for), by what shows deepops made each: EVIDENCE(kind, ident) for a file, a unit or a
    directory's name; RECORDED, that the record holds the component here, for a tree (a
    pure function, for the tests)."""
    split = [(item, *item.partition(":")[::2]) for item in items]
    taken = {i for i, kind, ident in split if i in owned}
    for item, kind, ident in split:
        if kind == "package" and ident in exclusive:
            taken.add(item)
        elif kind in ("file", "unit") and evidence(kind, ident):
            taken.add(item)
        elif kind == "mount" or (kind == "tree" and recorded):
            taken.add(item)
    files = [i.partition(":")[2] for i in taken if i.startswith("file:")]
    units = {i.partition(":")[2] for i in taken if i.startswith("unit:")}
    for item, kind, ident in split:
        if kind == "container" and ("deepops" in ident.lower() or ident in units):
            taken.add(item)
        elif kind == "dir" and (
            evidence("dir", ident) or any(f.startswith(ident.rstrip("/") + "/") for f in files)
        ):
            taken.add(item)
    return taken


def _with_source(entry, source):
    return {**entry, "source": source} if source else entry


def _sources(data, sources, managed, record_source, without=None):
    """DATA with the digests a whole play deployed: a component's only while the record
    holds it present (an absent one is never brought back), every managed role's. Each of
    WITHOUT ({component: {kind, fact}}: the host lacks the hardware it needs, and its fact of
    it) is noted as looked at, whether the record holds it (an image's packages, "nothing to
    install") or not; the note goes with a play that finds the hardware."""
    record = {**data, "components": dict(data["components"])}
    looked = dict(data.get("looked") or {})
    for name, digest in sources.items():
        entry = record["components"].get(name)
        if digest and isinstance(entry, dict) and entry.get("state") == "present":
            record["components"][name] = {**entry, "source": digest}
        if digest:
            looked.pop(name, None)
            if name in (without or {}):
                looked[name] = {"source": digest, **without[name]}
    record.pop("looked", None)
    if looked:
        record["looked"] = dict(sorted(looked.items()))
    kept = {**(data.get("managed") or {}), **{n: d for n, d in managed.items() if d}}
    if kept:
        record["managed"] = dict(sorted(kept.items()))
    if record_source:
        record["record_source"] = record_source
    return record


def _named(data, named, whole):
    """DATA with the packages a play's installs named: added to each role's, and all of
    them for a role of WHOLE (none named: the role names nothing any more)."""
    kept = {role: set(names) for role, names in (data.get("named") or {}).items()}
    for role in whole:
        kept[role] = set()
    for role, names in named.items():
        kept[role] = kept.get(role, set()) | {str(n) for n in names}
    record = {k: v for k, v in data.items() if k != "named"}
    if any(kept.values()):
        record["named"] = {role: sorted(names) for role, names in sorted(kept.items()) if names}
    return record


def bookkeeping(record):
    """RECORD without its source digests: what a change to the host is judged by (a new
    digest alone is bookkeeping, as roles/deploy_record's is, never a change)."""
    return {
        "components": {
            n: {k: v for k, v in e.items() if k != "source"} for n, e in record["components"].items()
        },
        "items": record["items"],
    }


def _release(owners, name, keep, components):
    """Component NAME lets go of every item of OWNERS it owns but KEEP. A shared writer's
    claim (KIND:ID, as cluster_command:<path> or package_repo:<name>) marks the files it
    wrote deepops' own; it needs none of them itself. So once no component and no role
    needs any file of a writer NAME let go of, all the writer's files go with it: a
    removed role left its commands behind (2026-12-12) and its package repositories
    (2026-12-13)."""
    writers = set()
    for item, names in owners.items():
        if item not in keep and name in names:
            names.discard(name)
            writers |= {n for n in names if ":" in n and n not in components}
    needed = {
        w for names in owners.values() if any(":" not in n or n in components for n in names) for w in names
    }
    for names in owners.values():
        names -= writers - needed


def apply(
    data,
    name,
    action,
    items,
    version,
    exclusive=(),
    evidence=lambda kind, ident: False,
    source="",
    record_source="",
    managed=None,
    named=None,
    whole=(),
    without=None,
):
    """The new record and the orphans (a pure function, for the tests). SOURCE and
    RECORD_SOURCE, when given, replace the recorded digests; otherwise they are kept.
    For action play, SOURCE is {component: digest} and MANAGED {role: digest}."""
    if action == "play":
        record = _sources(data, source or {}, managed or {}, record_source, without)
        return _named(record, named or {}, whole), {k: [] for k in KINDS}, {}
    components = dict(data["components"])
    owners = {item: set(names) for item, names in data["items"].items()}
    before = components.get(name, {})
    kept = before.get("source", "")
    if action == "claim":
        for item, names in owners.items():
            if item not in items:
                names.discard(name)
        for item in items:
            owners.setdefault(item, set()).add(name)
    elif action == "begin":
        # A converged rerun (present at this version, every item already its own) leaves
        # the record as it is; new items or another version go through installing. A
        # begin given no version (most roles name it only once installed, at present)
        # compares the state and the items alone: a rerun must not rewrite the record.
        converged = (
            before.get("state") == "present"
            and version in ("", before.get("version"))
            and all(name in owners.get(item, ()) for item in items)
        )
        if not converged:
            components[name] = _with_source({"state": "installing", "version": version}, kept)
        for item in items:
            owners.setdefault(item, set()).add(name)
    elif action == "present":
        components[name] = _with_source({"state": "present", "version": version}, source or kept)
        _release(owners, name, items, components)
        for item in items:
            owners.setdefault(item, set()).add(name)
    else:
        components.pop(name, None)
        owned = {item for item in items if name in owners.get(item, ())}
        for item in adoptable(items, owned, exclusive, evidence, bool(before)):
            owners.setdefault(item, set()).add(name)
        _release(owners, name, (), components)
    orphans = sorted(item for item, names in owners.items() if not names)
    record = {
        "components": components,
        "items": {item: sorted(names) for item, names in sorted(owners.items()) if names},
    }
    if record_source or data.get("record_source"):
        record["record_source"] = record_source or data["record_source"]
    if data.get("managed"):
        record["managed"] = data["managed"]
    if data.get("looked"):
        record["looked"] = data["looked"]
    # What a component's installs named goes with the component.
    named_before = {r: n for r, n in (data.get("named") or {}).items() if action != "absent" or r != name}
    if named_before:
        record["named"] = named_before
    grouped = {kind: [] for kind in KINDS}
    # A malformed item the record held (written before items were checked) is dropped
    # from it once nothing needs it, and never removed: it names nothing real.
    grouped["malformed"] = [item for item in orphans if malformed(item)]
    # A claim lets go and removes nothing; an edited file stays the package's.
    for item in [] if action == "claim" else [o for o in orphans if not malformed(o)]:
        kind, _, ident = item.partition(":")
        if kind in ("file", "dir", "tree") and still_named(kind, ident, record["items"]):
            continue
        if kind != "edit":
            grouped[kind].append(ident)
    # What starts a service stops first (a socket, a timer or a path unit), or it could
    # start the service again between the two stops.
    grouped["unit"].sort(key=lambda unit: (not unit.endswith((".socket", ".timer", ".path")), unit))
    return record, grouped, before


def own_mounts(proc="/proc"):
    """Whether this process sees other mounts than the host's services (PID 1); False where
    only root could tell, and in a node image, which has no /proc."""
    try:
        host, here = (os.stat(f"{proc}/{pid}/ns/mnt") for pid in ("1", "self"))
    except OSError:
        return False
    return (host.st_dev, host.st_ino) != (here.st_dev, here.st_ino)


def main():
    module = AnsibleModule(
        argument_spec={
            "path": {"type": "path", "default": "/etc/ansible/facts.d/deepops_components.fact"},
            "name": {"type": "str", "default": ""},
            "action": {
                "type": "str",
                "required": True,
                "choices": ["begin", "present", "absent", "claim", "play"],
            },
            "named": {"type": "dict", "default": {}},
            "whole": {"type": "list", "elements": "str", "default": []},
            "sources": {"type": "dict", "default": {}},
            "without": {"type": "dict", "default": {}},
            "managed": {"type": "dict", "default": {}},
            "items": {"type": "list", "elements": "str", "default": []},
            "version": {"type": "str", "default": ""},
            "exclusive_packages": {"type": "list", "elements": "str", "default": []},
            "legacy": {"type": "dict", "default": {}},
            "defer": {"type": "bool", "default": False},
            "host_view": {"type": "bool", "default": False},
            "role": {"type": "str", "default": ""},
            "source": {"type": "str", "default": ""},
            "record_source": {"type": "raw", "default": ""},
            "wrote": {"type": "bool", "default": False},
            "readers": {"type": "list", "elements": "dict", "default": []},
            "textfile_dir": {"type": "path"},
            "host": {"type": "str", "default": ""},
        },
        supports_check_mode=True,
    )
    p = module.params
    if p["host_view"] and own_mounts():
        module.fail_json(
            msg=f"This run's login on {p['host']} has mounts of its own, so this run would not act on the "
            "host. Name the account in login_private_dirs_admins and run "
            "playbooks/generic/login-private-dirs.yml with -e component_record_host_view=true."
        )
    if (p["action"] == "play") == bool(p["name"]):
        module.fail_json(msg="name is required, except with action play, which takes none")
    try:
        data = load(p["path"])
    except ValueError as e:
        module.fail_json(msg=f"{e}; nothing done")
    owners_claimed = {n for names in data["items"].values() for n in names}
    components = set(data["components"])
    if p["action"] == "claim" and p["name"] in components:
        module.fail_json(msg=f"{p['name']} is a component: it records its items with begin and present")
    if p["action"] in ("begin", "present") and p["name"] in owners_claimed - components:
        module.fail_json(
            msg=f"{p['name']} claims files as a role that is no component; a component needs its own name"
        )
    silent = silent_shares([*p["items"], *(i for i, names in data["items"].items() if p["name"] in names)])
    if silent:
        module.fail_json(msg=f"{path_placement.said(silent, path_placement.ANSWER_SECONDS)}; nothing done")
    # Before anything is worked out or removed: a malformed item would leave the real one
    # it stands for out of the record, and a removal would take that.
    bad = [f"{i!r} ({malformed(i)})" for i in p["items"] if malformed(i)]
    # A file item is removed by unlink; one naming a directory (a name part rendered
    # empty: the directory itself) would stand for the whole tree.
    bad += [
        f"{i!r} (a directory on this host)"
        for i in p["items"]
        if i.startswith("file:") and a_directory(i[5:])
    ]
    trees = [i for i in p["items"] if i.startswith("tree:") and not malformed(i)]
    if trees:
        owned = {package_files.canonical(path) for path in package_files.owned_paths()}
        bad += [f"{i!r} (a package's)" for i in trees if package_files.canonical(i[5:]) in owned]
        bad += [f"{i!r} (no directory)" for i in trees if os.path.lexists(i[5:]) and not a_directory(i[5:])]
    if bad:
        module.fail_json(msg=f"{p['name'] or 'the call'}: malformed items, nothing done: {'; '.join(bad)}")
    files = {i.partition(":")[2] for i in p["items"] if i.startswith("file:")}
    stray = sorted(set(p["legacy"]) - files)
    if stray:
        module.fail_json(msg=f"legacy names files that are not file items: {stray}")
    for path, patterns in p["legacy"].items():
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as e:
                module.fail_json(msg=f"legacy pattern for {path} does not compile: {e}")

    def legacy(path):
        try:
            with open(path, errors="replace") as f:
                return legacy_match(f.read(1 << 20), p["legacy"].get(path))
        except OSError:
            return False

    def evidence(kind, ident):
        # Only what is on the host is evidence: a path named deepops that a host never
        # had (grafana's dashboards on a node without Grafana) is nothing to remove.
        if kind in ("file", "dir") and not os.path.lexists(ident):
            return False
        if kind == "file":
            return made_by(ident, p["role"]) or (ident in p["legacy"] and legacy(ident))
        if kind == "dir":
            return named_deepops(ident)
        rc, out, _ = deepops_command.run(module, ["systemctl", "show", "-P", "FragmentPath", ident])
        return rc == 0 and bool(out.strip()) and made_by(out.strip(), p["role"])

    record, orphans, before = apply(
        data,
        p["name"],
        p["action"],
        p["items"],
        p["version"],
        set(p["exclusive_packages"]),
        evidence,
        p["sources"] if p["action"] == "play" else p["source"],
        p["record_source"],
        p["managed"],
        p["named"],
        p["whole"],
        p["without"],
    )
    dropped = [f"{i} ({malformed(i)})" for i in orphans.pop("malformed", [])]
    # A file orphan that is a directory here is no file of the record's: never removed.
    dropped += [f"file:{f} (a directory on this host)" for f in orphans["file"] if a_directory(f)]
    orphans["file"] = [f for f in orphans["file"] if not a_directory(f)]
    changed = bookkeeping(record) != bookkeeping(data)
    # Written, a source digest alone too: what exports the record runs again (its readers).
    deferred = p["defer"] and any(orphans.values())
    written = record != data and not deferred and not module.check_mode
    if written:
        os.makedirs(os.path.dirname(p["path"]), mode=0o755, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p["path"]))
        with os.fdopen(fd, "w") as f:
            f.write(dump(record))
        os.chmod(tmp, 0o644)
        os.replace(tmp, p["path"])
    if p["readers"] and (written or p["wrote"]):
        textfile_producers.refresh(module, p["readers"], p["textfile_dir"], p["host"])
    diff = deepops_diff.text(p["path"], dump(data), dump(record))
    module.exit_json(
        changed=changed,
        written=written,
        deferred=deferred,
        orphans=orphans,
        dropped=dropped,
        before=before,
        diff=diff if changed else {},
    )


if __name__ == "__main__":
    main()
