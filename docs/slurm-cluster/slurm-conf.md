# Slurm's config files from settings

`roles/slurm` renders `slurm.conf`, `cgroup.conf`, `gres.conf`, `mpi.conf` and
`slurmdbd.conf` on the controller (the nodes fetch them, configless) from settings:
mappings of Slurm's own keys, as the man pages spell them.

| File | deepops' defaults | The site's own | Also |
|---|---|---|---|
| `slurm.conf` | `slurm_conf_defaults` | `slurm_conf` | nodes, partitions (below) |
| `cgroup.conf` | `slurm_cgroup_conf_defaults` | `slurm_cgroup_conf` | |
| `gres.conf` | `slurm_gres_conf_defaults` | `slurm_gres_conf` | each node's `slurm_gres` lines |
| `mpi.conf` | `slurm_mpi_conf_defaults` | `slurm_mpi_conf` | PMIx's settings |
| `slurmdbd.conf` | `slurm_dbd_conf_defaults` | `slurm_dbd_conf` | |

The site's mapping is laid over deepops' defaults (`roles/slurm/defaults/main.yml`): a key
it sets wins, and a key set to `null` is left out, so Slurm's own default applies. A
config states only what differs from the defaults, and deepops' defaults state only what
differs from Slurm's: a value the role works out (a port) is written only where it is not
Slurm's own.

```yaml
# config/group_vars/slurm-cluster.yml
slurm_conf:
  PriorityDecayHalfLife: 3-0
  SlurmctldParameters: [enable_configless, rl_enable]
  PropagateResourceLimitsExcept: null     # Slurm's default: propagate all
slurm_cgroup_conf:
  ConstrainSwapSpace: false               # deepops' default: true
```

A list is written with commas (`SelectTypeParameters`), or as a line per item for a key
Slurm takes more than once (`SlurmctldHost`); `true` and `false` become `YES` and `NO`; a
value with blanks is quoted. The lines come in the man page's (alphabetical) order.

## Checked against Slurm

Every key must be one that Slurm reads in that file and part, for the Slurm the role
installs (`slurm_version`): `plugins/filter/slurm_parameters.json` holds Slurm's own
parameter tables, pinned from its source by `scripts/deepops/slurm_parameters.py`
(rerun it when `slurm_version` changes, with `--older` for each release an upgrade may
start from). A misspelt key (`KilWait`), one of another part
(`Weight` outside a node) or one Slurm retired (`AccountingStorageUser`,
`CgroupAutomount`) fails the rendering, before slurmctld reads it.

A key new in a release stops every command and daemon of an older one that reads the file.
So each file is rendered for the oldest Slurm that reads it: the one a site is held at, and,
while an upgrade is under way, the oldest any host of the cluster still has, by its packages
or by what slurmctld says of its slurmd. A host nobody tells of (one left out by `-l`, a node
that is off) counts as no newer than what the files that run show: what they hold it knows,
anything newer waits. A default of deepops' that this release does not
know is left out, and comes with the last step of the upgrade; one of the site's own
settings is refused, with the release it needs.

## What the role works out

