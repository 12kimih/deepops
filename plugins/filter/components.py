"""Each host's desired component states, from one registry (docs/deepops/component-state.md).

    deepops_component_registry:          # roles/deploy_defaults/vars/main.yml
      rsyslog_server:
        rules:                           # present when any rule holds
          - {switch: "{{ slurm_enable_rsyslog_server }}", group: slurm-master, first: true}
          - {switch: "{{ kube_enable_rsyslog_server }}", group: kube_control_plane, first: true}
        needs: []                        # components a present one makes present
        removal: explicit                # optional: never removed by a switch or group
        role: prometheus-node-exporter   # optional: the role, where it is not the key
        managed: "{{ docker_install }}"  # optional: false leaves it to the site (kept)
        retired: "why, since when"       # optional: absent everywhere (no rules, no needs)
        user: [enroot_import, ...]       # the user-path steps proving it, or false
                                         # (scripts/validation/user_paths_coverage.py)
        hardware: gpus                   # optional: present only on a host that has it
        not_with: [rsyslog_server]       # optional: never where one of these is present

A component whose managed is false is the site's own (Docker on DGX OS, say): the map
says unmanaged everywhere, whatever wants it, and every phase passes kept to its role.

The key is the component's variable prefix (<key>_state, <key>_items,
deepops_components.<key>); role names its role directory where that differs.

A rule holds when its switch is on and the host is in its group (only the group's first
host with first: true; with first: cluster, the group's first host in each Slurm cluster;
with first: lone, those of the group that are each a Slurm cluster by itself;
with first: failover, those of the group the failover group lists, every one ready to take
over a one-host service (its target runs on one at a time, roles/failover_lease), or the
first without any; first in failover order, deepops_machines.FAILOVER,
CLUSTERS, the Slurm hosts by cluster, slurm_clusters: what one cluster has once,
such as its node recovery or its software tree, where an inventory holds several). Rules of both deploys sit side by side, so a host in the Slurm
and the Kubernetes deploy keeps what either wants. A component another present
component needs is present too.

A component with hardware: (one of HARDWARE) is present only on a host whose own facts
(roles/facts) say it has that hardware: an exporter of GPUs or of a BMC has nothing to
export elsewhere, and a host its role skipped while Prometheus still scraped it was an
exporter down forever. The facts are the host's (FACTS, its ansible_local), so every
reader of the map (the role's state, Prometheus's targets) agrees on one answer: a reader
on another host (component_hosts) takes them as a run read them from each host
(roles/peer_read), never from hostvars, which hold another host's facts only when the run
contacted it or the fact cache kept them. A run limited with -l, or one after the cache's
day, saw no GPUs and no BMC on the hosts it left out, and Prometheus stopped scraping
their DCGM and IPMI exporters.

A component with not_with: is absent on a host where any component it names is present
(the log client on the log server itself, which would forward its lines to itself).

A component with removal: explicit (the driver, authentication, Slurm, MUNGE, the NFS
server: removing them reboots nodes, locks users out or hangs every NFS client) is
never removed because a rule stopped holding: it is kept (its role does nothing) unless
the site names it in deepops_component_removals, which makes it absent on every host no
rule wants it on (and present where one does).

A retired component (retired: says why and since when) is a code fact, not a site
choice: it is absent on every host, whatever removal says, so its role's absent path
runs everywhere it may have run, adopting what deployments before component records
left; where its role is still pending it never ran, so it is kept there. Only a
component the site manages (managed false) stays unmanaged. It has no rules or needs and
nothing needs it; a deploy imports its play in the removal phase only. Once every site
has converged, one commit deletes its entry, role and play.

"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
from deepops_bool import to_bool  # noqa: E402
from deepops_machines import FAILOVER, failover_order, machines  # noqa: E402


# What a component's hardware: names, as a host's ansible_local facts (roles/facts) show it.
HARDWARE = {
    # gpus.fact: the NVIDIA GPUs on the PCI buses, whether or not a driver has them.
    "gpus": lambda local: int((local.get("gpus") or {}).get("count") or 0) > 0,
    # bmc.fact: a BMC the firmware declares (SMBIOS type 38, ACPI SPMI) or the kernel drives.
    "bmc": lambda local: (local.get("bmc") or {}).get("present") is True,
    # infiniband.fact: an InfiniBand adapter (PCI class 0x0207) on the PCI buses.
    "infiniband": lambda local: (local.get("infiniband") or {}).get("present") is True,
}


def hardware_known(local):
    """Whether a host's ansible_local LOCAL holds every hardware fact HARDWARE reads. Facts
    gathered before one of them existed lack it, and a lacking fact is unknown, never
    "none": 2026-12-14, a node image built on such cached facts read no InfiniBand on
    nodes that all had it, and left out the RDMA userspace that gives them IPoIB."""
    return isinstance(local, dict) and all(name in local for name in HARDWARE)


def hardware_lacking(needs, local):
    """{component: {kind, fact}} for those of NEEDS ({component: a kind of HARDWARE}) whose
    hardware a host with the ansible_local LOCAL lacks, with its fact as it reads. One whose
    fact is not there is left out: what the host has is not known."""
    return {
        name: {"kind": kind, "fact": local[kind]}
        for name, kind in (needs or {}).items()
        if kind in (local or {}) and not HARDWARE[kind](local)
    }


def nodes_hardware(nodes):
    """The hardware facts (HARDWARE's) of an image that NODES boot ({node: its
    ansible_local}): what any of them has, so a component one of them needs is in the
    image (roles/facts). GPUs: the most any node has, and every PCI device ID among
    them (the driver's generation check reads them), the most NVSwitches, and bridges to
    them, any node has (Fabric Manager); a BMC, and an InfiniBand adapter, where any node has one. A node
    whose facts lack one (hardware_known) is refused: what it has is not known."""
    unknown = sorted(str(name) for name, n in (nodes or {}).items() if not hardware_known(n))
    if unknown:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(
            f"nodes_hardware: the facts of {', '.join(unknown)} lack some of {', '.join(HARDWARE)}: "
            "gather them again (include the nodes in the run)"
        )
    locals_ = list((nodes or {}).values())
    gpus = [n.get("gpus") or {} for n in locals_]
    ids = []
    for g in gpus:
        ids += [i for i in g.get("device_ids") or [] if i not in ids]
    return {
        "gpus": {
            "count": max([int(g.get("count") or 0) for g in gpus] or [0]),
            "device_ids": ids,
            "nvswitches": max([int(g.get("nvswitches") or 0) for g in gpus] or [0]),
            "nvlink_bridges": max([int(g.get("nvlink_bridges") or 0) for g in gpus] or [0]),
        },
        "bmc": {"present": any((n.get("bmc") or {}).get("present") is True for n in locals_)},
        "infiniband": {"present": any((n.get("infiniband") or {}).get("present") is True for n in locals_)},
    }


def has_hardware(facts, name):
    """Whether a host's ansible_local FACTS show hardware NAME (HARDWARE)."""
    return HARDWARE[name](facts if isinstance(facts, dict) else {})


def _on(value, where):
    """A switch as Ansible's bool filter reads it; any other value is refused, never
    read as off (off removes an implicit-removal component from the host)."""
    try:
        return to_bool(value.strip() if isinstance(value, str) else value, strict=True)
    except ValueError as e:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"invalid component registry: {where}: {e}") from None


