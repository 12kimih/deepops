# Utility playbooks

Playbooks for running a cluster once it is deployed. None of the `playbooks/utilities/`
ones is imported by `playbooks/slurm-cluster.yml`, so each runs only when you mean it to;
the component playbooks listed beside them (power limit, ECC, PCIe ACS, CUDA toolkit,
cluster tools) also run in the deploy, and run alone to apply just that component. The configuration
playbooks converge and can be re-run; the action playbooks (power, reboot) act every time.

Most take their targets from `-e hostlist=<pattern>`, and it has to come from the command
line: a play's `hosts:` is resolved before host and group variables exist, so setting
`hostlist` in `group_vars` has no effect. `-l` narrows any playbook further.

## Out-of-band management

| Playbook | Default hosts | Does |
| --- | --- | --- |
| `utilities/power.yml` | all | chassis power through each host's BMC: `-e bmc_power_action=status\|on\|soft\|off\|cycle\|reset\|diag` |
| `utilities/bmc.yml` | all | configures each BMC in-band: address, password, SNMP community |

See [out-of-band management](bmc.md).

## Reboots and shared filesystems

| Playbook | Default hosts | Does |
| --- | --- | --- |
| `utilities/reboot.yml` | all | detaches NFS, reboots and waits for the host (roles/maintenance). It does not drain Slurm. The host it runs from is not rebooted: the reboot is left to its operator, as below |
| `utilities/reboot-check.yml` | all | after the operator rebooted the host Ansible runs on: it came back whole (every unit it ran before runs, the default kernel, no reboot pending, Slurm's controller and accounting, the directory, the NFS exports and threads, the time source answer), and every host mounts its NFS shares again; `-e hostlist=` is required |
| `utilities/maintenance-window.yml` | slurm-primary | a maintenance window stated in the site's schedule, carried out at its start with nobody there: the Slurm reservation when a work needs every job stopped, the timer that runs the works, the lines in the status channel, the alerts for a window not prepared or not run. See [maintenance windows](maintenance-window.md) |
| `utilities/maintenance-rehearsal.yml` | slurm-primary | rehearses a window's works on a tree made for it, touching nothing of the cluster, and records the kinds it carried: a window's works are armed by that record |
| `utilities/nfs-mount.yml` | all | mounts the NFS entries in each host's fstab that are not mounted, once their servers answer |

### The host Ansible runs on

A play cannot reboot the machine it runs on: the reboot would end it halfway. On a
head node (the Slurm controller, NFS server and Ansible controller in one), the upgrade
and the reboot are two runs with the reboot between them:

```bash
ansible-playbook -K playbooks/utilities/package-upgrade.yml -e hostlist=<head node> -e maintenance_force_reboot=true
sudo systemctl reboot
ansible-playbook -K playbooks/utilities/reboot-check.yml -e hostlist=<head node>
```

The first refuses a host not fit for it (`ready`: a broken package database, too little
room on `/` or `/boot`, a degraded or rebuilding RAID array, a backup or maintenance
window at work; another deploy is refused by its lock), upgrades with no service started
or restarted (`policy-rc.d`), backs up, stops and starts again on the new version a
stateful database whose packages change (`maintenance_stateful_packages`), and writes
down the units the host keeps up. Running jobs keep running across the reboot: their
I/O to the hard NFS mounts waits for the server, and Slurm's daemons on the nodes keep
their jobs while the controller is away. The third proves the host came back whole.

For nodes running jobs, `scontrol reboot ASAP nextstate=RESUME <nodes>` drains them,
reboots each as it empties and returns it to service. See
[Slurm and NFS](../slurm-cluster/slurm-nfs.md#mounting-reliably-at-boot).

## Node configuration

| Playbook | Default hosts | Does |
| --- | --- | --- |
| `utilities/ara-server.yml` | localhost | the run history's API server on the deepops host for each administrator (`roles/ara_server`, a unix socket of their own in `/run/deepops-ara-<user>/`, no TCP port): their runs then record through it, about 4 s a task faster than ARA's offline client; `-e ara_server_state=absent` removes it. Also the deploy locks every administrator of the host shares (`roles/deploy_lock`, `/run/deepops-locks`, [One run at a time](ansible.md#one-run-at-a-time)) and where their deploys note a run that did not end well (`/var/lib/deepops/deploy-runs`); `-e deploy_lock_state=absent` removes both |
| `utilities/package-upgrade.yml` | slurm-node | rolling maintenance (roles/maintenance): one node at a time, refuse one not fit for it, drain it, upgrade every package (the held-back kernel, systemd, libc, GPU and scheduler stacks included), reboot if needed, check slurmd, GPUs, DCGM (level 1) and NHC, resume. Run it monthly |
| `utilities/check-id-consistency.yml` | all | asserts that the groups the directory (NIS or LDAP) publishes resolve to their pinned GID on every node; read-only |
| `utilities/fleet-consistency.yml` | slurm-cluster | are the hosts level: running kernel, shared packages, loaded NVIDIA driver, kernel policy sysctls, the firmware and GPU settings of each model (threads per core, NUMA nodes, highest CPU clock, IOMMU, fan mode, ECC, power limit), a component the others of its model have and one lacks, pending reboots, shared machine-ids; read-only |
| `utilities/home-leftovers.yml` | slurm-nfs | removes from the roster's homes what retired login scripts generated (`home_leftovers`: e.g. `warewulf3-cluster-key`), each file, line or block only where still exactly as generated, as each person; what differs stays and is listed; removes only with `home_leftovers_confirm=yes`; see [accounts.md](accounts.md#what-retired-scripts-left-in-homes) |
| `utilities/mofed.yml` | all | NVIDIA DOCA-OFED for InfiniBand or RoCE adapters |
| `utilities/move-to-owners.yml` | slurm-nfs | moves each top-level entry of a directory everyone wrote into (`move_to_owners_source`, e.g. a shared data directory) into its owner's home under `move_to_owners_subdir`: a rename on the homes' filesystem, entries of non-members or with an existing destination stay and are listed; moves only with `move_to_owners_confirm=yes` |
| `utilities/people-renumber.yml` | all | moves each host's own accounts, groups and subordinate ID ranges onto the roster's numbers, with every file on its local filesystems that has an old one, logins stopped and the people's processes ended meanwhile (a maintenance window's work); `-e hostlist=` is required; see [accounts.md](accounts.md) |
| `utilities/people-check.yml` | slurm-cluster:server-cluster | asks every host for what the roster gives people: account, directories, Slurm associations; `-e people_check_logins=<login>,...`, everyone active without it. Changes nothing ([accounts](accounts.md)) |
| `utilities/people-key.yml` | slurm-cluster:server-cluster | puts a new person's SSH public key (`people_key_login`, `people_key`) into their home where they have none yet; the end of `people.py add --key` ([accounts](accounts.md)) |
| `utilities/people-purge.yml` | all | removes the files (`people_purge_paths`) of everyone whose `ends` lies `people_leave_keep_days` behind and of everyone purged, on the host where each is local (the first controller for a parallel filesystem), and the purged people's processes, mail spool, crontab and lingering flag on every host, once `people_purge_confirm` names exactly them; see [accounts.md](accounts.md) |
| `utilities/retire-local-accounts.yml` | all | the last step of a move to LDAP: removes the local copies of directory accounts; see [accounts.md](accounts.md) |

## Audits

| Playbook | Default hosts | Does |
| --- | --- | --- |
| `utilities/security-audit.yml` | all | read-only security inventory of every host, compared across hosts |
| `utilities/record-claims.yml` | slurm-cluster | records in each host's component record what a role the site holds back writes (its `tasks/claim.yml`), changing nothing else; see [host-drift.md](host-drift.md) |
| `utilities/stale-files.yml` | all | what retired installs left behind and what no package, rule or component claims; changes nothing |
| `utilities/site-facts.yml` | slurm-cluster | what only root can read, into the run history: each BMC's cipher suites and which ones a session opens, the forwarding state, the sockets listening beyond loopback with their uids, the RAID controller's background checks and cache policy, and which BMCs answer on each BMC network leg; changes nothing |
| `utilities/nfs-tls-test.yml` | slurm-node | on the two compute nodes it is given, a two-node test of NFS with mutual TLS on throwaway exports, with its verdict and measurements; removes all it added; see [nfs-tls.md](nfs-tls.md) |
| `utilities/stale-files-diff.yml` | all | what the next `host-baseline.yml` or `leftovers.yml` removes, each copy as a diff against the file it shadows, and what each configuration file changed by no role sets, never a file that may hold a secret; changes nothing; see [host-drift.md](host-drift.md) |
| `generic/leftovers.yml` | all | only the removals of leftovers `host-baseline.yml` and the driver role also do: no package goes, no service restarts, no reboot; see [host-drift.md](host-drift.md) |

## GPUs

| Playbook | Default hosts | Does |
| --- | --- | --- |
| `nvidia-software/nvidia-power-limit.yml` | slurm-cluster | persistent GPU power cap: the GPU model's (`nvidia_power_limit_watts_by_model`) or the host's (`nvidia_power_limit_watts`); a node with neither has its cap removed |
| `nvidia-software/nvidia-ecc.yml` | slurm-node:server-cluster | every GPU in the ECC mode `nvidia_ecc_mode` declares (by-memory, the default: on with HBM, off with GDDR; enabled or disabled; empty leaves them); a change is set at once and applied by the next reboot, which it requests |
| `utilities/gpu-diag.yml` | slurm-node | GPU burn-in: one node at a time, drain it, run the DCGM diagnostics (`dcgm-diag -r 3`, once per GPU model, `-e maintenance_verify_dcgm_level=N`) with the other verify checks, resume; a failing node stays drained |
| `generic/pcie-acs.yml` | slurm-cluster:server-cluster | PCIe ACS off at every boot for GPU peer-to-peer where `slurm_disable_pcie_acs` (on by default) puts it (slurm-node), removed elsewhere; NHC drains a node where ACS is back on |
| `generic/power-policy.yml` | slurm-cluster:server-cluster | every host's power management at full performance (CPU governor, EPP, turbo, PCIe ASPM, SATA and NVMe link power; each GPU's power limit, application clocks and clock lock, persistence reported) at boot and every `power_policy_interval`, where `slurm_enable_power_policy` puts it; alerts on a setting refused or kept being reset |
| `utilities/verify-acs.yml` | slurm-node | reports PCIe ACS (roles/pcie_acs) and IOMMU state; read-only |
| `utilities/nvidia-driver-switch.yml` | slurm-node | switches the NVIDIA driver branch one node at a time: drain, switch, reboot, verify, resume |
| `utilities/nvidia-set-gpu-clocks.yml` | slurm-node | locks the GPU clocks to `gpu_clock_lock`, or resets them (`gpu_clock_reset`), on hosts with GPUs; runtime only |
| `slurm-cluster/nvidia-cuda-toolkit.yml` | slurm-cluster:server-cluster | CUDA toolkits as Lmod modules, installed by the first slurm-master into the shared tree while `slurm_install_cuda_toolkit` is on, removed from it when off |

## Site tooling

| Playbook | Default hosts | Does |
| --- | --- | --- |
| `slurm-cluster/mariadb-upgrade.yml` | slurm-master | the accounting database's server to `mariadb_branch`: a backup, slurmdbd and MariaDB stopped, upgraded, started; a Galera cluster a host and a long-term series at a time (`mariadb-galera-step.yml`), or with `-e mariadb_galera_together=true` every server at once (`mariadb-galera-together.yml`); see [accounting.md](../slurm-cluster/accounting.md#the-database-server) |
| `slurm-cluster/cluster-tools.yml` | slurm-cluster:server-cluster | site commands, shell defaults, login banner, per-user login limits and shared documentation |