Some values follow from the inventory and the role's other settings, and only the role
sets them (`_slurm_conf_computed` and the like in `roles/slurm/vars/main.yml`): the
cluster's name and controllers, the ports (`slurm_slurmctld_port`, `slurm_slurmd_port`,
`slurm_slurmdbd_port`), the log and state paths, the prolog, epilog and task prolog, the
per-job private directories (`NamespaceType`, `TmpFS`), the health check
(`slurm_health_check_program`, every `slurm_health_check_interval` seconds), job notices
(`MailProg`), the job_submit plugin, the GPU accounting (`GresTypes`,
`AccountingStorageTRES` with each GPU type of the nodes' gres.conf lines), and
`slurmdbd.conf`'s host, port, account and password. Setting one of them in `slurm_conf`
is refused: change the setting it comes from.

`SlurmctldParameters` must keep `enable_configless`: the nodes have no config of their own.

## Nodes

Each node's `NodeName=` line is what the role measures there, as `slurmd -C` reports it
(`CPUs`, `Boards`, `SocketsPerBoard`, `CoresPerSocket`, `ThreadsPerCore`, `RealMemory`
in whole GiB, `Gres`, and `TmpDisk` when it has a job filesystem), then deepops'
`slurm_node_policy_defaults` (`CoreSpecCount: auto`, [Sizes](#sizes)), then what a node that
people also log in to keeps for its system (below), then `slurm_node_policy`, then the host's
`slurm_node_conf`, each read for that node (`slurm_node_settings`, the one place the layers
meet):

```yaml
# config/group_vars/slurm-cluster.yml: every node
slurm_node_policy:
  NodeAddr: "{{ ansible_host }}"
  MemSpecLimit: 8192
# config/host_vars/gpu01
slurm_node_conf: {CoreSpecCount: 6, Weight: 30}
slurm_gres:
  - {Name: gpu, Type: gtype, File: "/dev/nvidia[0-3]", Cores: 0-47}
  - {Name: gpu, Type: gtype, File: "/dev/nvidia[4-7]", Cores: 48-95}
```

`CoreSpecCount` and `MemSpecLimit` keep cores and memory for the system, out of every
job's reach (Slurm gives jobs `RealMemory` less `MemSpecLimit`). A standalone server that
schedules its own GPUs keeps from its jobs what it keeps from its logins,
`cluster_tools_system_reserve` ([the services' budget](../deepops/service-budget.md)), with
nothing to set here: the cores of [Sizes](#sizes) and 32 GiB by default. Slurm confines slurmd
alone to them; deepops' own services get the same cores and at most that memory as their
one budget ([the services' budget](../deepops/service-budget.md)), and the other daemons
(a filesystem's client among them) run where they need.

`MemSpecLimit` has no default where nobody logs in: it is a number to measure, since what
a node holds outside its jobs depends on what runs there:

- the system and its services;
- the GPU driver's own pages, and the host memory it allocates for the jobs where it does not
  charge it to the job's cgroup (`host:memory_uncounted_bytes` shows both;
  conformance/nvidia_driver.yml says from which branch it charges it);
- the locked memory of a parallel filesystem's daemon (its page pool);
- a root filesystem that is memory: the image, and every file written there since.

`host_evidence_memory_outside_jobs_bytes` (roles/host_evidence) measures it every minute.
Take its maximum over two weeks of ordinary use for each kind of node:

```promql
max by (host) (max_over_time(host_evidence_memory_outside_jobs_bytes[14d]))
```

Round it up so that the maximum stays below 90% of the number: there
`HostMemoryOutsideJobsHigh` begins, after 30 minutes. One node far above the others of its
kind holds something to find, not to reserve for. Where people log in too, the bound on
their logins is the figure instead (`cluster_tools_system_reserve`, above). Every
partition's default memory, `DefMemPerCPU: auto`, follows the reserve
([Partitions](#partitions)).

A node's `slurm_gres` are its `gres.conf` lines (without `NodeName`), and its `Gres` then
counts them by type (`gpu:gtype:8`). Without any, `Gres` is the GPUs the node has and
slurmd finds them itself (`AutoDetect=nvml`). Under AutoDetect a line may give only the
type and count (`{Name: gpu, Type: gtype, Count: 8}`) and slurmd finds the device files
and cores; the type must be part of the name NVML reports ([GPU type names](nvml.md#gpu-type-names)),
which the deploy checks. A site that lists every GPU by hand sets
`slurm_gres_conf: {AutoDetect: null}`; from driver 620 the GPUs' device minors may change
between boots (the driver probes them in parallel), which such lines then have to follow.
Each line's `Cores` must be exactly the cores of
its GPUs' socket, in Slurm's numbering: the deploy refuses one that is not, and the
node's health check drains the node when its GPUs no longer match (a GPU back under
another device minor after a reboot). `gres-topology lines --type gtype` on the node
prints the lines its GPUs measure to, ready for host_vars. A MIG layout is a host's
`slurm_node_conf: {Gres: "gpu:3g.40gb:8,gpu:1g.10gb:16"}` ([MIG](nvml.md)).

A measured value follows the node: a deploy after a changed fact rewrites its line. A
site that wants a baseline instead, as slurm.conf(5) advises (a node that registers
with less than is configured is placed DOWN, so a lost DIMM or GPU shows), declares the
fields in `slurm_node_conf` (`CPUs`, `SocketsPerBoard`, `CoresPerSocket`,
`ThreadsPerCore`, `RealMemory`); the declared value wins, and the line no longer
depends on the facts. A site's docs read the cluster from the
same settings (`slurm_cluster`), and show the CPUs and memory that are declared.

## Accounting retention

`slurm_db_keep_months` keeps every kind of accounting record (jobs, their steps, node
events, reservations, suspensions, changes, usage) that many months: slurmdbd purges
what is older at the start of each month, archiving it first into `slurm_db_archive_dir`
(SlurmUser's, 0700, created by the role and never removed by it). `sacctmgr archive load
file=<archive>` reads a file back. The default is 24 (two years); 0 keeps everything,
as Slurm does; a key in `slurm_dbd_conf` (`PurgeStepAfter: 6months`) wins over the
figure for its kind.

## Partitions

`slurm_partitions` is the list of partitions, each with its `PartitionName`, every one
laid over what every partition shares, in Slurm's own keys: the site's
`slurm_partition_conf` over deepops' `slurm_partition_conf_defaults` (`DefaultTime=12:00:00`: a job
without `--time` runs at most twelve hours; `MaxTime=7-00:00:00`: none runs longer than
seven days, the backfill window; null leaves a key out). The default is one
partition, `batch`, of every node (without GPUs each job takes whole nodes, `Exclusive=NODE`).

```yaml
slurm_partition_conf: {MaxTime: 30-00:00:00}
slurm_partitions:
  - {PartitionName: gpu, Nodes: "gpu[01-04]", Default: true}
```

### Partitions worked out from the nodes

`slurm_partition_per_gpu_type: true` works the partitions out from the nodes: one for each GPU
type, named as the type, of the nodes whose `slurm_gres` has it, and `cpu` of every node for the
jobs without GPUs, at `PriorityTier=0`, so Slurm looks at them after the GPU jobs. The submit
policy (`slurm_job_submit_plugins: lua`) then sends each job where its request belongs, whatever
partition it names, and a cluster of one GPU type needs no type in the request.

- A new node, or one whose GPUs were swapped, stands in the right partition with nothing else
  to write; a node of two types stands in both.
- A user reads the GPU type in the queue, in `sinfo` and in the accounting, and the name stays
  true when a cluster gets a second type, which a partition called `gpu` would not.
- Partitions of the site's own go beside them:
  `slurm_partitions: "{{ slurm_gpu_type_partitions + [...] }}"`. To come from other partitions,
  see the steps of [One partition a GPU type](#one-partition-a-gpu-type).

### Sizes

What a GPU brings its job follows from what the nodes have, by one rule for every node, so no
site writes a number per server. Each is `auto` by default, and a number the site gives in its
place always wins:

| | `auto` | A site's own |
|---|---|---|
| Cores kept for the system | `CoreSpecCount`: one core in 14, rounded down, at least 2 (`cluster_tools_system_cores`); none on a node it would take over half of | `CoreSpecCount` or `CpuSpecList` in `slurm_node_policy` or `slurm_node_conf`; null for none |
| Cores a GPU | `DefCpuPerGPU`: the node's other cores less 7% of them (`slurm_cpu_jobs_cores_percent`), in equal parts to its GPUs, rounded down | `DefCpuPerGPU` of the partition, in `slurm_partition_conf` or in `slurm_conf`; null for none |
| Memory a CPU | `DefMemPerCPU`: the node's memory less `MemSpecLimit` over the CPUs of its cores that are not the system's | `DefMemPerCPU`, `DefMemPerGPU` or `DefMemPerNode` |

What no GPU brings, the 7% and what the rounding leaves, is for the jobs that ask for none
([CPU jobs on GPU nodes](#cpu-jobs-on-gpu-nodes)):

| Cores | GPUs | System | Cores a GPU | Left for CPU jobs |
|---|---|---|---|---|
| 24 | 1 | 2 | 20 | 2 |
| 28 | 8 | 2 | 3 | 2 |
| 28 | 10 | 2 | 2 | 6 |
| 56 | 8 | 4 | 6 | 4 |
| 64 | 6 | 4 | 9 | 6 |
| 64 | 10 | 4 | 5 | 10 |
| 80 | 6 | 5 | 11 | 9 |
| 96 | 8 | 6 | 10 | 10 |
| 112 | 8 | 8 | 12 | 8 |
| 144 | 8 | 10 | 15 | 14 |

A `DefCpuPerGPU` in the settings counts cores, whatever their threads, and a site's own number
too: turning Hyper-Threading on changes none of them. Slurm counts CPUs, so the number written
to `slurm.conf` is the cores' threads (10 cores of two threads: 20), but where a site sets
`CR_ONE_TASK_PER_CORE`, with which Slurm counts cores.

- A partition of unlike nodes gets the least of those that have GPUs; the larger ones then
  leave more to CPU jobs. A deploy that changes the config prints each node's cores, GPUs,
  what a GPU brings and what is left, and says where a GPU could have more by the rule. That
  is no reason for a partition of its own ([below](#one-partition-a-gpu-type)). A partition
  without GPUs gets no `DefCpuPerGPU`.
- A deploy is refused where a GPU would get no core (more GPUs, or MIG slices, than cores to
  share): give the partition a `DefCpuPerGPU` of its own, or null.
- `RestrictedCoresPerGPU: auto`, on a node whose cores a site keeps beside each GPU, is the
  number of the partition that holds the node: nobody writes it twice.
- A changed `CoreSpecCount` is one of the changes a deploy refuses until it is accepted
  ([below](#a-change-on-a-running-cluster)), one that auto works out too.
- Fewer cores for CPU jobs than before: those running keep theirs, and GPU jobs may wait for
  cores beside free GPUs until they end. A CPU job already waiting that asks for more than is
  now left stays waiting (`PartitionCpuLimit`): its owner cancels it, or lowers its CPUs.

A changed `DefCpuPerGPU` or `DefMemPerCPU` reaches the jobs that start after it, those already
queued too: Slurm sizes every GPU job of the submit policy's `gpu_jobs_use_defaults` when it
starts. A running job's cannot be changed.

Every partition's `DefMemPerCPU` is `auto` (`slurm_partition_conf_defaults`), worked out at each deploy from the partition's nodes: the memory
Slurm gives jobs on a node (`RealMemory` less `MemSpecLimit`) divided by its usable CPUs
(`CPUs` less the threads of the cores it keeps for the system), down to a multiple of
32 MiB, the least over the nodes. A job that names no memory then gets its CPUs' share, a GPU job its GPUs' (with
`DefCpuPerGPU`), and a full node never holds more than jobs may: a changed `MemSpecLimit`
moves it, with nothing else to edit. Slurm's own default, `0`, gives such a job the whole
node's memory, so nothing fits beside it. The cores a node keeps are its `CoreSpecCount`,
or the whole cores of the CPUs its `CPUSpecList` names. A `DefMemPerCPU`, `DefMemPerGPU`
or `DefMemPerNode` the site sets, for a partition, in `slurm_partition_conf` or for the
whole cluster in `slurm_conf`, takes its place: `slurm.conf(5)` makes the three mutually
exclusive, and one layer setting two is refused.

In a GPU partition CPU jobs share ([below](#cpu-jobs-on-gpu-nodes)) `auto` counts the CPUs
jobs can hold there, not every CPU: on each node its GPUs' and, beside them, as many as the
node that leaves the fewest. Otherwise the node with the most cores, which nobody's GPU gets,
would lower every job's memory. A node of more cores or fewer GPUs then gives its CPU jobs as
many as the memory left beside its GPUs' jobs is enough for.

A number of the site's own in place of `auto` bounds them the same way. Slurm never gives out
more memory than a node has, but CPU jobs that start first would hold what the GPUs' jobs
need, and leave GPUs idle. A number with which the GPUs' jobs alone take a node's memory is
refused. So round numbers can be chosen for every node at once: with 8 cores of two threads a
GPU and 3072 MiB a CPU each GPU brings 48 GiB, and on nodes of 455 GiB for jobs the CPU jobs
beside 8 GPUs get 22 CPUs and 66 GiB, whether the node has 96 cores or 144.

### One partition a GPU type

Put every node of a GPU type in one partition, whatever its cores, its memory and its number
of GPUs. A job may be offered to several partitions, but Slurm tries them one after another,
and a job that may preempt others does so in the first that lets it, before it looks at the
next. Inside one partition it takes a free GPU first and preempts only without one
(`node_scheduler.c`, `cons_tres` `_run_now`; both seen on 26.11.1). On one cluster of two GPU types,
each divided over two partitions, about 1080 of a month's 2600 preemptions of GPU jobs whose
successor is known fell where the other partition had room, 1480 GPU hours of work.

What divides them is that a partition has one `DefCpuPerGPU` and one `DefMemPerCPU`. There are
two ways past it:

- **The same numbers for all.** The nodes of more cores give a GPU what the others give, and
  the cores left over go to jobs without GPUs, as far as the node's memory reaches. Slurm as it
  is released does this.
- **Each node its own numbers**, with the patch `nodedefaults`, which `roles/slurm` builds in by
  default ([slurm-patches.md](slurm-patches.md)): every node gives its GPUs all it has for them, and
  no core or memory is left that nothing can use.

Where jobs preempt, a deploy says of each GPU type whether it is divided. To join partitions
without ending a job (Slurm ends every job of a partition that goes, a waiting one too):

1. Add the new partition and name it in the submit policy (`gpu_partitions`,
   `cpu_partitions`) instead of the old ones, which stay in `slurm_partitions` with
   `State: DRAIN`. Their CPU jobs' partitions stay with them, closed too. Deploy.
2. Move the jobs that wait, as root: `scontrol update JobId=<id> Partition=<new>`, those
   without GPUs to the new partition's CPU ones.
3. Once `squeue -p <old>,<old>.cpu` is empty, at the latest after the longest `MaxTime`, take
   the old ones out and deploy again (`slurm_conf_accepted_changes`).

### Which node a job fills first

A job of one GPU should take the last free GPU of a node in use, not open an empty node that
a job of eight could have had. One setting says the order, each node's `Weight`, the lowest
first. It is `auto`, the number of the node's GPUs (`slurm_node_policy_defaults`): nodes with
fewer, which can never hold the largest job, come first, and nodes with as many stand alike.
A site's own number (`slurm_node_policy`, `slurm_node_conf`) takes its place.

- **Inside a partition** Slurm goes by `Weight` itself.
- **Between partitions** it does not: a job offered to several is tried in the order of its
  list. The submit policy therefore lists them by the least `Weight` of their nodes, those of
  one weight as `gpu_partitions` and `cpu_partitions` name them.
- **Among nodes of one weight** the patch `nodedefaults` ([slurm-patches.md](slurm-patches.md))
  has a job with GPUs take the node with the fewest free ones that holds it, as it starts.
  Slurm without it takes the first by name that holds the job. It has a best
  fit by free CPUs, but a GPU job's view of each node is first cut to the CPUs the job needs,
  so all look alike (26.11.1, `eval_nodes.c`; seen in its log with
  `DebugFlags=SelectType`).

Replaying three weeks of one cluster's jobs, their times varied twenty times, over 30 and 33
GPUs of two types: four GPUs were free but no four of one node 10.3 and 11.6 % of the time in
a fixed order of the nodes, 7.6 and 8.0 % with the fullest node first at every start.
`job_submit.lua` cannot do this: it sees a job when it is
submitted, not the nodes as they are when it starts.

### CPU jobs on GPU nodes

For each GPU partition of a submit policy that lets CPU-only jobs in (`gpu_nodes_shared`,
with `gpu_jobs_use_defaults`), whether it sends them there or they name it, the role adds
`<partition>.cpu` over the same nodes: `MaxCPUsPerNode` is the threads of the cores a node
has left once every GPU is held (its cores less the system's and `DefCpuPerGPU` for each
GPU), the rest the partition's own settings. Slurm has that limit for a partition, not for a
node, so where a partition's nodes leave different numbers each kind gets its own,
`<partition>.cpu` those that leave the least, then `<partition>.cpu2` and so on: every node
gives CPU jobs exactly what its own GPUs leave, and nobody has to split the partition people
see. A job is offered those that can hold it. A site names neither the
partitions nor the numbers: they follow `DefCpuPerGPU` and the nodes at each deploy. A deploy is
refused where nothing is left for CPU jobs or the GPUs ask for more cores than a node has;
where no CPU job is to run there, set `gpu_nodes_gpu_only`.

Nodes with a `DefCpuPerGPU` of their own ([slurm-patches.md](slurm-patches.md)) need none of
this: Slurm itself leaves their free GPUs the CPUs they bring, in any partition. One partition
the site names over all of them then takes the CPU jobs.

A partition whose nodes set `RestrictedCoresPerGPU`, or that sets its own `MaxCPUsPerNode`,
keeps that and gets no second one, and so does one that also holds nodes without GPUs. The
second partition counts cores where `RestrictedCoresPerGPU` names them. Measured on Slurm
26.11.1: with named cores a GPU job whose GPUs hang on two sockets may take the free cores of
the first and leave some of its own idle, which no CPU job may have; and a node whose GPUs
hang on one socket of fewer cores than they bring is set `INVAL`. With counted ones a CPU job
may sit on a core near a GPU, whose job then gets one farther off.

- Changing over (a first deploy, or `RestrictedCoresPerGPU` taken out): running jobs go on.
  A CPU job already waiting stays in the partition itself and starts by the old rules; its
  owner moves it with `scontrol update JobId=<id> Partition=<partition>`, unless it asks for
  more than a node now leaves. In Slurm's own output and accounting CPU jobs are in
  `<partition>.cpu` from then on.
- From `RestrictedCoresPerGPU` to this, in one deploy: take the key out of the nodes'
  settings (`slurm_node_conf`, `slurm_node_policy`); nothing else changes in the site's
  config, and the limit is the number CPU jobs had on a node before. The deploy writes the
  submit policy, which keeps to the partitions slurmctld has, then restarts slurmctld on
  the new `slurm.conf`; `slurm_conf_risky` holds nothing of it back. Right after, move the
  CPU jobs that wait, as root for each such partition, or each starts by no limit at all
  and may take the cores of a free GPU until it ends (33 CPUs held of 28, measured):

  ```bash
  P=<partition>
  squeue -h -t PD -p $P -O JobArrayID:30,tres-alloc:200 | awk '$2 !~ /gpu/ {print $1}' |
    xargs -r -I@ scontrol update JobId=@ Partition=$P.cpu
  ```

  Partitions may change over one by one. Until the last has, a CPU job sent to several
  goes to the second partition of those that have one.
- Closing a partition by hand takes both names: `scontrol update PartitionName=<name> State=DOWN`.
- Going back: Slurm ends every job of a partition that goes, waiting ones too, so the deploy
  refuses it (`slurm_conf_accepted_changes`). First `scontrol update
  PartitionName=<partition>.cpu State=DRAIN`, from when the policy sends new CPU jobs to the
  partition itself; move the waiting ones as root (`scontrol update JobId=<id>
  Partition=<partition>`) and let the running ones end.

### Who waits for whom

Slurm plans by whole nodes. A job that waits for a node holds back every later job there that
would still run when it is planned to start, in another partition too and whatever the two
need, so a GPU job may stand beside free GPUs behind a CPU job that waits for cores, and a CPU
job beside free cores behind a GPU job. The CPU jobs' `MaxCPUsPerNode` keeps apart what runs,
not what is planned: a CPU job whose cores are all taken still gets a node kept for its start.
With the patch `nodedefaults` ([slurm-patches.md](slurm-patches.md)), built in by default, there is
none of this on nodes with a `DefCpuPerGPU`: there the two kinds of job are planned apart. Without it
two settings change that, each with a price; the first is on. A third way has none, where
CPU-only jobs may have a QoS of their own on GPU nodes: `gpu_partition_cpu_qos` of the submit
policy ([README](README.md)), whose flag `NoReserve` frees both directions; the two below are
for a cluster whose people's QoS must stay on their CPU jobs:

| Setting | What it does | Its price |
|---|---|---|
| `slurm_gpu_jobs_first: true` | CPU jobs on GPU nodes stand one `PriorityTier` below the GPU jobs: none of them holds back a GPU job | they wait longer, behind every GPU job that waits; a partition that keeps `RestrictedCoresPerGPU` has no second one to lower, so nothing changes there |
| `slurm_queue_reserve_after: <seconds>` | a job holds back others only once it has waited so long (`bf_min_age_reserve`); until then whatever fits starts | a large job is overtaken by small ones for that time |

Measured on an emulated cluster (26.11.1), four shapes of node, each with a random load a
little over what it holds, 200 readings a run:

| | Neither | GPU jobs first | Reserve after a quarter of a large job's wait | After its whole wait | After a day |
|---|---|---|---|---|---|
| Readings with a GPU job beside free GPUs, held back by a CPU job | 14-20 % | 0 | 8-13 % | 5-10 % | 0 |
| Mean wait of jobs of half the GPUs or more | 1 | 0.7 | 1.1 | 1.0 | 1.0 |
| Mean wait of smaller GPU jobs | 1 | 0.7 | 1.0 | 0.7 | 0.6 |
| Mean wait of CPU jobs | 1 | 1.4 | 1.0 | 1.0 | 1.0 |
| Longest wait of any large job | 1 | 0.7 | 0.9 | 1.0 | 1.7 (up to 3 on one shape) |

The waits are shares of the first column, summed over the four; one run each, so a tenth or two
either way says nothing.

### Partitions another tool changes

A file the site keeps beside `slurm.conf`, which another of its tools edits (partitions
whose access it grants and takes away), is read at the end of `slurm.conf` with
`slurm_conf_includes`: Slurm reads an `Include <name>` line's file in its place
([slurm.conf(5)](https://slurm.schedmd.com/slurm.conf.html)). The role neither writes nor
removes such a file. Each is a bare name in the config directory, which is how
configless Slurm ships an included file to the nodes
([configless](https://slurm.schedmd.com/configless_slurm.html): "no path separators and the
file is located adjacent to slurm.conf"), and the controller must have it: the role
refuses one with a path or one that is not there, and Slurm's own parser reads the new
`slurm.conf` with them before it replaces the one in use.

```yaml
slurm_conf_includes: [urgent-partitions.conf]
```

## A site's own files

`slurm_conf_template` (and `slurm_cgroup_conf_template`, `slurm_gres_conf_template`,
`slurm_dbd_conf_template`) may still point at a site's own complete template; the
settings above then do not apply to that file. To move from one to the settings, state
them and compare:

```bash
ansible-playbook playbooks/slurm-cluster/slurm-conf-compare.yml
```

It renders both on the controller, from the facts the last deploy cached, and lists
every setting they disagree on (every global key, and every node, partition and
gres.conf line field by field), the site's file first; it fails on any. The database
password is compared as a placeholder. When it lists nothing, drop the `*_template` line
and the file.

## A change on a running cluster

slurmctld starts on any file it can parse, and a started unit says nothing about the
nodes, the partitions or the jobs. A deploy that changes these files on a running
controller is therefore held to what the change says, in this order:

1. **The change is worked out before anything is written** (`tasks/conf-change.yml`):
   each file on the controller against this run's rendering, setting by setting, the
   comparison above. The run prints it (`Show what this run changes in the Slurm config
   files`), so its record says what it did. No line: no setting changes.
2. **A change the manual says costs jobs or state is refused**, with the manual's
   reason, before anything is written: `ClusterName`, `StateSaveLocation`,
   `SelectType` ("all job information (running and pending) will be lost"),
   `SelectTypeParameters`, `SwitchType`, `AuthType`, `CredType`, `ProctrackType`,
   `TaskPlugin`, `SlurmUser`, `SlurmdSpoolDir`, the ports, every `AccountingStorage*`
   setting (where accounting is, how it is reached, what it enforces and records;
   slurmdbd's `Storage*`, `AuthType`, `SlurmUser`), cgroup.conf's `CgroupPlugin`, `CgroupMountpoint`,
   `CgroupSlice` and `IgnoreSystemd`, gres.conf's `AutoDetect` and any line of a node
   in service, a node that goes or whose registered fields change (`CPUs`, the socket
   and core counts, `RealMemory`, `Gres`, `CoreSpecCount`, `MemSpecLimit`, its
   address), and a partition that goes. Another spelling of the same value
   (`TaskPlugin=affinity,cgroup`) is no change, nor is a key written at Slurm's default
   and then left out (`AuthType=auth/munge`, `SwitchType=switch/none`; the table of
   defaults is `plugins/filter/slurm_conf.py` `DEFAULTS`): the comparison lists it, "the
   same to Slurm". Where the change is meant (the nodes
   drained, no job to lose), the refusal prints the line to pass for that run; a line
   accepts one value:

   ```bash
   ansible-playbook playbooks/slurm-cluster/slurm.yml \
     -e '{"slurm_conf_accepted_changes": ["node node01: RealMemory=64000"]}'
   ```
3. **Slurm's own parser reads the new slurm.conf before it replaces the old** (the
   template's `validate`, a client command that parses the file and contacts nothing): a
   key or value it refuses stops the run with the controller untouched.
4. **What slurmctld holds is read before and after** (`library/slurm_conf_guard`): its
   settings (`scontrol show config`), each node's configured fields and state, each
   partition, the jobs it knows, the accounting database's associations. After the
   restart, and again after the nodes fetched the files, the first four may differ only where the
   files do (a setting by its key, a node by its line or its gres.conf lines, a partition
   by its line); a node that was in service must still be; a job it knew must still be
   known or have ended in the accounting database. It must stay so for 15 seconds within
   `slurm_conf_settle` (120): a node's registration is what places it out of service.
   A node whose own fields or gres.conf lines the files change (an accepted change)
   registers what it had until it fetches the files, and slurmctld drains it for that
   (`INVALID_REG`): it is judged after the nodes fetched them. One that was in service
   is waited for until it registers as configured and is then returned to service
   (`tasks/nodes_reregistered.yml`); one that does not within the settle time fails the
   run. The same is done for it when the previous files come back.
5. **On any failure the previous files come back** (`tasks/controller_restart.yml`),
   slurmctld is restarted on them, the nodes fetch them again if they had fetched the
   new ones, and the run fails with what was found and slurmctld's journal. A
   slurmdbd.conf slurmdbd does not come up on is put back the same way, and so is one
   it comes up on with other associations than before (another or an emptied
   database): those are compared as soon as slurmdbd answers, before the run adds any
   account or user, so the role's own additions never count against the change.
6. **A run that is cut short is finished by the next.** Before it writes the first file a run
   keeps what slurmctld ran on (`slurm-conf-under-way.json` in deepops' state directory,
   root's alone), and removes it once the files are applied or put back. A later run that
   finds it compares with that, not with the files on the disk, so it restarts slurmctld,
   holds the restart to the whole difference, and has what to go back to.

A setting that follows another in a way the role does not know (the run names it as
unexplained) is let through with `slurm_conf_accepted_effects: [ListedKey]`.

What this cannot do: Slurm has no dry run (`slurmctld` has no test option), so a plugin
it cannot load or a node line it rejects shows only at the restart, which the role then
undoes; and the jobs' own behaviour under a changed setting is not read, only that
slurmctld still holds them.
