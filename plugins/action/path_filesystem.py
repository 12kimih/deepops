"""path_filesystem: the filesystem each of some paths is on, without looking at the paths.

    - path_filesystem:
        paths: [/home/alice, /data/alice]
      register: homes            # homes.paths["/home/alice"] -> {place, mount, fstype, network}

The one way a role asks what a path is on when that may be a share: findmnt --target and
[ -e ] wait for a file server that is gone, for as long as it is
(plugins/module_utils/path_placement.py, which this runs on the host: links followed, the
mount table read as text). network: whether another host serves it or many share it
(plugins/module_utils/fstypes.py). A path that is not there is placed where it would be.
Reads only, --check too, and one task for all the paths.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ansible.plugins.action import ActionBase

UTILS = Path(__file__).resolve().parents[1] / "module_utils"
sys.path.insert(0, str(UTILS))
from fstypes import FUSE_PATTERN, NETWORK_FSTYPES  # noqa: E402

PROGRAM = UTILS / "path_placement.py"


class ActionModule(ActionBase):
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        paths = self._task.args.get("paths")
        if not isinstance(paths, list) or not all(isinstance(p, str) and p.startswith("/") for p in paths):
            return {**result, "failed": True, "msg": "path_filesystem needs paths: a list of absolute paths"}
        if not paths:
            return {**result, "changed": False, "paths": {}}
        pattern = "|".join((*NETWORK_FSTYPES, FUSE_PATTERN))
        argv = ["python3", "-c", PROGRAM.read_text(), pattern, *paths]
        previewed, self._task.check_mode = self._task.check_mode, False  # a read, in a preview too
        try:
            done = self._execute_module(
                module_name="ansible.legacy.command", module_args={"argv": argv}, task_vars=task_vars
            )
        finally:
            self._task.check_mode = previewed
        if done.get("rc") != 0:
            said = (done.get("stderr") or done.get("msg") or "").strip()
            return {**result, "failed": True, "msg": f"path_filesystem: {said}"}
        return {**result, "changed": False, "paths": json.loads(done["stdout"])}
