#!/usr/bin/env python3
"""What each host should have of each component, as the checkouts are now: the version
its role would record there (component_record_version, resolved from the role defaults
and the site config) and the source digest a deploy of it would record
(component_source.py), and the state the deploy gives it there (present, absent, kept
or unmanaged: the registry's own filter, components_desired, over the switches as the
config resolves them). Hosts report what they have from their component record
(os_updates_component_info, os_updates_component_source_info, roles/os_updates).

The expected version is the role's own expression, read from its component_record task,
never a list kept apart, resolved per host the way settings.py resolves a setting (the
owning default, then the config's group and host vars) and rendered with Ansible's
templating. A component whose version depends on what only the host knows (a fact) is
left unchecked, with the reason.

  component_expected.py [--config DIR] textfile [--out FILE]
      node_exporter textfile metrics, deepops_component_expected_{version,source,state}_info
      {for_host, component, ...}, deepops_component_held_info{component, reason}, and what
      a host should be doing by the config (PROMISED: the maintenance window it should
      hold, the last-resort logins it should report):
      roles/prometheus writes them into component_expected_dir at each prometheus.yml
      run, and scripts/deepops/sync.py after each move of the checkouts, so
      ComponentVersionNotPinned, ComponentNotDeployed and ComponentNeverDeployed
      (rules/os-updates.yml) expect what the checkouts hold now
  component_expected.py [--config DIR] changes --from REV [--config-from REV]
      hosts whose expected versions or sources changed between REV (and the config at
      REV) and the working trees, and the playbooks that bring them level

Nothing connects to a host and nothing is decrypted: a vaulted value is known to be set,
its content unknown (VAULTED).
"""

import concurrent.futures
import os
import re
import socket
import sys
import tempfile
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import component_source  # noqa: E402
import repo_files  # noqa: E402
import settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_MARKS = ("{{", "{%")


PACKAGE_ROLE = "cluster_tools_lib"


class Unchecked(str):
    """Why a component's expected version is not known (a str: the reason)."""


class Broken(Unchecked):
    """An expression that fails with what the checkouts hold (a misspelt filter, broken
    syntax, a filter's refusal): a fault to fix, said in every report, not something
    only the host knows."""


def expressions(tree=None):
    """{component: expression}: the version each role's component_record task records
    (action present), from TREE (the working tree by default). ValueError names a
    component two tasks record with different expressions."""
    tree = tree or settings.Tree(ROOT)
    found = {}
    for name, rel, args in component_source.records(tree):
        if args.get("component_record_action") != "present" or not args.get("component_record_version"):
            continue
        expr = str(args["component_record_version"])
        if found.setdefault(name, (expr, rel))[0] != expr:
            raise ValueError(f"{name}: {found[name][1]} and {rel} record different versions")
    return {name: expr for name, (expr, _) in sorted(found.items())}


def _trusted(value):
    """VALUE with every string marked as a template, as Ansible marks what it loads."""
    from ansible.template import trust_as_template

    if isinstance(value, str):
        return trust_as_template(value) if any(m in value for m in TEMPLATE_MARKS) else value
    if isinstance(value, dict):
        return {k: _trusted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_trusted(v) for v in value]
    return value


# What reads a variable by a name only the template's run knows: with one of these in what
# a template reads, it is given every setting.
BY_NAME = {"vars", "lookup", "query", "q", "varnames"}