def check(registry, roles=None, names=None):
    """Problems in a registry, as messages; empty means valid. With ROLES (the roles
    directory), each component's role must be there too. NAMES: of these components alone."""
    problems = []
    for name in (registry or {}) if names is None else names:
        c = registry[name]
        for i, rule in enumerate((c or {}).get("rules") or []):
            if not isinstance(rule, dict) or "switch" not in rule or not rule.get("group"):
                problems.append(f"{name}.rules[{i}]: needs switch and group")
            elif rule.get("first", False) not in (True, False, "cluster", "lone", "failover"):
                problems.append(f"{name}.rules[{i}]: first is true, cluster, lone or failover")
        for need in (c or {}).get("needs") or []:
            if need not in registry:
                problems.append(f"{name}.needs: unknown component {need}")
        if cycle := _cycle(registry, name):
            problems.append(f"{name}.needs: a cycle, {' -> '.join(cycle)}")
        if (c or {}).get("removal", "implicit") not in ("implicit", "explicit"):
            problems.append(f"{name}.removal: implicit or explicit")
        if "retired" in (c or {}):
            if not isinstance(c["retired"], str) or not c["retired"].strip():
                problems.append(f"{name}.retired: say why and since when")
            if c.get("rules") or c.get("needs"):
                problems.append(f"{name}.retired: a retired component has no rules or needs")
        retired_needs = [n for n in (c or {}).get("needs") or [] if "retired" in (registry.get(n) or {})]
        if retired_needs and "retired" not in (c or {}):
            problems.append(f"{name}.needs: {', '.join(retired_needs)} is retired")
        for other in (c or {}).get("not_with") or []:
            if other not in registry:
                problems.append(f"{name}.not_with: unknown component {other}")
        for key in ("hardware", "idle_without"):
            if key in (c or {}) and (c or {})[key] not in HARDWARE:
                problems.append(f"{name}.{key}: one of {', '.join(HARDWARE)}")
        if {"hardware", "idle_without"} <= set(c or {}):
            problems.append(f"{name}: hardware makes it absent without, idle_without leaves it: not both")
        if roles and not (Path(roles) / component_role(registry, name)).is_dir():
            problems.append(f"{name}.role: no role {component_role(registry, name)}")
    return problems


