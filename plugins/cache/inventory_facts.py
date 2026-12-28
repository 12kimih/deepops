"""inventory_facts: facts are read from a host in the run that uses them; between runs only
what a run needs of hosts it does not contact is kept.

ansible.cfg gathers with `gathering = smart`, once per host and run. Over Ansible's own
jsonfile cache that was once per host and day: "now", the component record, accounts,
packages, MACs and mounts were up to 24 hours old in every later run (a backup named by
the cached clock replaced the one before it). Here the mark that says "already gathered"
is never kept, so every run reads its own hosts: about 3 s for nine of them at once.

Kept on disk, for a run limited to some hosts (-l) or one that contacts none
(scripts/deepops/settings.py diff, playbooks/slurm-cluster/slurm-conf-compare.yml): what
a host is (KEEP: its names, system, addresses), what its hardware measures and the
record of its last deploy (KEEP_LOCAL). Nothing else: no time, no MAC, no component
record, no account. What must be true of another host now is read from it,
by a delegated task.

In memory two things nobody reads there are left out (slim), as Ansible copies every fact
of a host again for each of its tasks. The component record, 60 KB of the local facts, is its
packages and their owners alone, which every install asks (plugins/action/repo_package.py,
the packages held back): whoever needs more reads the file, which the run has changed since
(roles/component_record tasks_from read). And a network card has no list of its offload
features, 2 KB each.

Only for the inventory Ansible is configured with (ansible.cfg, ANSIBLE_INVENTORY): a
run given another one with -i (a test's, a scratch play's) neither reads nor writes the
files, where test hosts once sat beside the site's.

Being the first thing of this repository every command loads, it also makes Ansible's
copies of the files it reads cheap (scripts/deepops/uncopied_constants.py), and a role's
variables, which it puts together for every host of every task (kept_variables.py).
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from ansible import constants as C
from ansible import context
from ansible.plugins.cache import BaseFileCacheModule

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "deepops"))
import kept_variables  # noqa: E402
import uncopied_constants  # noqa: E402

uncopied_constants.apply()
kept_variables.apply()

DOCUMENTATION = """
name: inventory_facts
short_description: facts in memory, and on disk what a run needs of hosts it does not contact
description:
  - Facts live in memory for the run, as with the memory plugin; a few that only change
    with the host itself are kept as JSON files between runs.
options:
  _uri:
    required: true
    description: Directory the files are kept in
    type: path
    env:
      - name: ANSIBLE_CACHE_PLUGIN_CONNECTION
    ini:
      - key: fact_caching_connection
        section: defaults
  _prefix:
    default: ""
    description: Prefix of the files' names
    env:
      - name: ANSIBLE_CACHE_PLUGIN_PREFIX
    ini:
      - key: fact_caching_prefix
        section: defaults
  _timeout:
    default: 86400
    description: Seconds after which a file is no longer read (0, never)
    type: integer
    env:
      - name: ANSIBLE_CACHE_PLUGIN_TIMEOUT
    ini:
      - key: fact_caching_timeout
        section: defaults
"""

KEEP = re.compile(
    r"ansible_(hostname|fqdn|nodename|domain|architecture|machine|system|os_family|distribution(_\w+)?"
    r"|pkg_mgr|service_mgr|virtualization_type|memtotal_mb|interfaces|default_ipv[46]|all_ipv[46]_addresses)"
)
KEEP_LOCAL = (
    "gpus",
    "bmc",
    "infiniband",
    "job_scratch",
    "memory",
    "topology",
    "power_rating",
    "deepops_deploy",
)
KEEP_INTERFACE = ("device", "ipv4", "ipv4_secondaries", "ipv6")
RECORD = "deepops_components"


def kept(facts):
    """What of one host's FACTS outlives the run."""
    out = {name: value for name, value in facts.items() if KEEP.fullmatch(name)}
    for name in ("ansible_default_ipv4", "ansible_default_ipv6"):
        if isinstance(out.get(name), dict):
            out[name] = {k: v for k, v in out[name].items() if k != "macaddress"}
    for interface in facts.get("ansible_interfaces") or ():
        name = "ansible_" + re.sub(r"[-:.]", "_", interface)
        if isinstance(facts.get(name), dict):
            out[name] = {k: v for k, v in facts[name].items() if k in KEEP_INTERFACE}
    local = facts.get("ansible_local")
    if isinstance(local, dict) and any(name in local for name in KEEP_LOCAL):
        out["ansible_local"] = {name: local[name] for name in KEEP_LOCAL if name in local}
    return out


def slim(facts):
    """One host's FACTS without what no task reads of them; as they are where there is none."""
    out = {}
    for name, value in facts.items():
        if name == "ansible_local" and isinstance(value, dict) and isinstance(value.get(RECORD), dict):
            if isinstance(items := value[RECORD].get("items"), dict):
                packages = {item: owners for item, owners in items.items() if item.startswith("package:")}
                out[name] = {**value, RECORD: {"items": packages}}
        elif name.startswith("ansible_") and isinstance(value, dict) and "features" in value:
            out[name] = {k: v for k, v in value.items() if k != "features"}
    return {**facts, **out} if out else facts


def configured_inventory():
    """Whether this run's inventory is the one Ansible is configured with, or part of it."""

    def real(sources):
        return {s if "," in s else os.path.realpath(s) for s in sources or ()}

    used = real(context.CLIARGS.get("inventory"))
    return bool(used) and used <= real(C.DEFAULT_HOST_LIST)


class CacheModule(BaseFileCacheModule):
    _persistent = False  # in memory as they are: no JSON of every fact at every read

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._written = {}
        self._on_disk = configured_inventory()

    def get(self, key):
        if key not in self._cache and not self._on_disk:
            raise KeyError(key)
        return super().get(key)

    def contains(self, key):
        return key in self._cache or (self._on_disk and bool(super().contains(key)))

    def keys(self):
        return list({*self._cache, *(super().keys() if self._on_disk else ())})

    def delete(self, key):
        self._written.pop(key, None)
        if self._on_disk:
            super().delete(key)
        else:
            self._cache.pop(key, None)

    def set(self, key, value):
        """In memory, slim; on disk what is kept of it, when that changed in this run."""
        value = slim(value)
        self._cache[key] = kept_variables.Facts(value)
        if not self._on_disk:
            return
        text = json.dumps(kept(value), default=str, sort_keys=True)
        if text not in ("{}", self._written.get(key)):
            super().set(key, value)
            self._written[key] = text

    def _load(self, filepath):
        return kept(json.loads(Path(filepath).read_text(encoding="utf-8")))

    def _dump(self, value, filepath):
        Path(filepath).write_text(json.dumps(kept(value), default=str, sort_keys=True), encoding="utf-8")