class Values(dict):
    """A host's settings ({name: value}) as a template reads them. Ansible's Templar goes
    through every variable it holds at each template it renders, and a host has thousands
    of settings: most of a state's minute was that walk (2026-12-26). A template is handed
    the settings it reads, to any depth, and no other; all of them where it may read one by
    a name made as it runs (BY_NAME)."""

    _reads = None  # {setting: the names its templates read}
    _marked = None  # {setting: its value, trusted as a template}

    @classmethod
    def of(cls, config, host, owner_map, **extra):
        """HOST's settings in CONFIG (settings.Config.resolve), with EXTRA over them."""
        out = cls((name, v) for name, (v, _) in config.resolve(host, owner_map).items())
        out.update(extra)
        return out

    def read_by(self, expr):
        """The settings EXPR's templates read, and those the settings they read name."""
        if self._reads is None:
            self._reads = {}
        found, todo = set(), list(settings.names_read(expr))
        while todo:
            name = todo.pop()
            if name in BY_NAME:
                return set(self)
            if name in found or name not in self:
                continue
            found.add(name)
            if name not in self._reads:
                self._reads[name] = settings.names_read(self[name])
            todo += self._reads[name]
        return found

    def template(self, expr, names, marker=None):
        """EXPR rendered with the settings NAMES, a vaulted one reading as MARKER (VAULTED[0])."""
        from ansible.parsing.dataloader import DataLoader
        from ansible.template import Templar

        if self._marked is None:
            self._marked = {}
        variables = {}
        for name in names:
            given = self[name]
            if given is settings.MISSING or given is settings.AMBIGUOUS:
                continue
            if isinstance(given, settings.Vault):
                variables[name] = marker or VAULTED[0]
                continue
            if name not in self._marked:
                self._marked[name] = _trusted(given)
            variables[name] = self._marked[name]
        return Templar(loader=DataLoader(), variables=variables).template(_trusted(expr))

    # Each change of the settings drops what was worked out from them.
    def __setitem__(self, key, value):
        self._reads = self._marked = None
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self._reads = self._marked = None
        super().__delitem__(key)

    def __ior__(self, other):
        self._reads = self._marked = None
        return super().__ior__(other)

    def update(self, *args, **kw):
        self._reads = self._marked = None
        super().update(*args, **kw)

    def setdefault(self, key, default=None):
        self._reads = self._marked = None
        return super().setdefault(key, default)

    def pop(self, *args):
        self._reads = self._marked = None
        return super().pop(*args)

    def popitem(self):
        self._reads = self._marked = None
        return super().popitem()

    def clear(self):
        self._reads = self._marked = None
        super().clear()


# What a vaulted value reads as: set and not empty, so a switch on whether a token is set
# (cluster_person_notices) is decided; its content unknown: a result that differs between
# the two (different text, different length) depends on it and is unknown. Left out, it
# was undefined, and `default('', true)` read a set token as none: job notices were
# expected absent where they run (2026-12-17).
VAULTED = ("<vaulted>", "<a vaulted value, its content unknown>")


def render(expr, values):
    """EXPR rendered with VALUES ({name: value}); Unchecked with the reason when it needs
    something VALUES do not hold (a fact, a variable set at run time, a vaulted value)."""
    out = value(expr, values)
    return out if isinstance(out, Unchecked) else str(out)


def value(expr, values):
    """EXPR (any YAML value, its strings templates) rendered with VALUES as Ansible gives
    it (a list stays a list, a switch a bool), or Unchecked with the reason (render())."""
    from ansible.errors import AnsibleTemplateError, AnsibleUndefinedVariable

    values = values if isinstance(values, Values) else Values(values)
    try:
        names = values.read_by(expr)
        out = values.template(expr, names)
        vaulted = any(isinstance(values[name], settings.Vault) for name in names)
        if vaulted and values.template(expr, names, VAULTED[1]) != out:
            return Unchecked("needs a vaulted value's content")
        return out
    except AnsibleUndefinedVariable as e:  # a fact or a set_fact; Ansible words the name
        message = str(e).splitlines()[0]
        return Unchecked(f"needs what only the host or the run knows ({message})")
    except AnsibleTemplateError as e:
        # Read as Unchecked, the component's version went unwatched with a "# Not
        # checked" comment as the only trace.
        cause = e.__cause__ or e
        return Broken(f"the expression fails: {str(cause).splitlines()[0]}")


def expected(config, owner_map, exprs, hosts=None):
    """{host: {component: version or Unchecked}} for HOSTS (default: the inventory's)."""
    out = {}
    for host in sorted(hosts if hosts is not None else config.hosts):
        values = Values.of(config, host, owner_map)
        out[host] = {name: render(expr, values) for name, expr in exprs.items()}
    return out


# What the config promises a host does, as a series an alert compares with what the host
# says it does: {series: (help, playbook whose hosts it is for, labels, value)}, labels and
# value expressions resolved for the host; no series where the value is empty, 0 or needs
# what only a run knows. A window moved in the schedule and not deployed passed its hour
# with nothing to say so (2026-12).
PROMISED = {
    "deepops_maintenance_window_expected_timestamp_seconds": (
        "When the maintenance window a host should hold starts (maintenance_window_start).",
        "playbooks/utilities/maintenance-window.yml",
        {"window": "{{ maintenance_window_name }}"},
        "{{ (maintenance_window_start | string | to_datetime('%Y-%m-%dT%H:%M')).strftime('%s') | int"
        " if maintenance_window_state == 'present' and maintenance_window_start | string | length > 0 else 0 }}",
    ),
    "deepops_break_glass_expected_info": (
        "A host whose last-resort logins are reported (roles/break_glass; value always 1).",
        "playbooks/generic/break-glass.yml",
        {},
        "{{ 1 if break_glass_users | length > 0 and break_glass_report_sessions | bool else 0 }}",
    ),
}