def _cycle(registry, name):
    """The way from component NAME through what it needs back to itself, or None."""
    ways, seen = [[name]], set()
    while ways:
        way = ways.pop()
        for need in (registry.get(way[-1]) or {}).get("needs") or []:
            if need == name:
                return [*way, name]
            if need not in seen:
                seen.add(need)
                ways.append([*way, need])
    return None


def component_role(registry, name):
    """The role directory of component NAME: its role, else its key."""
    return (registry[name] or {}).get("role") or name


def first_hosts(members, first, clusters, where, groups=None):
    """Of MEMBERS (a group's machines in failover order), those a rule's FIRST keeps: all
    (none), the first (true), those the failover group of GROUPS lists, else the first
    (failover), the first in each of CLUSTERS (cluster), members of no cluster counting
    as one more, or those that are all of their cluster (lone). Refused without CLUSTERS: a caller that forgets them would take the first
    of the inventory for every cluster."""
    if not first:
        return members
    if first == "failover":
        listed = set((groups or {}).get(FAILOVER) or ())
        return [h for h in members if h in listed] or members[:1]
    if first not in ("cluster", "lone"):
        return members[:1]
    if clusters is None:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"{where}: a rule with first: {first} needs clusters (slurm_clusters)")
    if first == "lone":
        return [h for h in members if [h] in [list(c) for c in clusters]]
    groups = [list(c) for c in clusters] + [[h for h in members if not any(h in c for c in clusters)]]
    return [h for c in groups for h in [m for m in members if m in c][:1]]


def _refuse_problems(registry, removals, names=None):
    problems = check(registry, names=names)
    # The list is cluster-wide: a named component goes where no rule wants it and stays
    # where one does. Naming one that is not removal: explicit would mean nothing.
    problems += [
        f"deepops_component_removals: {r} is not a component with removal: explicit"
        for r in removals
        if (registry.get(r) or {}).get("removal") != "explicit"
    ]
    if problems:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError("invalid component registry:\n  " + "\n  ".join(problems))


