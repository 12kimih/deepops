"""Facts read whole, or not at all (controller side: plugins/action gather_facts, read_facts).

Ansible's setup module catches any error of one of its collectors, writes it to stderr and
succeeds without that collector's facts (module_utils/facts/ansible_collector.py). The
network collector raises one, `int(None)`, when an interface goes away while it reads it
(facts/network/linux.py, the mtu and the flags; ansible's development branch has the same on
2026-12-28, and no report of it was found): a container that stops is enough. Every network fact
of the host is gone then, and what is made of them, /etc/hosts or the MACs a firewall holds to,
is made without the host's addresses. 3 of 9512 reads while one veth pair came and went, none
of 2631 at rest.

So the error is what tells a torn read, and it is read again. A part that is merely empty tells
nothing: a host may have no route, and an image no `ip`. Where every read fails in some collector,
the host is refused only without a part of NEEDED; for another it goes on with a warning.
"""

from __future__ import annotations

import functools
import re

TRIES = 3
# The parts without which a role does the wrong thing and does not notice, by the collector of each:
# the fact it always gives, and who stands on it (tests/facts holds the names to the tree). Not
# here: hardware, whose sizes and counts the roles read without a default, so they stop themselves;
# local, which gives nothing on a host without fact scripts and says itself which of them failed.
NEEDED = {
    "distribution": ("distribution", "roles/platforms: whether any role may run there"),
    "platform": ("architecture", "roles/package_repos: the packages of which architecture"),
    "network": (
        "interfaces",
        "roles/deepops_hosts, roles/ingress_policy: the addresses and MACs of the hosts",
    ),
    "selinux": ("selinux", "roles/deepops_paths: whether files are given their contexts"),
}
# What setup reads whatever it is asked, but for !min (ansible/modules/setup.py).
MINIMAL = frozenset(
    ("apparmor", "caps", "cmdline", "date_time", "distribution", "dns", "env", "fips", "local", "lsb",
     "pkg_mgr", "platform", "python", "selinux", "service_mgr", "ssh_pub_keys", "user")
)  # fmt: skip
# repr() of an exception, a line of its own: TypeError("int() argument must be ...").
ERROR = re.compile(r"(?m)^[A-Za-z_][A-Za-z0-9_.]*\(.*\)$")


@functools.cache
def _collectors():
    """({a name gather_subset may have: the collectors of it}, their aliases)."""
    from ansible.module_utils.facts import collector, default_collectors

    found = collector.find_collectors_for_platform(
        default_collectors.collectors, [{"system": "Linux"}, {"system": "Generic"}]
    )
    names, aliases = collector.build_fact_id_to_collector_map(found)
    return names, aliases


def asked(subset):
    """The parts of NEEDED a read with gather_subset SUBSET asks for."""
    from ansible.module_utils.facts import collector

    names, aliases = _collectors()
    subset = [x.strip() for x in subset.split(",")] if isinstance(subset, str) else list(subset or ["all"])
    chosen = collector.get_collector_names(
        valid_subsets=frozenset(names), minimal_gather_subset=MINIMAL, gather_subset=subset, aliases_map=aliases,
        platform_info={"system": "Linux"},
    )  # fmt: skip
    parts = {found.name for name in chosen for found in names.get(name, ())}
    return [part for part in NEEDED if part in parts]


class WholeFacts:
    """Mixed into an action that runs the setup module, before ActionBase."""

    _torn = ()

    def _low_level_execute_command(self, *args, **kwargs):
        result = super()._low_level_execute_command(*args, **kwargs)
        self._torn += tuple(ERROR.findall(result.get("stderr") or ""))
        return result

    def whole(self, read):
        """READ()'s result, a task's, once no collector failed in it: read again where one did.
        Where one does TRIES times the host is refused with the collector's own words if a part of
        NEEDED is missing of those asked for, and warned of if not."""
        for _ in range(TRIES):
            self._torn = ()
            result = read()
            if not self._torn or result.get("failed") or result.get("unreachable"):
                return result
        facts, args = result.get("ansible_facts") or {}, self._task.args
        said = f"{TRIES} reads running failed in part with {'; '.join(dict.fromkeys(self._torn))}"
        missing = [] if args.get("filter") else [
            f"{part} ({NEEDED[part][1]})" for part in asked(args.get("gather_subset"))
            if f"ansible_{NEEDED[part][0]}" not in facts and NEEDED[part][0] not in facts
        ]  # fmt: skip
        if missing:
            msg = f"The host's facts are not whole: {said}, and what is missing is needed: {', '.join(missing)}."
            return {"failed": True, "changed": False, "msg": msg}
        warning = f"The host's facts are not whole: {said}. No role goes wrong unnoticed without that part."
        return {**result, "warnings": [*(result.get("warnings") or []), warning]}
