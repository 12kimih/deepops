"""mount_table: a host's mounts given as a list, set as the facts mount_facts sets.

    - mount_table:
        mounts:
          - {mount: /, device: rootfs, fstype: rootfs}
          - {mount: /opt/apps, device: "server:/apps", fstype: nfs, options: "defaults,_netdev"}

For a host whose mounts the play cannot ask its kernel for: a node image, built in a
chroot on its server, whose /proc is the server's (roles/facts, tasks/mounts.yml). Each
mount becomes ansible_facts.mount_points[<mount>] with the fields ansible.builtin.
mount_facts gives one (mount, device, fstype, options, dump, passno, uuid), and no size:
a filesystem not made yet has none, as one that did not answer in time has none there.
The first of a mount point is kept, as mount_facts keeps it; aggregate_mounts is empty.
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase

REQUIRED = ("mount", "device", "fstype")


class ActionModule(ActionBase):
    _requires_connection = False
    _supports_check_mode = True

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        mounts = self._task.args.get("mounts")
        if not isinstance(mounts, list) or not all(
            isinstance(m, dict) and all(str(m.get(k) or "") for k in REQUIRED) for m in mounts
        ):
            return {
                **result,
                "failed": True,
                "msg": "mount_table needs mounts: a list of {mount, device, fstype[, options]}",
            }
        points = {}
        for m in mounts:
            point = str(m["mount"])
            points.setdefault(point, {
                "mount": point,
                "device": str(m["device"]),
                "fstype": str(m["fstype"]),
                "options": str(m.get("options") or "defaults"),
                "dump": 0,
                "passno": 0,
                "uuid": None,
            })  # fmt: skip
        return {
            **result,
            "changed": False,
            "ansible_facts": {"mount_points": points, "aggregate_mounts": []},
        }