def _wanted(registry, names, groups, clusters):
    """{name: the set of hosts some rule of it whose switch is on names} for NAMES. A switch
    is a template: read once here, whatever number of hosts is asked about."""
    out = {}
    for name in names:
        out[name] = set()
        for rule in (registry[name] or {}).get("rules") or []:
            # A node image is a member as its nodes are; never a group's first machine.
            members = (
                first_hosts(
                    failover_order(machines(groups, rule["group"]), groups),
                    rule["first"],
                    clusters,
                    f"{name}.rules",
                    groups,
                )
                if rule.get("first")
                else list(groups.get(rule["group"]) or [])
            )
            if _on(rule["switch"], f"{name}.rules switch"):
                out[name].update(members)
    return out


def _present(registry, wanted, host, facts):
    """The components present on HOST, of those WANTED (_wanted) speaks for."""
    present = {name for name, hosts in wanted.items() if host in hosts}
    if facts is not None:
        present = {
            n
            for n in present
            if "hardware" not in (registry[n] or {}) or has_hardware(facts, registry[n]["hardware"])
        }
    present = {n for n in present if not set((registry[n] or {}).get("not_with") or []) & present}
    todo = list(present)
    while todo:
        for need in (registry[todo.pop()] or {}).get("needs") or []:
            if need not in present:
                present.add(need)
                todo.append(need)
    return present


def _state(registry, name, present, removals, pending):
    def never_ran():
        return pending == "all" or (registry[name] or {}).get("role", name) in (pending or ())

    if not _on((registry[name] or {}).get("managed", True), f"{name}.managed"):
        return "unmanaged"
    if "retired" in (registry[name] or {}):
        return "kept" if never_ran() else "absent"
    if name in present:
        return "present"
    if (registry[name] or {}).get("removal") == "explicit" and name not in removals:
        return "kept"
    if never_ran():
        return "kept"
    return "absent"


def components_desired(registry, groups, host, removals=(), facts=None, pending=(), clusters=None):
    """component -> present, absent or kept for HOST; REMOVALS names the explicit-removal
    components the site wants absent; FACTS is the host's ansible_local, which a
    component's hardware: is read from. Without FACTS (a reader that has none,
    scripts/deepops/component_expected.py) hardware is not read: such a reader must not
    take the state of a component that names it. PENDING names the roles not yet ported
    to the host's platform, or is 'all' (platform_pending_roles): such a role never ran
    there (roles/platforms stops it), so it has nothing there to remove, and a component
    of it the host should not have is kept rather than absent. One it should have stays
    present, and the role's platform check stops the play."""
    _refuse_problems(registry, removals)
    present = _present(registry, _wanted(registry, registry, groups, clusters), host, facts)
    return {name: _state(registry, name, present, removals, pending) for name in registry}


def component_desired(registry, component, here):
    """components_desired's word for COMPONENT alone, by the rules that bear on it (_bearing_on);
    HERE: its other arguments, by their names (deepops_component_here). Every mention of one
    component worked out the whole map, 0.3 s for each host: twenty minutes of a deploy's
    processor time on 31 hosts (2026-12-28)."""
    if component not in registry:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"component_desired: the registry has no component {component}")
    bearing = _bearing_on(registry, component)
    _refuse_problems(registry, here["removals"], bearing)
    wanted = _wanted(registry, bearing, here["groups"], here["clusters"])
    present = _present(registry, wanted, here["host"], here["facts"])
    return _state(registry, component, present, here["removals"], here["pending"])


def component_role_acts(components, registry, role):
    """Whether ROLE has anything to do on the host of COMPONENTS (its components_desired):
    a role no component names (deepops_managed_roles) always has; one a component names
    has where one of its components is present or absent, not kept or unmanaged."""
    names = [n for n, c in registry.items() if (c or {}).get("role", n) == role]
    return not names or any(components.get(n) in ("present", "absent") for n in names)


PHASES = ("converge", "install", "remove", "require")