def promised(tree, config, owner_map, config_dir):
    """{series: [(labels, value)]} of PROMISED."""
    out = {}
    for name, (_, playbook, labels, wanted) in PROMISED.items():
        # Its own plays: an import (import_playbook) names no hosts of its own.
        plays = [
            p
            for p in component_source._load(tree.text(playbook)) or []
            if isinstance(p, dict) and "hosts" in p
        ]
        out[name] = []
        for host in sorted(config.hosts):
            values = with_config_files(Values.of(config, host, owner_map), config_dir)
            if not any(host in play_hosts(config, play["hosts"], values) for play in plays):
                continue
            got = value(wanted, values)
            if not isinstance(got, Unchecked) and str(got).isdigit() and int(got):
                out[name].append(
                    ({"for_host": host, **{k: render(v, values) for k, v in labels.items()}}, int(got))
                )
    return out


# A setting read from a file of the config (the schedule, the roster).
CONFIG_FILE = re.compile(r"lookup\('ansible\.builtin\.file', inventory_dir ~ '/([\w.-]+)'\)")


def with_config_files(values, config_dir):
    """VALUES with each lookup of a file beside the inventory replaced by that file's text:
    no lookup plugin is loaded here, so none of the config's can run a command."""
    out = Values(values)
    for name, setting in values.items():
        for file in CONFIG_FILE.findall(setting) if isinstance(setting, str) else ():
            path, text = Path(config_dir, file), "_config_file_" + re.sub(r"\W", "_", file)
            if path.is_file():
                out[text] = path.read_text()
                out[name] = out[name].replace(
                    f"lookup('ansible.builtin.file', inventory_dir ~ '/{file}')", text
                )
    return out


def play_hosts(config, pattern, values):
    """targets() of a play's hosts PATTERN, a group's member by place (group[0]) too."""
    got = render(pattern, values)
    m = re.fullmatch(r"([\w-]+)\[(\d+)\]", got)
    if m and not isinstance(got, Unchecked):
        return set(list(config.group_hosts.get(m[1], ()))[int(m[2]) :][:1])
    return targets(config, pattern, values)


