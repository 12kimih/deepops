"""path_filesystem: the filesystem each of some paths is on, without looking at the paths.

    - path_filesystem:
        paths: [/home/alice, /data/alice]
      register: homes            # homes.paths["/home/alice"] -> {place, mount, fstype, network}

    - path_filesystem:
        paths: ["{{ sm_prefix }}"]
        answering: true          # the task fails when a share among them does not answer

The one way a role asks what a path is on when that may be a share: findmnt --target and
[ -e ] wait for a file server that is gone, for as long as it is
(plugins/module_utils/path_placement.py, which this runs on the host: links followed, the
mount table read as text). network: whether another host serves it or many share it
(plugins/module_utils/fstypes.py). A path that is not there is placed where it would be.

A role that reads or writes below a path that may be on a share has this ask first, with
answering: no module has a time of its own, so its first stat there held the whole
deploy for as long as the server was gone. A host whose share is silent fails at once,
naming it; one whose path is on its own disk is asked nothing.
Reads only, --check too, and one task for all the paths.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ansible.module_utils.parsing.convert_bool import boolean
from ansible.plugins.action import ActionBase

UTILS = Path(__file__).resolve().parents[1] / "module_utils"
sys.path.insert(0, str(UTILS))
from fstypes import SHARED_PROMQL  # noqa: E402
from path_placement import ANSWER_SECONDS, said  # noqa: E402

PROGRAM = UTILS / "path_placement.py"


class ActionModule(ActionBase):
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        paths = self._task.args.get("paths")
        if not isinstance(paths, list) or not all(isinstance(p, str) and p.startswith("/") for p in paths):
            return {**result, "failed": True, "msg": "path_filesystem needs paths: a list of absolute paths"}
        seconds = ANSWER_SECONDS if boolean(self._task.args.get("answering", False)) else 0
        if not paths:
            return {**result, "changed": False, "paths": {}}
        argv = ["python3", "-c", PROGRAM.read_text(), SHARED_PROMQL, f"{seconds:g}", *paths]
        previewed, self._task.check_mode = self._task.check_mode, False  # a read, in a preview too
        try:
            done = self._execute_module(
                module_name="ansible.legacy.command", module_args={"argv": argv}, task_vars=task_vars
            )
        finally:
            self._task.check_mode = previewed
        if done.get("rc") != 0:
            why = (done.get("stderr") or done.get("msg") or "").strip()
            return {**result, "failed": True, "msg": f"path_filesystem: {why}"}
        found = json.loads(done["stdout"])
        out = {**result, "changed": False, "paths": found["paths"]}
        if found["silent"]:
            below = sorted(p for p, at in found["paths"].items() if at["mount"] in found["silent"])
            out["failed"] = True
            out["msg"] = (
                f"{said(found['silent'], seconds)}. Nothing was done below {', '.join(below)}: bring it back "
                "(playbooks/utilities/nfs-mount.yml mounts what is not mounted), then run this again."
            )
        return out