def component_phase(state, phase="converge"):
    """What a play does with a component in PHASE: converge applies the desired state,
    install only installs (an absent component waits for remove), remove only removes
    (a deploy runs it last, in reverse dependency order). require installs it whatever
    the map says, for a playbook that needs it on its own hosts (ngc-ready-server.yml).
    A component the site manages (unmanaged) is kept in every phase; kept means do
    nothing."""
    if phase not in PHASES:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"deepops_phase must be one of {', '.join(PHASES)}, not {phase}")
    if phase == "install" and state == "absent":
        return "kept"
    if phase == "remove" and state != "absent":
        return "kept"
    if state == "unmanaged":
        return "kept"
    if phase == "require":
        return "present"
    return state


def components_order(registry):
    """The registry's components with every one after what it needs (removal runs in
    the reverse); fails on a cycle."""
    order, state = [], {}

    def visit(name, path):
        if state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            from ansible.errors import AnsibleFilterError

            raise AnsibleFilterError("component needs form a cycle: " + " -> ".join(path + [name]))
        state[name] = "visiting"
        for need in (registry[name] or {}).get("needs") or []:
            visit(need, path + [name])
        state[name] = "done"
        order.append(name)

    for name in registry:
        visit(name, [])
    return order


def _bearing_on(registry, component):
    """The components whose rules can make COMPONENT present or keep it away: itself, those
    that need it, to any depth, and what each of them is not_with."""
    needed_by = {}
    for name, c in registry.items():
        for need in (c or {}).get("needs") or []:
            needed_by.setdefault(need, []).append(name)
    found, todo = set(), [component]
    while todo:
        name = todo.pop()
        if name not in found:
            found.add(name)
            todo += needed_by.get(name, ())
    return found | {other for name in found for other in (registry[name] or {}).get("not_with") or []}


def component_hosts(registry, groups, component, facts=None, unknown="absent", clusters=None):
    """The machines where a rule wants COMPONENT (present), in failover order, so the first of
    them is the one that acts first or alone: never a node image, whose nodes are the hosts. What another
    host serves or watches follows the same map: Prometheus scrapes each exporter there.
    One a rule does not want may still be there, left alone (kept: removal is explicit), or
    never have been: only the host's own record says which (roles/component_record).
    A component with hardware: needs FACTS, {host: its ansible_local} as this run read
    them from each host (roles/peer_read: never another host's hostvars, which hold only
    what a run limited with -l, or the fact cache, happened to keep). A host whose
    hardware is unknown (not read, or read without every hardware fact: hardware_known)
    counts as without it, or with UNKNOWN "present" as with every kind: the hosts it
    would be on if it had the hardware, for a caller that keeps what it knew of them.

    The same answer as components_desired of each host, worked out once: only the rules
    that bear on COMPONENT, for every host together. Ansible works a variable out again
    at each mention, some settings name this one five times, and the whole map for each
    of 31 hosts took 0.3 s a mention: a task that named Alertmanager's service took 14 s,
    whatever it did."""
    hosts = failover_order(machines(groups, *groups), groups)
    hardware = "hardware" in (registry.get(component) or {})
    if hardware and facts is None:
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(
            f"component_hosts: {component} depends on each host's hardware: pass the facts read from them"
        )
    if unknown not in ("absent", "present"):
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"component_hosts: unknown is absent or present, not {unknown}")
    every_kind = {"gpus": {"count": 1}, "bmc": {"present": True}, "infiniband": {"present": True}}

    def local(host):
        if not hardware:
            return None
        own = (facts or {}).get(host)
        if hardware_known(own):
            return own
        return every_kind if unknown == "present" else {}

    _refuse_problems(registry, ())
    if component not in registry:
        return []
    wanted = _wanted(registry, _bearing_on(registry, component), groups, clusters)
    return [
        h
        for h in hosts
        if _state(registry, component, _present(registry, wanted, h, local(h)), (), ()) == "present"
    ]


class FilterModule:
    def filters(self):
        return {
            "components_desired": components_desired,
            "component_desired": component_desired,
            "components_order": components_order,
            "component_phase": component_phase,
            "component_role_acts": component_role_acts,
            "nodes_hardware": nodes_hardware,
            "hardware_lacking": hardware_lacking,
            "hardware_known": hardware_known,
            "component_hosts": component_hosts,
        }
