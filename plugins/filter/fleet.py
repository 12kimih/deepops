"""fleet_drift: what differs between hosts that should be identical.

    {{ hosts | map('extract', hostvars, 'maintenance_fleet_state') ... }}
    {{ states | fleet_drift }}      states: {host: {"kernel": str,
                                                    "packages": {name: version},
                                                    "sysctl": {name: value},
                                                    "hardware": {"<model>: <setting>": value},
                                                    "model": str, "components": [name],
                                                    "unmeant": [name],
                                                    "nvidia_loaded": str,
                                                    "nvidia_on_disk": str,
                                                    "reboot_pending": str,
                                                    "machine_id": str}}

Nodes upgraded at different times run different kernels and package versions, so a
job behaves differently depending on where it lands, and a fix applied "everywhere"
is not. One line per difference, naming which hosts have which value, in the order STATES
has them (the caller's: slurm_hosts_shown). A package
counts only where it is installed on two or more hosts: a package only one host has
(the controller's database) is a role difference, not drift.

The settings of a machine's firmware and cards (roles/maintenance's hardware-settings.sh:
threads per core, NUMA nodes, the CPU's highest clock, IOMMU, fan mode, the GPUs' ECC and power limit) are compared
the same way, each between the hosts that have that model.

A component deployed on most machines of a model and not on another of them is
missing there: a playbook run by hand (the BMC's) is behind nowhere it never ran, so
deploy.py says nothing of it. One the fewer have is their role in the cluster, and one the
component map keeps off a host (unmeant: deepops_components absent) is none of its: a
controller may be of the login nodes' model.

Equal package versions do not mean equal running code: a host also drifts when it
runs other than what it has installed, a pending reboot (reboot_pending: the
packages that asked for it, or "yes") or an NVIDIA module loaded at another version or
flavor than the one on disk (nvidia_loaded vs nvidia_on_disk, "<version> <open|
proprietary>" from plugins/filter/nvidia.py, "" where none). The loaded
module is compared like a package: between the hosts that have one.

One value must differ instead: /etc/machine-id. Hosts cloned from one image share it
until it is regenerated, and systemd (journald, networkd's DHCP identity, D-Bus) then
takes them for one machine.

    {{ hardware-settings.sh's lines | fleet_hardware }}  -> {"<model>: <setting>": value}
    {{ ansible_facts.packages | fleet_package_versions }}  -> {name: version}

package_facts gives an rpm package's version and release apart (and its epoch), a
Debian package's version whole (its revision in it): the versions compared are the
whole ones, or two builds of one upstream version (1.2-1.el9, 1.2-3.el9) read as equal.
"""


def fleet_package_versions(packages):
    """package_facts' {name: [entries]} -> {name: "v1,v2"}, each entry's whole version."""
    out = {}
    for name, entries in packages.items():
        versions = []
        for e in entries:
            version = str(e.get("version", ""))
            if e.get("release"):
                version = f"{version}-{e['release']}"
            if e.get("epoch"):
                version = f"{e['epoch']}:{version}"
            versions.append(version)
        out[name] = ",".join(versions)
    return out


def fleet_hardware(lines):
    """Lines "<model>: <setting><TAB><value>" -> {"<model>: <setting>": value}."""
    return dict(line.split("\t", 1) for line in lines or [] if "\t" in line)


def _spread(values):
    """{host: value} -> "v1 on h1,h2; v2 on h3", or None when all agree."""
    by_value = {}
    for host, value in values.items():
        by_value.setdefault(str(value), []).append(host)
    if len(by_value) < 2:
        return None
    return "; ".join(
        f"{v} on {','.join(hs)}" for v, hs in sorted(by_value.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    )


def _missing(states):
    """The components most machines of a model have and another of them has not."""
    lines = []
    for model in sorted({s.get("model") for s in states.values() if s.get("model")}):
        alike = {h: s.get("components", []) for h, s in states.items() if s.get("model") == model}
        for name in sorted({n for names in alike.values() for n in names}):
            on = [h for h, names in alike.items() if name in names]
            without = [h for h in alike if h not in on and name not in states[h].get("unmeant", [])]
            if len(on) > len(without) > 0:
                lines.append(f"component {name} of {model}: on {','.join(on)}, not on {','.join(without)}")
    return lines


def fleet_drift(states):
    lines = []
    spread = _spread({h: s.get("kernel", "?") for h, s in states.items()})
    if spread:
        lines.append(f"kernel: {spread}")
    names = sorted({n for s in states.values() for n in s.get("sysctl", {})})
    for name in names:
        spread = _spread({h: s.get("sysctl", {}).get(name, "unset") for h, s in states.items()})
        if spread:
            lines.append(f"sysctl {name}: {spread}")
    for kind, label in (("hardware", "setting of"), ("packages", "package")):
        held = {}
        for host, state in states.items():
            for name, value in state.get(kind, {}).items():
                held.setdefault(name, {})[host] = value
        for name in sorted(held):
            spread = _spread(held[name])
            if spread:
                lines.append(f"{label} {name}: {spread}")
    lines += _missing(states)
    by_id = {}
    for host, state in states.items():
        if state.get("machine_id"):
            by_id.setdefault(state["machine_id"], []).append(host)
    for hosts in (hs for hs in by_id.values() if len(hs) > 1):
        lines.append(
            f"machine-id shared by {','.join(hosts)}: on each but one, "
            "rm /etc/machine-id && systemd-machine-id-setup, then reboot"
        )
    loaded = {h: s["nvidia_loaded"] for h, s in states.items() if s.get("nvidia_loaded")}
    if len(loaded) > 1:
        spread = _spread(loaded)
        if spread:
            lines.append(f"nvidia module loaded: {spread}")
    for host, state in states.items():
        on_disk = state.get("nvidia_on_disk", "")
        if state.get("nvidia_loaded") and on_disk and state["nvidia_loaded"] != on_disk:
            lines.append(f"nvidia module on {host}: {state['nvidia_loaded']} loaded, {on_disk} installed")
        if state.get("reboot_pending"):
            lines.append(f"reboot pending on {host}: {state['reboot_pending']}")
    return lines


class FilterModule:
    def filters(self):
        return {
            "fleet_drift": fleet_drift,
            "fleet_hardware": fleet_hardware,
            "fleet_package_versions": fleet_package_versions,
        }
