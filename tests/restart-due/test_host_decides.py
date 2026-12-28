"""What the host holds decides whether a unit is restarted, never what this run changed: a
run that stopped between writing a unit's file and restarting it leaves the file right, so
the next one changes nothing and would restart nothing. systemd_unit's state current asks
the host (plugins/action/systemd_unit.py), a handler's restart is looked for by
roles/restart_due. Timers and paths need neither: systemd reads a changed one again at a
daemon-reload (measured 2026-12-26: NextElapse moved without a restart)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import Scan, ansible_files, module, tasks, tracked  # noqa: E402

SERVICES = {"systemd_unit", "systemd", "systemd_service", "service"}
WRITES = re.compile(r"^\s*(?:- )?Exec(?:Start|Condition)=", re.M)
# file: unit restarted by name -> what on the host decides it.
RESTARTED = {
    "playbooks/nvidia-software/nvidia-mig.yml: nvidia-cdi-refresh.service": "after the layout's change; one left undone is found by mig_changed_at",
    "playbooks/slurm-cluster/slurm-cluster-rename.yml: slurmd": "the rename is one maintenance step, run whole",
    "playbooks/slurm-cluster/slurm-cluster-rename.yml: sackd": "the rename is one maintenance step, run whole",
    "playbooks/utilities/nfs-tls-test.yml: tlshd.service": "a test",
    "roles/dns_resolver/tasks/present.yml: unbound": "where its reload failed",
    "roles/docker/tasks/present.yml: docker.socket": "its API was asked and did not answer",
    "roles/fail2ban/tasks/present.yml: fail2ban": "the socket unit was read active",
    "roles/galera/tasks/main.yml: mariadb": "the server said it is in no cluster",
    "roles/job_scratch/tasks/present.yml: slurmd.service": "it started before the mount (_job_scratch_slurmd_older)",
    "roles/slurm/tasks/dbd_run.yml: slurmdbd": "the previous configuration, put back in the same step",
    "roles/slurm/tasks/controller_registered.yml: slurmctld": "slurmdbd was asked and holds no address for it",
    "roles/slurm/tasks/controller_restart.yml: slurmctld": "its restarts are held and staged by the role",
    "roles/slurm/tasks/slurmd_after_ctld.yml: slurmd": "its restarts are held and staged by the role",
    "roles/sshd/tasks/apply.yml: {{ sshd_os.socket }}": "its addresses are not those configured",
    "roles/sshd/tasks/apply.yml: {{ _service }}": "its addresses are not those configured, or the way back",
    "roles/warewulf/tasks/services.yml: warewulfd": "the settings' digest is not the one last configured",
}
# file: unit only started, of a role that writes unit files -> why nothing restarts it here.
STARTED = {
    "roles/cluster_tools/tasks/slurm_share.yml: {{ _cluster_tools_share_unit }}.socket": "its address is fixed; the service is current",
    "roles/docker/tasks/default_bridge.yml: {{ item }}": "stopped a step before, as the bridge's address was read outside the pools",
    "roles/docker/tasks/present.yml: docker.service": "roles/docker_restart looks for its undone restarts",
    "roles/failover_lease/tasks/main.yml: {{ failover_target }}": "a target runs no program",
    "roles/failover_lease/tasks/resume.yml: {{ failover_lease_unit }}": "stopped before, for the maintenance",
    "roles/failover_lease/tasks/one_host_unit.yml: {{ failover_unit }}": "where no lease runs it; its role restarts it",
    "roles/nvidia_container_toolkit/tasks/cdi.yml: nvidia-cdi-refresh.service": "run where the specification is missing",
    "roles/nfs/tasks/server.yml: rpc-statd": "a restart loses what it holds for the clients",
    "roles/nfs/tasks/server.yml: {{ nfs_server_daemon }}": "its drop-ins act when it fails or starts",
    "roles/nfs_client/tasks/client.yml: {{ nfs_client_detach_unit }}": "its stop unmounts people's shares",
    "roles/nft_table/tasks/main.yml: {{ (nft_table_name | nft_table_paths).unit }}": "the kernel's table is compared with the ruleset",
    "roles/nvidia_driver/tasks/present.yml: nvidia-fabricmanager": "its stop aborts running CUDA jobs (ABORT_CUDA_JOBS_ON_FM_EXIT, 1 by default)",
    "roles/slurm_backup/tasks/now.yml: slurm-backup@backup.service": "one run, asked for now",
}


def units():
    """(file, unit, state) of each task outside handlers and scenarios that sets one."""
    for path in ansible_files():
        parts = path.relative_to(ROOT).parts
        if "molecule" in parts or "handlers" in parts:
            continue
        for task in tasks(path):
            name, args = module(task)
            if name in SERVICES and isinstance(args, dict) and args.get("state"):
                yield "/".join(parts), str(args.get("name")), str(args["state"])


def roles_that(found):
    return {path.relative_to(ROOT).parts[1] for path in found}


class HostDecides(unittest.TestCase):
    def test_a_restart_hangs_on_what_the_host_says(self):
        scan = Scan(RESTARTED)
        left = []
        for path, unit, state in map(scan.seen, units()):
            if "restarted" in state and not scan.excuse(f"{path}: {unit}"):
                left.append(f"{path}: {unit}")
        self.assertEqual(left, [], "use state: current, with the files the unit reads as `reads`")
        scan.check(self)

    def test_a_service_a_role_writes_is_current_or_looked_for(self):
        writes = roles_that(
            p for p in tracked("roles/*/tasks/*", "roles/*/templates/*", "roles/*/vars/*")
            if WRITES.search(p.read_text(errors="replace"))
        )  # fmt: skip
        looks = {
            path.relative_to(ROOT).parts[1]
            for path in ansible_files()
            for name, args in map(module, tasks(path))
            if name == "include_role" and args.get("name") == "restart_due"
        }
        self.assertGreater(len(writes), 40)
        scan, left, current = Scan(STARTED), [], 0
        for path, unit, state in map(scan.seen, units()):
            current += "current" in state
            kind, role = path.split("/")[:2]
            if "started" not in state or kind != "roles" or role not in writes - looks:
                continue
            if unit.endswith((".timer", ".path")) or "timer" in unit or "mount_unit" in unit:
                continue
            if f"{path}: {unit}" not in RESTARTED and not scan.excuse(f"{path}: {unit}"):
                left.append(f"{path}: {unit}")
        self.assertEqual(sorted(set(left)), [], "use state: current, or say why not")
        self.assertGreater(current, 40)
        scan.check(self)


if __name__ == "__main__":
    unittest.main()
