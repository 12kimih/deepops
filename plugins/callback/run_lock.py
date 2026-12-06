"""run_lock: one run that changes hosts at a time per inventory.

Two runs at once interfere: a rolling upgrade rebooted a node while a Slurm deploy was
configuring it, and the deploy lost the node midway (2026-11-23). A run of
ansible-playbook that is not --check takes an exclusive lock for its whole life (an
flock, released by the kernel when the process ends, however it ends); a second one
against the same inventory stops before its first play and names the run holding it.
Previews (--check), ad-hoc commands and runs against another inventory (molecule's)
are not held back. Every ansible-playbook run, previews too, also holds the checkouts
lock shared, which scripts/deepops/sync.py holds exclusive while it moves the
checkouts the run reads: a run starting then stops, and sync.py refuses while a run is
under way. Ad-hoc commands take neither. The locks live in the operator's own
~/.cache/deepops/run-locks (0700), like the fact cache: in a directory others can
write, any user could hold one and stop every deploy. A run under another account, or
under sudo with another HOME, holds its own and is not seen.

ansible.cfg loads this file (callback_plugins = ./plugins/callback); it needs no
enabling.
"""

from __future__ import annotations

import datetime
import getpass
import os
import sys

# The lock itself (where it lives, its name, taking it) is scripts/deepops/deploy_lock.py,
# shared with scripts/deepops/sync.py, which must hold the same locks without ansible.
# realpath: the file may be linked into another callback directory (tests do that).
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "scripts", "deepops")
)
import deploy_lock  # noqa: E402,F401  (re-exported for tests)
from deploy_lock import LOCKS, acquire, lock_path, share_checkouts  # noqa: E402,F401

from ansible import context
from ansible.plugins.callback import CallbackBase
from ansible.utils.display import Display

DOCUMENTATION = """
name: run_lock
type: aggregate
short_description: one run that changes hosts at a time per inventory
description:
  - A run of ansible-playbook without --check holds an exclusive lock on its inventory
    for its whole life; a second one stops before its first play, naming the holder.
"""

display = Display()
ADHOC = "__adhoc_playbook__"  # the name ansible's ad-hoc CLI gives its playbook


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "run_lock"
    CALLBACK_NEEDS_ENABLED = False

    def __init__(self):
        super().__init__()
        self._fd = None  # held open, and so locked, until the process ends
        self._checkouts = None

    def v2_playbook_on_start(self, playbook):
        if getattr(playbook, "_file_name", "") == ADHOC:
            return
        if self._checkouts is None:
            self._checkouts, moving = share_checkouts()
            if moving is not None:
                display.error(
                    f"The checkouts this run reads are being moved ({moving}): run again once that has ended."
                )
                raise SystemExit(4)
        if self._fd is not None or context.CLIARGS.get("check"):
            return
        path = lock_path(context.CLIARGS.get("inventory"))
        started = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        holder = f"pid {os.getpid()}, {getpass.getuser()}, since {started}: {' '.join(sys.argv)}"
        self._fd, held_by = acquire(path, holder)
        if held_by is not None:
            display.error(
                f"Another run against this inventory is under way ({held_by}). Two runs at"
                " once interfere (a reboot in one drops the host from the other): wait"
                f" for it to end, then run again. Previews (--check) take no lock. {path}"
            )
            # Raised past the callback dispatcher, which turns an Exception into a warning.
            raise SystemExit(4)
