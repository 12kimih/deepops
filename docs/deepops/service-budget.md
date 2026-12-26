# The services' budget

Every host keeps some of its CPUs and memory for its system, away from the work it is
there for: a Slurm compute node keeps them from jobs, a login node or a standalone server
from the people logged in. deepops' own services and timers (its exporters, Prometheus
and Grafana, the cluster bot, the metrics and cleanup timers, the I/O measurements) share
that reserve as one budget. None of them has a CPU or memory limit of its own.

## What it is

Every unit deepops writes for a service of its own runs in one slice,
`deepops_services_slice` (`system-deepops.slice`, within `system.slice`), and so does
every container `roles/container_service` runs (Docker's `--cgroup-parent`). On a host
that keeps a reserve the slice gets, at every boot:

| Host | The reserve, as the site declares it | The slice's CPUs (`AllowedCPUs`) | The slice's memory (`MemoryMax`) | Set by |
|---|---|---|---|---|
| Slurm compute node | `CoreSpecCount` (or `CpuSpecList`), `auto` unless set, and `MemSpecLimit` in `slurm_node_policy` or the host's `slurm_node_conf` | the reserved cores, as slurmd confines itself to them | `MemSpecLimit` | `service-budget.service`, at every start of slurmd |
| login node, standalone server | `cluster_tools_system_reserve` (`cpus`, `memory`): 8 CPUs on a login node, on a standalone server `auto`, the [share of its cores a Slurm node keeps](../slurm-cluster/slurm-conf.md#sizes) | the cores kept from people (and, on a Slurm node, from jobs) | the memory kept | `login-reserve.service`, at boot |
| any other (a head node) | none | every CPU | no bound | |

When memory runs short the kernel takes none of the reserve from the system's services:
`login-reserve` protects it (`system.slice` `MemoryMin`) and has each service there claim
it (`/run/systemd/system/service.d/50-system-reserve.conf`). Protection no child claims is
shared by what each uses, and only where cgroup2 is mounted with `memory_recursiveprot`
([cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html)): on a server that also
runs Slurm's jobs their scope, the largest in `system.slice`, would have nearly all of it.

The figures are the reserve the site already declares, never a number of deepops'. On
a compute node they are read where slurmd applied them to itself: slurmd writes the
reserved CPUs and `MemSpecLimit` into its own cgroup before it tells systemd it is ready,
and `service-budget` reads them from there, so the budget is the exact cores Slurm chose
(`slurm.conf(5)`: "slurmd may either be confined to these resources (the default) or
prevented from using these resources"; with `TaskPluginParam=SlurmdOffSpec` the budget
takes the cores slurmd leaves out).

The same reserve keeps space on the root filesystem (`disk`, 128 GiB by default): ext4's
reserved blocks (`tune2fs(8) -r`), which only root and the members of one group
(`-g system-reserve`, `roles/system_accounts`, every system account: a UID below
`login.defs`' `UID_MIN`) may fill. People's files together stop there, so a full disk of
theirs leaves Slurm, MariaDB, Prometheus and the journal writing. A root filesystem that
is not ext2/3/4, or a reserve more than half of it, is warned of and keeps ext4's own;
`disk: 0` gives the filesystem back `mke2fs(8)`'s 5%, root's alone. `tune2fs -l` shows
the reserve (`Reserved block count`, `Reserved blocks gid`).

`systemctl status system-deepops.slice` shows the services in it and its current figures
(`systemctl show -p AllowedCPUs -p MemoryMax system-deepops.slice`); `systemd-cgls
/system.slice/system-deepops.slice` its processes.

## Why one budget and no limit per service

A limit has two purposes only: to keep jobs and people's work safe from a service that
misbehaves (a leak, a loop that never ends), and to keep the services themselves alive.
A limit that holds a service below what its normal work needs is a defect. A figure per
service did both badly:

- it throttled normal work. The node exporter at `--cpus=0.5` was held back in 58% of
  its CPU periods on the head node, 59% on a GPU node and 51% on a login node, and the
  IPMI exporter at `--cpus=0.2` in 19% (2026-12-15, `cpu.stat` `nr_throttled` over
  `nr_periods`), with no runaway anywhere: its scrapes waited on its own cap.
- it protected nothing the reserve does not: twenty services of 0.5 CPU and 1 GiB each
  may still take 10 CPUs and 20 GiB together, on cores and memory given to jobs.
- `Nice=` held nothing back. Under cgroup v2 each unit is a group of its own and "the
  available CPU time is split up among all units within one slice relative to their CPU
  time weight" (`systemd.resource-control(5)`, `CPUWeight=`); a nice value orders only the
  processes inside one unit, so `Nice=10` on a timer's service never put it behind a
  person's or a job's processes.

The budget gives each of those purposes its mechanism. A service in a loop runs on the
reserved cores alone, which no job and no person's process uses (Slurm keeps jobs off
them; `login-reserve` keeps people's slices off them). A leak ends at the reserve: the
kernel's OOM killer acts inside the slice and ends its largest process, the leaking
service, and systemd starts it again (`HostServiceRestarted`, or `HostSystemdUnitFailed`
for a timer's run). Within the budget no service is held below its need: they share the
reserve's CPUs by systemd's equal weights, and its memory as each needs it.

`MemoryMax=` is systemd's "last line of defense"; the budget's bound is that and nothing
more. Limits stay where they serve a purpose of their own that the budget does not. Two are the
weekly disk scan's and the scratch cleanup's `MemoryHigh=`
(`disk_quota_scan_memory_high`, `scratch_space_purge_memory_high`), which make the kernel
reclaim the cache of inodes a walk of every file is charged for (107 GiB on a home
server, 2026-11) before it crowds out what NFS serves, and the scan's read cap
(`disk_quota_scan_read_iops`, [I/O sharing](../slurm-cluster/io-fairness.md)). The third unit
is `cluster-tools-shadow.service`, which compares a program with its port and is no
service's normal work: `CPUWeight=idle` has it give way to every service of the slice, and
`MemoryMax=` ends it, whose copies are in memory, before one of them.

## What stays outside

The daemons a host cannot work without stay outside the budget, in `system.slice` as
their packages install them: sshd, slurmd and slurmstepd, munge, sssd, chrony, Docker
and containerd, NVIDIA's persistence daemon and DCGM, and a parallel filesystem's
client (IBM Storage Scale's `mmfsd`). They are what the reserve is sized for
([Slurm configuration](../slurm-cluster/slurm-conf.md#nodes): from what an idle node holds outside
jobs), and a bound on them would do harm: an OOM kill of mmfsd expels the node from the
filesystem, of slurmd takes the node down, of sshd locks the administrators out.

A filesystem client is also kept off the reserved cores on purpose. Core specialization
confines slurmd alone (`slurm.conf(5)` above; `core_spec.html`: "The compute node daemon,
slurmd, will be constrained to the reserved resources"), and IBM documents no confinement
of `mmfsd`: it serves every job's I/O on the node (338 threads on a GPU node), and held to
the reserve's 8 or 16 CPUs it would hold the node's whole filesystem throughput to them.
Measured on the cluster's nodes it needs little CPU at rest (49 CPU-seconds over 16 hours
on an idle GPU node, 2.3% of a core on average on the head node, which serves the most
I/O), and nothing measured asks for a limit. Its memory is mostly its page pool, pinned
at start (`mmlsconfig pagepool`), which the reserve's size must hold.

deepops' own units that set the host up at boot stay outside too, each saying so in its
file: the firewall (`nft-table`), the GPUs' settings (`pcie-acs`, `nvidia-power-limit`,
`power-policy`), the shared mounts (`nfs-client-retry`), the disks' sharing
(`io-fairness`), the Storage Scale join, and the two units that set the budget.

## Sizing the reserve

The reserve holds the essential daemons and deepops' services together, so it is sized
over both: on a compute node from what an idle node holds outside jobs (`MemTotal` less
`MemAvailable` with no job running, a filesystem's page pool included) and room for what
grows ([Slurm configuration](../slurm-cluster/slurm-conf.md#nodes)). The budget bounds the
services at the whole reserve, so a leak in them and the daemons together may still go
past it; `HostMemoryOutsideJobsHigh` fires when what the system holds reaches 90% of its
share, before jobs feel it.

A host with no reserve (a head node, a monitoring server) gets no bound: nothing on it
is a job or a person's process the services would take from. A site that wants one there
declares a reserve for it as for a login node.

## A new service

A unit deepops writes either names the slice in its `[Service]` section,
`Slice={{ deepops_services_slice }}`, or says why it stays outside with a line
`# Outside the services' budget (docs/deepops/service-budget.md): <why>`. No unit states
`CPUQuota=`, `CPUWeight=`, `AllowedCPUs=`, `MemoryMax=`, `MemoryHigh=`, `TasksMax=` or
`Nice=` of its own, and no container service a `--cpus` or `--memory`
(`tests/systemd-unit/test_service_budget.py`, `tests/container-service`). A transient unit
a service starts (`systemd-run`) passes `--slice` as well (the shared data's downloads).
