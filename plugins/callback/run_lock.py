"""run_lock: one run that changes hosts at a time per cluster.

Two runs at once interfere: a rolling upgrade rebooted a node while a Slurm deploy was
configuring it, and the deploy lost the node midway (2026-11-23). A run of
ansible-playbook that is not --check holds exclusive, for its whole life, the lock of
its inventory and, when the inventory declares the cluster's system ID
(cluster_info.name), the lock of that cluster in the directory every administrator of
this host shares: a second run stops before its first play and names the run holding
it, whatever account, clone or inventory path it runs from (DEEPOPS_RUN_WAIT: the seconds
it waits for that one to end first; none by default). Every run, previews too,
also holds shared the checkouts locks of what it reads (this clone and the one its
inventory is in), which scripts/deepops/sync.py holds exclusive while it moves them.
Previews (--check), ad-hoc commands and runs against another inventory with no system
ID (molecule's) are not held back; ad-hoc commands take no lock at all. Where the
shared directory is missing or this account cannot use it, the run says so and holds
its own account's locks only. scripts/deepops/deploy_lock.py holds the rest.

ansible.cfg loads this file (callback_plugins = ./plugins/callback); it needs no
enabling.
"""

from __future__ import annotations

import datetime
import getpass
import os
import sys

from ansible import context
from ansible.plugins.callback import CallbackBase
from ansible.template import Templar
from ansible.utils.display import Display

# The locks themselves are scripts/deepops/deploy_lock.py, shared with
# scripts/deepops/sync.py, which must hold the same locks without ansible.
# realpath: the file may be linked into another callback directory (tests do that).
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts", "deepops"))
import deploy_lock  # noqa: E402,F401  (re-exported for tests)
from deploy_lock import LOCKS, acquire, await_lock, lock_path, share_checkouts  # noqa: E402,F401

DOCUMENTATION = """
name: run_lock
type: aggregate
short_description: one run that changes hosts at a time per cluster
description:
  - A run of ansible-playbook without --check holds an exclusive lock on its inventory,
    and on the cluster its inventory declares, for its whole life; a second one stops
    before its first play, naming the holder.
"""

display = Display()
ADHOC = "__adhoc_playbook__"  # the name ansible's ad-hoc CLI gives its playbook


def system_ids(playbook):
    """The system IDs (cluster_info.name, templated) the inventory's hosts declare."""
    plays = playbook.get_plays()
    manager = plays[0].get_variable_manager() if plays else None
    inventory = getattr(manager, "_inventory", None)
    if inventory is None:
        return []
    found = set()
    for host in inventory.get_hosts():
        hostvars = manager.get_vars(host=host, include_hostvars=False)
        info = hostvars.get("cluster_info")
        if isinstance(info, dict) and info.get("name"):
            name = Templar(loader=playbook._loader, variables=hostvars).template(info["name"])
            if name:
                found.add(str(name))
    return sorted(found)


def stop(text):
    display.error(text)
    # Raised past the callback dispatcher, which turns an Exception into a warning.
    raise SystemExit(4)


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "run_lock"
    CALLBACK_NEEDS_ENABLED = False

    def __init__(self):
        super().__init__()
        self._held = None  # held open, and so locked, until the process ends
        self._checkouts = None

    def v2_playbook_on_start(self, playbook):
        if getattr(playbook, "_file_name", "") == ADHOC:
            return
        try:
            self._lock(playbook)
        except OSError as e:  # a lock that cannot be opened holds nothing: no run
            stop(f"The deploy lock could not be taken ({e}): nothing ran.")

    def _lock(self, playbook):
        sources = context.CLIARGS.get("inventory") or ()
        if self._checkouts is None:
            reads = {ROOT} | {deploy_lock.checkout_of(s) for s in sources if os.path.exists(s)}
            # A sync holds them for its moves alone, seconds: waited for, said on screen.
            wait = int(os.environ.get("DEEPOPS_SYNC_WAIT", "60"))
            self._checkouts, moving = share_checkouts(reads - {None}, wait=wait, say=display.display)
            if moving:
                stop(
                    f"The checkouts this run reads are being moved ({'; '.join(moving)}), past the {wait} s"
                    " this run waits: run again once that has ended."
                )
        if self._held is not None or context.CLIARGS.get("check"):
            return
        started = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        holder = f"{getpass.getuser()}, pid {os.getpid()}, since {started}, from {ROOT}: {' '.join(sys.argv)}"
        self._held = []
        # A caller of several runs asks for the wait (scripts/deepops/deploy.py): another such
        # caller's run may slip in between two of them. A run by hand is refused at once.
        patience = int(os.environ.get("DEEPOPS_RUN_WAIT", "0"))
        path = lock_path(sources)
        fd, held_by = await_lock(path, holder, patience, display.display)
        if held_by is not None:
            stop(
                f"Another run against this inventory is under way ({held_by}). Two runs at"
                " once interfere (a reboot in one drops the host from the other): wait"
                f" for it to end, then run again. Previews (--check) take no lock. {path}"
            )
        self._held.append(fd)
        try:
            ids = system_ids(playbook)
        except Exception as e:  # an inventory the run itself will refuse
            display.warning(
                f"run_lock: the cluster's system ID could not be read ({e}); only this account's lock is held."
            )
            return
        if not ids:
            return
        shared, why = deploy_lock.shared_dir()
        if shared is None:
            display.warning(
                f"Only this account's deploy lock is held: {why}. A run under another"
                f" account against {', '.join(ids)} is not seen."
            )
            return
        for system_id in ids:
            path = deploy_lock.cluster_path(system_id, shared)
            fd, held_by = await_lock(path, holder, patience, display.display)
            if held_by is not None:
                stop(
                    f"Another run against {system_id} is under way ({held_by}). Two runs at"
                    " once interfere (a reboot in one drops the host from the other): wait"
                    f" for it to end, then run again. Previews (--check) take no lock. {path}"
                )
            self._held.append(fd)