def _filter(name):
    """plugins/filter/NAME.py, a filter every deploy computes with."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        f"deepops_{name}_filter", ROOT / f"plugins/filter/{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _components_filter():
    """plugins/filter/components.py, the filter every deploy computes its map with."""
    return _filter("components")


def slurm_clusters(config, groups):
    """The Slurm hosts by cluster, as slurm_clusters (roles/deploy_defaults) makes
    them: each host's own slurm_cluster_name in the site's inventory vars."""
    hosts = _filter("machines").machines(groups, "slurm-cluster", "slurm-master", "slurm-node")
    named = {}
    for host in hosts:
        for _label, given in config.chain(host):  # lowest precedence first
            if "slurm_cluster_name" in given:
                item = given["slurm_cluster_name"]
                named[host] = {"slurm_cluster_name": getattr(item, "value", item)}
    return _filter("slurm_conf").slurm_clusters(hosts, named)


# desired()'s word for a component a host should have where it has the hardware for it.
IF_HARDWARE = "if-hardware"


def desired(tree, config, owner_map, hosts=None):
    """{host: {component: present, absent, kept or unmanaged}}: the state a deploy gives
    each component on each host, by the registry's own filter (components_desired, as
    deepops_components in roles/deploy_defaults computes it) over the registry of TREE
    with its switches and the site's removals resolved for the host. The file's other
    variables (cluster_person_notices, which a switch may read) beat the site's, as role
    vars do in Ansible. A component whose switch or managed needs what only the host knows
    is left out (no state known); one the host should have if it has the hardware the
    component names is IF_HARDWARE there, as only its facts say."""
    managed = component_source._load(tree.text(component_source.MANAGED_FILE)) or {}
    registry = managed.get(component_source.REGISTRY) or {}
    derived = {k: v for k, v in managed.items() if isinstance(v, str)}
    components = _components_filter()
    groups = dict(config.group_hosts)
    clusters = slurm_clusters(config, groups)
    out = {}
    for host in sorted(hosts if hosts is not None else config.hosts):
        values = Values.of(
            config, host, owner_map, **derived, groups=groups, inventory_hostname=host,
            group_names=config.hosts.get(host, []),
        )  # fmt: skip
        resolved, unknown = {}, set()
        for name, entry in registry.items():
            got = value(entry or {}, values)
            if isinstance(got, Unchecked):
                unknown.add(name)
                got = {k: v for k, v in (entry or {}).items() if k not in ("rules", "managed")}
            resolved[name] = got
        removals = value(values.get("deepops_component_removals") or [], values)
        removals = [] if isinstance(removals, Unchecked) else list(removals)
        states = components.components_desired(resolved, groups, host, removals, clusters=clusters)
        out[host] = {
            name: IF_HARDWARE if state == "present" and (registry[name] or {}).get("hardware") else state
            for name, state in states.items()
            if name not in unknown
        }
    return out


def gate(play, role, values):
    """Whether PLAY applies ROLE on the host VALUES are for, by the play's own word: None
    when its roles name ROLE nowhere (it applies it some other way), else True when some
    entry naming it holds there (each of its `when` conditions; one only the host or the
    run knows counts as holding), False when none does."""
    entries = [
        r for r in play.get("roles") or []
        if (isinstance(r, dict) and (r.get("role") or r.get("name")) == role) or r == role
    ]  # fmt: skip
    if not entries:
        return None
    for entry in entries:
        conditions = entry.get("when", []) if isinstance(entry, dict) else []
        conditions = conditions if isinstance(conditions, list) else [conditions]
        got = [value("{{ (%s) | bool }}" % c if isinstance(c, str) else c, values) for c in conditions]
        if all(isinstance(g, Unchecked) or g is True for g in got):
            return True
    return False


def deployed(tree, config, owner_map, playbooks, registry):
    """{host: {component: present or unmanaged}} for each component outside REGISTRY (a
    managed role no switch decides, such as the boot target or the journal's size): present
    on each host its playbook (PLAYBOOKS, {host: {component: playbook}}) has a play for,
    where the whole deploy of the host's kind imports it, or the one it ends with
    (roster.yml's own last play; repo_files.KINDS). Without it a host that never
    had such a component deployed whole was never said (2026-12-13: locale on none).
    Unmanaged where each play for the host applies it under a condition (gate()) that is
    false there: the play leaves it alone, so a change of its code is nothing to deploy
    there (2026-12-22: a role off on every host was behind on five)."""
    reach = {group: set(repo_files.imports(tree.text, deploy)) for deploy, group in repo_files.KINDS.items()}
    out = {}
    for host, row in playbooks.items():
        kinds = [group for group in reach if host in config.group_hosts.get(group, ())]
        if not kinds:
            continue
        values = Values.of(config, host, owner_map, inventory_hostname=host)
        for component, playbook in row.items():
            if component == component_source.ROSTER:
                # none in a commit from before roster.yml imported any
                playbook = (repo_files.imports(tree.text, playbook) or [playbook])[-1]
            if component in registry or not any(playbook in reach[group] for group in kinds):
                continue
            plays = [
                p for p in component_source._load(tree.text(playbook)) or []
                if isinstance(p, dict) and "hosts" in p and host in play_hosts(config, str(p["hosts"]), values)
            ]  # fmt: skip
            if plays:
                gates = [gate(p, component, values) for p in plays]
                applied = any(g is not False for g in gates)
                out.setdefault(host, {})[component] = "present" if applied else "unmanaged"
    return out


class State:
    """Each host's expected versions and sources, for one deepops tree and config, the
    playbook of each component on each host (an expression resolved there), the
    components the site holds back on each host (deepops_deploy_holds, {host: {name:
    reason}}; a part of one that is not held is no hold: component_playbooks.parts()), the
    state the deploy gives each component on each host (desired()), what the config promises
    (promised()), the playbooks to run before the others (component_playbooks.movers),
    those no inventory host is in (idle()) and the components not ported to each platform
    yet (unported(), {platform: [component]})."""

    def __init__(self, versions, sources, playbooks=None, holds=None, states=None, promises=None,
                 first=(), nowhere=(), unported=None, hosts=()):  # fmt: skip
        self.hosts = hosts  # as every list has them (settings.Config.in_order)
        self.promises = promises or {}
        self.versions, self.sources = versions, sources
        self.playbooks, self.holds = playbooks or {}, holds or {}
        self.states = states or {}
        self.first, self.nowhere, self.unported = first, nowhere, unported or {}


def unported(tree, names):
    """{platform: the components of NAMES whose role is pending there} (deepops_platforms)."""
    import platforms

    roles = component_source.recorded(tree)
    table = (component_source._load(tree.text(platforms.FILE)) or {}).get("deepops_platforms") or {}
    return {
        key: sorted(c for c in names if platforms.pending(table, key, [roles.get(c, c)])) for key in table
    }


_RUNTIME_GROUPS = {}


def runtime_groups(root=ROOT):
    """{group: hosts pattern}: the groups a play of ROOT's playbooks makes as it runs
    (group_by with a fixed key, playbooks/slurm-cluster/slurm-primary.yml), each with the
    hosts of the play that makes it, which hold every host it can have."""
    if root not in _RUNTIME_GROUPS:
        out = {}
        for path in sorted(Path(root, "playbooks").rglob("*.yml")):
            for play in component_source._load(path.read_text()) or []:
                if not isinstance(play, dict) or "hosts" not in play:
                    continue
                for task in play.get("tasks") or []:
                    made = isinstance(task, dict) and (
                        task.get("ansible.builtin.group_by") or task.get("group_by")
                    )
                    if isinstance(made, dict) and "{{" not in str(made.get("key", "{{")):
                        out[str(made["key"])] = str(play["hosts"])
        _RUNTIME_GROUPS[root] = out
    return _RUNTIME_GROUPS[root]


def targets(config, pattern, values):
    """The inventory hosts a play's hosts PATTERN names, its expression resolved with
    VALUES (hostlist unset: the play's default): groups, hosts and all, joined by ':' or
    ',', with '!' and '&' as Ansible reads them; an empty set for one that cannot be read.
    A group a play makes as it runs (runtime_groups()) is the hosts that play names."""
    got = render(pattern, values) if "{{" in pattern else pattern
    if isinstance(got, Unchecked):
        return set()
    every = set(config.hosts)
    found = set()
    made = runtime_groups()
    for term in [t.strip() for t in str(got).replace(",", ":").split(":") if t.strip()]:
        op, name = (term[0], term[1:]) if term[0] in "!&" else ("", term)
        if name not in config.group_hosts and name in made:
            hosts = targets(config, made[name], values)
        else:
            hosts = (
                every if name in ("all", "*") else set(config.group_hosts.get(name, ())) | ({name} & every)
            )
        found = found - hosts if op == "!" else found & hosts if op == "&" else found | hosts
    return found


def someone(config, pattern):
    """Whether PATTERN names any host: localhost always is one, and a group's part
    (slurm-master[0]) is when the group has hosts."""
    return "localhost" in pattern or bool(targets(config, re.sub(r"\[[^\]]*\]", "", pattern), {}))


def idle(config, owner_map, playbooks, parsed):
    """The PLAYBOOKS whose every play names only hosts this inventory has none of (a
    Kubernetes playbook on a Slurm site). PARSED gives a playbook's plays. One with a host
    pattern that cannot be read, or no play of its own, is never idle."""
    values = {}
    for host in sorted(config.hosts)[:1]:  # a play's hosts may read hostlist alone (task rule 4)
        values = Values.of(config, host, owner_map)
    out = set()
    for playbook in playbooks:
        plays = parsed(playbook)
        patterns = [str(p["hosts"]) for p in plays or [] if isinstance(p, dict) and "hosts" in p]
        read = [render(p, values) if "{{" in p else p for p in patterns]
        if read and not any(isinstance(p, Unchecked) or someone(config, str(p)) for p in read):
            out.add(playbook)
    return out


def cover(reach, own=None):
    """{host: playbook} for every host some playbook of REACH ({playbook: hosts}) reaches,
    with as few playbooks as it takes: each time the one reaching the most hosts left,
    OWN first among equals, then by name."""
    left, out = set().union(*reach.values()) if reach else set(), {}
    while left:
        best = max(sorted(reach), key=lambda p: (len(reach[p] & left), p == own))
        for host in reach[best] & left:
            out[host] = best
        left -= reach[best]
    return out


def host_playbooks(config, owner_map, playbooks, hosts=None, shared=None):
    """({host: {component: playbook}}, {host: its holds}): each playbook expression resolved
    for each host as its settings give it (left out where it cannot be), and what the site
    holds back there: two clusters of one inventory hold back each its own. A
    shared role ({name: [(playbook, host patterns)]}: the playbooks that pull it in whole)
    takes as few of them as reach every host any of them does (cover()), its own first."""
    out, holds, values_of = {}, {}, {}
    for host in sorted(hosts if hosts is not None else config.hosts):
        values = values_of[host] = Values.of(config, host, owner_map)
        row = {}
        for component, playbook in playbooks.items():
            got = render(playbook, values) if "{{" in str(playbook) else playbook
            if not isinstance(got, Unchecked):
                row[component] = str(got)
        out[host] = row
        held = values.get("deepops_deploy_holds")
        if isinstance(held, dict) and held:
            holds[host] = {str(k): str(v) for k, v in held.items()}
    for name, candidates in (shared or {}).items():
        reach = {
            p: {h for h, values in values_of.items() if any(h in targets(config, t, values) for t in patterns)}
            for p, patterns in candidates
        }  # fmt: skip
        own = next((row.get(name) for row in out.values() if row.get(name)), None)
        for host, playbook in cover({p: hs for p, hs in reach.items() if hs}, own).items():
            out[host][name] = playbook
    return out, holds


def state(config_dir, rev=None, config_rev=None):
    """State for the deepops tree at REV and the config at CONFIG_REV (None: as they
    are on disk)."""
    tree = settings.Tree(ROOT, rev=rev)
    config = settings.Config(settings.site_tree(config_dir, config_rev))
    owner_map = settings.owners(tree, private=True)
    import component_playbooks

    closure = component_source.Closure(tree)
    # The cluster_tools package moves by its own playbook alone; the others only need it.
    shared = {name: closure.shared_playbooks(name) for name in sorted(set(closure.shared) - {PACKAGE_ROLE})}
    playbooks, holds = host_playbooks(
        config, owner_map, component_playbooks.playbooks(tree.root), shared=shared
    )
    named = {p for row in playbooks.values() for p in row.values()}
    states = desired(tree, config, owner_map)
    sources = component_source.Sources(tree, config, owner_map, states).all()
    registry = (component_source._load(tree.text(component_source.MANAGED_FILE)) or {}).get(
        component_source.REGISTRY
    ) or {}
    for host, row in deployed(tree, config, owner_map, playbooks, registry).items():
        states.setdefault(host, {}).update(row)
    return State(
        expected(config, owner_map, expressions(tree)),
        sources,
        playbooks,
        holds,
        states,
        promised(tree, config, owner_map, config_dir),
        component_playbooks.movers(tree.root),
        idle(config, owner_map, named, closure.parsed),
        unported(tree, {c for row in states.values() for c in row}),
        config.in_order,
    )


def moved_states(config_dir, before, after=(None, None)):
    """(state at BEFORE, state at AFTER), each a (rev, config rev) of state(), worked out
    side by side: each is many seconds of one CPU, and neither needs the other."""
    with concurrent.futures.ProcessPoolExecutor(max_workers=1) as other:
        old = other.submit(state, config_dir, *before)
        new = state(config_dir, *after)
        return old.result(), new


def _labels(**labels):
    return ",".join(
        f'{k}="{str(v).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34)).replace(chr(10), chr(92) + "n")}"'
        for k, v in labels.items()
    )


def textfile(current, playbooks):
    """The node_exporter textfile: one series per host and checked component for the
    version, one per host and component for the source (with the playbook that deploys
    it), and the unchecked versions named in comments with their reasons. The same
    checkouts give the same text: a converged prometheus.yml rerun changes nothing."""
    unchecked = sorted(
        {(c, str(v)) for row in current.versions.values() for c, v in row.items() if isinstance(v, Unchecked)}
    )
    lines = [
        "# Written by scripts/deepops/component_expected.py (roles/prometheus at each",
        "# prometheus.yml run; scripts/deepops/sync.py after each move of the checkouts).",
    ]
    lines += [f"# Not checked: {c}: {why}" for c, why in unchecked]
    lines += [
        "# HELP deepops_component_expected_version_info The version a host should have of a component (value always 1).",
        "# TYPE deepops_component_expected_version_info gauge",
    ]
    for host, row in sorted(current.versions.items()):
        for component, version in sorted(row.items()):
            if not isinstance(version, Unchecked):
                lines.append(
                    f"deepops_component_expected_version_info{{{_labels(for_host=host, component=component, version=version)}}} 1"
                )
    lines += [
        "# HELP deepops_component_expected_source_info The source digest a deploy of a component to a host would record (value always 1).",
        "# TYPE deepops_component_expected_source_info gauge",
    ]
    for host, row in sorted(current.sources.items()):
        for component, source in sorted(row.items()):
            labels = {"for_host": host, "component": component, "source": source}
            playbook = current.playbooks.get(host, {}).get(component) or playbooks.get(component)
            if playbook and "{{" not in playbook:
                labels["playbook"] = playbook
            lines.append(f"deepops_component_expected_source_info{{{_labels(**labels)}}} 1")
    lines += [
        "# HELP deepops_component_expected_state_info The state a deploy gives a component on a host: present, absent, kept, unmanaged or if-hardware (value always 1).",
        "# TYPE deepops_component_expected_state_info gauge",
    ]
    for host, row in sorted(current.states.items()):
        for component, wanted in sorted(row.items()):
            lines.append(
                f"deepops_component_expected_state_info{{{_labels(for_host=host, component=component, state=wanted)}}} 1"
            )
    lines += [
        "# HELP deepops_component_held_info A component or role the site holds back from a deploy on a host (deepops_deploy_holds), with why (value always 1).",
        "# TYPE deepops_component_held_info gauge",
    ]
    for host, row in sorted(current.holds.items()):
        for name, reason in sorted(row.items()):
            lines.append(
                f"deepops_component_held_info{{{_labels(for_host=host, component=name, reason=reason)}}} 1"
            )
    lines += [
        "# HELP deepops_component_unported_info A component whose role is not ported to a platform yet (deepops_platforms pending; value always 1).",
        "# TYPE deepops_component_unported_info gauge",
    ]
    for platform, names in sorted(current.unported.items()):
        lines += [
            f"deepops_component_unported_info{{{_labels(platform=platform, component=c)}}} 1" for c in names
        ]
    for name, rows in sorted(current.promises.items()):
        lines += [f"# HELP {name} {PROMISED[name][0]}", f"# TYPE {name} gauge"]
        lines += [f"{name}{{{_labels(**labels)}}} {number}" for labels, number in rows]
    return "\n".join(lines) + "\n"


def expected_path(config_dir):
    """Where the expected component state goes on this machine (component_expected_dir
    and component_expected_file, resolved as for this host when the inventory names it,
    else as for its first host), or None when that needs what only a run knows."""
    tree = settings.Tree(ROOT)
    owner_map = settings.owners(tree, private=True)
    config = settings.Config(settings.site_tree(config_dir))
    here = socket.gethostname().split(".")[0]
    hosts = sorted(config.hosts)
    host = here if here in config.hosts else (hosts[0] if hosts else None)
    values = (
        Values.of(config, host, owner_map)
        if host
        else Values((name, owner.value) for name, owner in owner_map.items())
    )
    out = render("{{ component_expected_dir }}/{{ component_expected_file }}", values)
    return None if isinstance(out, Unchecked) else Path(out)


def write(path, text):
    """TEXT into PATH atomically (node_exporter never reads half a file)."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def changes(before, after, hosts=()):
    """{host: [(component, before, after)]} for each checked version that differs, in the
    order of HOSTS (State.hosts)."""
    out = {}
    for host in sorted(set(before) | set(after), key=lambda h: settings.order_key(h, hosts)):
        b, a = before.get(host, {}), after.get(host, {})
        rows = [
            (c, b.get(c), a.get(c))
            for c in sorted(set(b) | set(a))
            if not isinstance(a.get(c), Unchecked) and b.get(c) != a.get(c)
        ]
        if rows:
            out[host] = rows
    return out


def moved(before, after, hosts=()):
    """{host: [component]} whose source digest differs (a host or component new on the
    AFTER side counts: nothing deployed it from these checkouts)."""
    out = {}
    for host, row in sorted(after.items(), key=lambda r: settings.order_key(r[0], hosts)):
        old = before.get(host, {})
        names = [c for c, digest in sorted(row.items()) if old.get(c) != digest]
        if names:
            out[host] = names
    return out


def describe(found, sources, playbooks, per_host=None, holds=None, first=(), nowhere=(), hosts_order=()):
    """Lines saying which hosts' expected versions and sources moved, and which
    playbooks bring them level. FOUND: changes(); SOURCES: moved(); PER_HOST: each
    host's own playbook of a component ({host: {component: playbook}}); HOLDS: the
    components the site holds back ({host: {name: reason}}), named apart and never to run; FIRST:
    the playbooks others need run before them, in order; NOWHERE: those with no host here."""
    import component_playbooks

    lines, needed, wanted = [], set(), set()
    per_host, holds = per_host or {}, holds or {}
    if found:
        lines.append("component versions the checkouts now expect:")
        groups = {}
        for host, rows in found.items():
            groups.setdefault(tuple(rows), []).append(host)
        for rows, hosts in groups.items():
            lines.append(f"  {', '.join(hosts)}:")
            for component, b, a in rows:
                lines.append(f"    {component}: {b or '-'} -> {a or '-'}")
                needed.add(component)
                wanted |= {(h, component) for h in hosts}
    if sources:
        lines.append("components whose code or config changed (ComponentNotDeployed until deployed):")
        groups = {}
        for host, names in sources.items():
            groups.setdefault(tuple(names), []).append(host)
        for names, hosts in groups.items():
            lines.append(f"  {', '.join(hosts)}: {', '.join(names)}")
            needed.update(names)
            wanted |= {(h, c) for h in hosts for c in names}
    if not lines:
        return ["components: no host's expected version or source changed"]

    def playbook(host, component):
        found = per_host.get(host, {}).get(component) or playbooks.get(component)
        return found if found and "{{" not in found else None

    held = {(h, c) for h, c in wanted if c in holds.get(h, {})}
    runs = {playbook(h, c) for h, c in wanted - held if playbook(h, c)} - set(nowhere)
    runs = [p for p in first if p in runs] + sorted(runs - set(first))
    if runs:
        lines.append("  run, to deploy them:")
        lines += [f"    uv run ansible-playbook -K {p}" for p in runs]
        lines.append("  or, with everything else that is behind: uv run scripts/deepops/deploy.py")
    if held:
        lines.append("  held back by the site (deepops_deploy_holds), not to run now:")
        lines += [
            f"    {line}"
            for line in component_playbooks.held_lines(
                holds, per_host or holds, {c for _, c in held}, hosts=hosts_order
            )
        ]
    rest = sorted({c for _, c in wanted - held if not any(playbook(h, x) for h, x in wanted if x == c)})
    if rest:
        lines.append(f"  and the playbooks that apply: {', '.join(rest)}")
    return lines


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--config", default=os.environ.get("DEEPOPS_CONFIG_DIR", str(ROOT / "config")))
    sub = parser.add_subparsers(dest="command", required=True)
    tf = sub.add_parser("textfile", help="the textfile metrics, on stdout")
    tf.add_argument("--out", help="write them to this file instead (atomically)")
    ch = sub.add_parser("changes", help="hosts whose expected versions or sources changed since a revision")
    ch.add_argument("--from", dest="from_rev", required=True, help="the deepops revision to compare with")
    ch.add_argument("--config-from", help="the config revision to compare with (default: as it is)")
    args = parser.parse_args(argv)
    import component_playbooks

    playbooks = component_playbooks.playbooks()
    if args.command == "textfile":
        text = textfile(state(args.config), playbooks)
        if args.out:
            write(args.out, text)
        else:
            sys.stdout.write(text)
        return 0
    before, after = moved_states(args.config, (args.from_rev, args.config_from))
    print("\n".join(report(before, after, playbooks)))
    return 0


def report(before, after, playbooks):
    """describe() of what moved from BEFORE to AFTER (two State), after the expressions
    that fail in AFTER (broken())."""
    return broken(after) + describe(changes(before.versions, after.versions, after.hosts),
                                    moved(before.sources, after.sources, after.hosts),
                                    playbooks, after.playbooks, after.holds, after.first, after.nowhere, after.hosts)  # fmt: skip


def broken(current):
    """A line per component whose expected version fails to render (Broken), with the
    hosts and the reason."""
    found = {}
    for host, row in sorted(current.versions.items(), key=lambda r: settings.order_key(r[0], current.hosts)):
        for component, version in row.items():
            if isinstance(version, Broken):
                found.setdefault((component, str(version)), []).append(host)
    return [
        f"components: {c}: no expected version on {', '.join(hosts)}, {why}: fix it, it is not checked"
        for (c, why), hosts in sorted(found.items())
    ]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
