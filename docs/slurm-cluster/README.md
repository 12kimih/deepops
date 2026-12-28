# Slurm Deployment Guide

Deploying a GPU cluster with Slurm.

- [Slurm Deployment Guide](#slurm-deployment-guide)
  - [Requirements](#requirements)
  - [Installation Steps](#installation-steps)
  - [Slurm Validation](#slurm-validation)
  - [Using Slurm](#using-slurm)
  - [Customizing the Slurm configuration](#customizing-the-slurm-configuration)
  - [Prolog and Epilog](#prolog-and-epilog)
  - [Node Health Check](#node-health-check)
  - [Monitoring Slurm](#monitoring-slurm)
  - [Centralized syslog](#centralized-syslog)
  - [Configuring shared filesystems](#configuring-shared-filesystems)
  - [Installing tools and applications](#installing-tools-and-applications)
  - [Pyxis and Enroot](#pyxis-and-enroot)
  - [Large deployments](#large-deployments)
  - [Identity across the cluster](#identity-across-the-cluster)
  - [Rebooting the cluster](#rebooting-the-cluster)
  - [When a node will not finish booting](#when-a-node-will-not-finish-booting)
  - [Out-of-band management](#out-of-band-management)
  - [Utility playbooks](#utility-playbooks)
  - [Uninstalling Slurm](#uninstalling-slurm)

## Requirements

- Control system to run the install process
- One server to act as the Slurm controller/login node
- One or more servers to act as the Slurm compute nodes

## Installation Steps

1. Install a supported operating system on all nodes.

   The supported ones are in [Platforms](../deepops/platforms.md). Use the site's own installer, [MAAS](../pxe/maas.md) or another one; DeepOps starts from an installed OS. On Rocky Linux the compute nodes can instead boot a node image the head node builds: [Warewulf](./warewulf.md).

2. Set up your provisioning machine.

   This installs Ansible and what it needs on the machine the deploys run from ([Ansible guide](../deepops/ansible.md)).

   ```bash
   # Install software prerequisites and copy default configuration
   ./scripts/setup.sh
   ```

3. Create and edit the Ansible inventory.

   The inventory lists the cluster's servers and their roles. The previous step started one in `config/`.

   Edit the inventory:

   ```bash
   # Edit inventory
   # Add Slurm controller/login host to `slurm-master` group
   # Add Slurm worker/compute hosts to the `slurm-node` groups
   vi config/inventory

   # (optional) Modify `config/group_vars/*.yml` to set configuration parameters
   ```

   > Note: Multiple hosts can be added to the `slurm-master` group for high-availability. You must also set
   > `slurm_enable_ha: true` in `config/group_vars/slurm-cluster.yml`. For more information about HA Slurm deployments,
   > see: https://slurm.schedmd.com/quickstart_admin.html#HA

4. If running on a cluster where you intend to configure [Multi-Instance GPU](https://www.nvidia.com/en-us/technologies/multi-instance-gpu/), consult the [Slurm NVML documentation](./nvml.md).

5. Verify the configuration.

   ```bash
   ansible all -m raw -a "hostname"
   ```

6. Install Slurm.

   ```bash
   # NOTE: If SSH requires a password, add: `-k`
   # NOTE: If sudo on remote machine requires a password, add: `-K`
   # NOTE: If SSH user is different than current user, add: `-u ubuntu`
   ansible-playbook -l slurm-cluster playbooks/slurm-cluster.yml
   ```

## Slurm Validation

A Slurm validation playbook is provided. Please refer to
"[slurm-validation.yml](../../playbooks/slurm-cluster/slurm-validation.yml)".

The validation playbook verifies that Pyxis and Enroot can run GPU jobs across
nodes by running the NCCL all-reduce and all-to-all tests. Its parameters, each with its default and
meaning, are the `vars:` at the top of the playbook; override any with `-e`:

| Parameter | What it sets |
|---|---|
| `base_container` | the image the NCCL tests are built in: `ngc_ready_pytorch_container` (pinned NGC PyTorch, [versions.md](../deepops/versions.md)) by default, or a `.sqsh` path |
| `compile_nccl_tests`, `nccl_tests_container` | build the tests into this `.sqsh` file (default), or run a container that already has them; the build takes the release `nccl_tests_version` pins in `roles/deploy_defaults`, checked by its SHA-256 |
| `num_nodes`, `num_gpus`, `partition`, `timelimit` | the job's shape; empty `num_nodes` takes every idle node in the partition |
| `allreduce_command`, `alltoall_command`, `srun_exports`, `srun_options` | the test commands (an empty `alltoall_command` skips it) and extra `srun` settings (the step's) |
| `require_gpudirect_rdma` | with an active RDMA port, fail a run where no connection between nodes used GPUDirect RDMA (`true`; `false` only where every GPU is on another CPU socket than every adapter) |
| `min_bandwidth_fraction` | the share of the hardware's bandwidth the allreduce must reach at its largest size (`0.6`; `0` turns it off): between N nodes, the traffic each node sent (algbw x 2(N-1)/N) against the active RDMA ports of the slowest node; on one node, its bus bandwidth against the NVLink of each GPU (not judged without NVLink). Lower it where PCIe inside the nodes is slower than their network |
| `sbatch_options` | extra `sbatch` settings (the allocation's: `-w <nodes>`, `--account`, `--qos`) |
| `cleanup` | delete the built `.sqsh` afterwards |

The `base_container` must already have NCCL and MPI. Each step is a batch job that
waits for itself (`sbatch --wait`) and runs `srun` inside it, so the playbook also runs
where `interactive_jobs: false` refuses `srun` outside a batch job. The job's output is
written beside `nccl_tests_container`, a directory the nodes must see (your home).

Please refer to the following examples and adopt for your environment.

NOTE: This will use Pyxis to download a container.

1. Example to run on all idle nodes with default behavior.

   ```bash
   ansible-playbook -l slurm-cluster playbooks/slurm-cluster/slurm-validation.yml
   ```

   This will create a container "`${HOME}/enroot_images/nccl_tests_slurm_val.sqsh`"
   which has to be manually deleted later if desired.

2. Example to run on 2 nodes, use a custom location
   for compiled nccl container, disable UCX and HCOLL, then cleanup.

   ```bash
   ansible-playbook -l slurm-cluster playbooks/slurm-cluster/slurm-validation.yml \
     -e '{nccl_tests_container: "${HOME}/enroot_images/nccl_tests_torch_val.sqsh"}' \
     -e '{num_nodes: 2}' \
     -e '{srun_exports: "NCCL_DEBUG=INFO,OMPI_MCA_pml=^ucx,OMPI_MCA_coll=^hcoll"}' \
     -e '{cleanup: True}'
   ```

3. Example to run on 1 node using an existing NCCL test container from a site registry.
   ```bash
   ansible-playbook -l slurm-cluster playbooks/slurm-cluster/slurm-validation.yml \
     -e '{nccl_tests_container: registry.example.com/hpc/nccl-tests:latest}' \
     -e '{compile_nccl_tests: False}' \
     -e '{num_nodes: 1}'
   ```

Pay attention to the playbook output in the terminal. The NCCL compilation and srun command will be printed. Pyxis and PMI are used with srun for orchestrating containers and multinode MPI. The results of "Out of bounds values" and "Avg bus bandwidth" are printed for each test. Any "Out of bounds values" fails the playbook: the result is wrong. With `NCCL_DEBUG=INFO` (the default `srun_exports`) the playbook also prints the transport of every NCCL connection between nodes, such as `NET/IB/GDRDMA` (a network plugin over the same adapters shows its own name, `NET/SPCX` in NGC images); where every node has an active RDMA port, a connection over sockets (`NET/Socket`), or no GPUDirect RDMA on any connection, fails it. A step on every node first prints its RDMA ports (present, active, their rate) and its GPUs' NVLink bandwidth; nodes whose active ports or rates differ fail the run (a port down or trained at a lower rate, which NCCL leaves out without a word), and so does an allreduce below `min_bandwidth_fraction` of that hardware's bandwidth. Between nodes it is judged by what each node sent, algbw x 2(N-1)/N for N nodes, not by nccl-tests' busbw, which counts ranks and so exceeds the network on a few nodes (twice it on two). The playbook prints the percentage either way. The NCCL test results are written out to "`/tmp/nccl_tests.out`" after a successful playbook run. If running NCCL tests fails the error results are saved to "`/tmp/nccl_tests.err`". Refer to these file for detailed analysis.

## Using Slurm

[Using Slurm](slurm-usage.md) holds the first commands and jobs, and a
["Hello World" with MPI](../../workloads/examples/slurm/mpi-hello/README.md) to try.

## Customizing the Slurm configuration

The `slurm.conf`, `cgroup.conf`, `gres.conf` and `slurmdbd.conf` files come from the
`slurm` role's templates, rendered from settings: deepops' defaults under the site's own
(`slurm_conf`, `slurm_cgroup_conf`, `slurm_gres_conf`, `slurm_dbd_conf`), each node's
line from what the role measures there, with the cores its system keeps and those a GPU
brings a job worked out from it ([Sizes](slurm-conf.md#sizes)), under `slurm_node_policy` and the host's
`slurm_node`, and the partitions from `slurm_partitions`. Every key is checked against
Slurm's own parameter list: [Slurm's config files from settings](slurm-conf.md).
They live on the controller only: the nodes fetch them from `slurmctld` (configless).

A site may still point `slurm_conf_template` (or the cgroup, gres and dbd ones) at its
own complete template; `playbooks/slurm-cluster/slurm-conf-compare.yml` lists how it
differs from the settings. The controller refuses a `slurm.conf` without
`enable_configless` in `SlurmctldParameters`, with a `ClusterName` other than
`{{ slurm_cluster_name }}`, or with a `PluginDir` other than the packages'; leave
`PluginDir` out. Keep `MetricsType=metrics/openmetrics` for the Prometheus scrape.

Optional submit-time routing (e.g. GPU jobs to per-GPU-type partitions) is available
by setting `slurm_job_submit_plugins: "lua"` and the site's `slurm_job_submit_policy`
(see `config.example/group_vars/slurm-cluster.yml`), which names only what differs from
`slurm_job_submit_policy_defaults` (`roles/slurm_paths`). The role renders
`roles/slurm/templates/etc/slurm/job_submit.lua.j2` from it: it routes by GPU type and
sends CPU-only jobs to a CPU partition; optionally it also pins GPU jobs to every
partition of their type (`force_gpu_partition`), sizes them by the partition defaults
alone (`gpu_jobs_use_defaults`: CPU options dropped, memory options rejected, at most
one task per GPU; the same GPUs bring the same CPUs and memory however the job is written,
below), gives CPU-only jobs the partition's memory per CPU alone
(`cpu_jobs_use_default_memory`: they choose their CPUs, memory options are rejected) and keeps interactive GPU sessions on a QoS matching
one of `interactive_gpu_qos`. Where GPU jobs size themselves, `max_cpus_per_gpu` caps
their CPUs; `interactive_jobs: false` refuses every `srun` and `salloc` outside a batch
job. `gpu_nodes_gpu_only` refuses a CPU-only job in a GPU partition, for nodes whose
`RestrictedCoresPerGPU` keeps every core for its GPUs (`gpu_nodes_shared` lets one in
where cores are left over). `partition_access` opens a partition to the people it lists only, each until the end
of a day or until taken off: an approval that has ended needs no deploy and no timer.
So that people need name neither an account nor a QoS, `accounts` charges each job to
the `gpu` account on GPU nodes, a CPU-only job there too, and to the `cpu` one in a CPU
partition (a `kept` account such as the administrators' stays; an update of a waiting job
keeps to the rule). It is for a cluster whose CPU and GPU nodes are two pools that each
person competes for apart: what somebody had of one then takes nothing from their
fairshare on the other. Where every node has GPUs, one account does. `time_qos` gives a
job in a CPU partition that names no QoS the first tier whose `max` holds its `--time`
(and moves it when an update changes the time), and `gpu_partition_qos` gives one in a
GPU partition its QoS. `gpu_partition_cpu_qos` gives CPU-only jobs there one of their own,
with `flags: [NoReserve]` in the accounting file: Slurm plans by whole nodes, so a CPU job
that waits for cores holds back a GPU job beside free GPUs, and a GPU job that waits holds
back a CPU job beside free cores ([Who waits for whom](slurm-conf.md#who-waits-for-whom)).
On that QoS a job plans nothing ahead: it starts at once where cores are free and holds
nobody back. It needs nodes that keep their GPUs a share of the cores, or it would take
what a GPU job was planned on; the role refuses it elsewhere, and a QoS without the flag.
`qos_licenses` puts one license of a name on every job of the QoS it lists, for a limit
Slurm has no other way to say: a partition QoS the GPU partitions share
(`QOS=` on each, `MaxTRESPerUser=license/<name>=1`) then lets each person run one job of
those QoS at a time, across the partitions; declare the license in `slurm_conf.Licenses`
(the role tracks every declared license in `AccountingStorageTRES`). Slurm counts a job's
usage in its own QoS and in its partition's (`acct_policy.c`), so other QoS on those
partitions are not limited by it. Only a GPU job carries it, so CPU-only jobs may run on
a QoS of the same name. `cpu_job_license` lets both kinds of jobs share one ladder of QoS
with a cap on CPUs for CPU-only jobs alone: each of those in `cpu_partitions` carries that
license, one for each CPU it will hold, and `MaxTRESPerUser=license/<name>=256` on a QoS
counts them (`qos` and `usage` say it as CPUs). Declare it with more licenses than the
cluster has CPUs. The CPUs, tasks and nodes of a waiting CPU-only job then do not change
in an update; one moved to GPU nodes takes `gpu_partition_qos`. `gpus_per_node_by_qos` gives a QoS its own GPU counts
per node, over its partition's. `qos` says under its table only the limits per person: each
QoS's, and the caps on queued jobs of the accounts jobs are charged to (`accounts` `cpu`
and `gpu`); the rest of the policy is for the user pages to explain.
Every job's tasks ask for their CPUs in whole cores where a task takes whole cores
(`CR_ONE_TASK_PER_CORE`), so a QoS limit on `cpu` (CPUs, threads) judges at submission
what the job is allocated. Requests slurmctld would refuse with a message that hides why
are refused with the reason: GPUs on a CPU partition, a QoS the policy's account does not
hold, more CPUs on a node than its cores leave a CPU-only job (after `CoreSpecCount` and
`RestrictedCoresPerGPU`), or in all than the partition's nodes leave together, `--gpus-per-socket` on nodes with `RestrictedCoresPerGPU`, and
GPUs of no named type where the partitions hold different types. One partition may hold
several (`gpu_partitions` lists it under each): a request that names its type passes there,
one that does not is refused with the types, also when the job names no partition and
Slurm's default one is such. What the policy notes about a job it
changed reaches the user only when it accepts the job.

How a GPU job gets its share under `gpu_jobs_use_defaults` depends on the nodes. Where a
core holds one CPU, the policy sets no CPUs and no memory: Slurm gives them by the
partition the job starts in, so a type's partitions may differ (`DefCpuPerGPU` 8 on one, 10
on another) and a job offered to both gets each one's own. Its GPUs and tasks are said per
node, as Slurm reads other forms differently. An `srun` rank gets its part of the job's CPUs
from the task prolog (`task-prolog.d/40-rank-cpus`), which sets `SLURM_CPUS_PER_TASK` in the
batch script of a job of several tasks a node; a session (`salloc`, `srun` outside a batch
job) has none, so its ranks share the job's CPUs unless its `srun` names `-c`. Where a core
holds two (`CR_ONE_TASK_PER_CORE`), Slurm counts `DefCpuPerGPU` and memory per CPU otherwise
for a job that names tasks, so the policy works out the share itself, once, as
`--cpus-per-task` and memory per CPU; the role refuses partitions of one type that bring its
GPUs different shares there, and the policy a job that names such partitions together, one
moved to such a partition while it waits, and `--overcommit` (Slurm would then give the job
one task's share). Threads per core are each partition's own, so nodes of one thread a core
may stand beside nodes of two, in partitions of their own. A GPU partition without a
`DefCpuPerGPU` is refused, as its jobs would get one CPU. A part of a heterogeneous job is
offered one partition where a type's differ in memory per CPU: Slurm gives such a part the
memory of the last one it was tried in. A CPU-only job of one thread a core
(`--threads-per-core=1`, `--hint=nomultithread`) gets the memory of the whole cores it holds. On both, the task prolog clears the CPU options the policy
dropped from the batch script's environment, so the nodes have that part before the
controller has the policy (`roles/slurm/tasks/job_scripts.yml`).

Where CPU-only jobs may run on GPU nodes too (`gpu_nodes_shared`), they get the cores the GPUs leave, and no other: the
cores of a node less the system's and `DefCpuPerGPU` for each GPU. The role works that out
and writes a second partition over the same nodes for those jobs, `<partition>.cpu`, whose
`MaxCPUsPerNode` it is; every other setting is the partition's own. Nobody has to know it:
the policy sends each job to the one it belongs in, whichever it names, and `sq`, `usage`,
the metrics and the reports show the one partition; only Slurm's own commands tell the two
apart. Settings by which the GPUs leave no core, or ask for more than a node has, are
refused. How a site has it otherwise, and how to go back:
[slurm-conf.md](slurm-conf.md#cpu-jobs-on-gpu-nodes).

root's jobs (the GPU diagnostics, an administrator's) skip the rules that share the
cluster between users but are typed and routed like any. The logic is the same for every cluster; only the policy differs. `scripts/check.sh` renders it and runs `roles/slurm/tests/job_submit_test.lua`
on the result. A site's own Lua file still works: point `slurm_job_submit_template` at
a path not ending in `.j2` and it is installed as it is.

Because `config/` is git-ignored by DeepOps, keep your server-specific settings
and secrets there and manage that directory as a separate **private** repo:

```sh
scripts/setup.sh    # starts config/ from config.example (docs/deepops/configuration.md)
cd config && git init && git remote add origin git@github.com:yourorg/<cluster>-config.git
ansible-vault encrypt_string --prompt --name slurm_db_password   # vault each secret inline
```

See the comments in
[`config.example/group_vars/slurm-cluster.yml`](../../config.example/group_vars/slurm-cluster.yml)
for ready-to-copy examples.

QoS, accounts and every association's limits are declared in the accounting file and
applied with `sacctmgr`: [The Slurm accounting file](accounting.md).

## Prolog and Epilog

The default Slurm deployment includes a collection of prolog and epilog scripts that should be modified to suit a particular system.
For more information, see the [prolog/epilog documentation](slurm-prolog-epilog/README.md).

The prolog, the epilog and the task prolog are deployed as one set: either tag,
`--tags prolog` or `--tags epilog`, installs all of them with the libraries they share
(`roles/slurm/tasks/job_scripts.yml`, `prolog_epilog.yml`), since a part of one counts on
what a part of the other does. `tests/slurm-prolog-tags` refuses a task that carries
only one of the two.

`playbooks/slurm-cluster/slurm-jobs.yml` deploys the scripts, node access and the submit
policy without Slurm's packages, configuration or a restart: what a site that holds Slurm
back runs ([Holding Slurm back](slurm-upgrade.md#holding-slurm-back)), and the way to bring a
changed policy alone.

The cleanup that runs when a user's job ends is job-scoped: it never touches the user's other running jobs on the node. See [Job-scoped epilog cleanup](epilog-job-scoped-cleanup.md).

### Lua plugins

The Slurm packages are always built with Lua 5.4, so Lua plugins such as
`JobSubmitPlugins=lua` or `CliFilterPlugins=lua` load without any setting. Point
`slurm_job_submit_template` at your `job_submit.lua` (it goes to the controller only,
the one daemon that runs it) and test it with the same Lua slurmctld runs:
`lua5.4 roles/slurm/tests/job_submit_test.lua <path>`. See the
[Slurm documentation](https://slurm.schedmd.com/job_submit_plugins.html).

## How Slurm is installed

The `slurm` role installs SchedMD's own packages, Debian packages on Ubuntu and RPMs on
Rocky Linux, built from the checksummed release tarball (`slurm_checksums`) the way
[Slurm's admin guide](https://slurm.schedmd.com/quickstart_admin.html) describes for each.
`playbooks/slurm-cluster/slurm.yml` builds them once per version on each cluster's primary
controller (the group `slurm-primary`), in a container and as an unprivileged account, and
publishes them to a signed repository on storage the cluster's nodes share (`slurm_repo_dir`). Every node installs exactly `slurm_version` from it.
What the build uses on each platform is in
[Slurm packages, upgrades and renaming](slurm-upgrade.md#how-slurm-is-installed).

The nodes keep no copy of the configuration: `slurmctld` serves `slurm.conf`,
`gres.conf`, `cgroup.conf` and `plugstack.conf`
([configless](https://slurm.schedmd.com/configless_slurm.html)), `slurmd` fetches them
with `--conf-server`, login nodes through `sackd`. A configuration change on the
controller reaches them with `scontrol reconfigure`, which the role runs only once the
restarted `slurmctld` answers `scontrol ping`. A configuration it refuses never reaches
the nodes: the role puts the controller's previous files back, restarts `slurmctld` on
them and fails with its journal (`roles/slurm/tasks/controller_restart.yml`). Prolog and
epilog scripts stay on each node (configless ships only single files).

`slurmctld` serves its own metrics for Prometheus (`MetricsType=metrics/openmetrics`,
`/metrics/jobs`, `/metrics/nodes`, `/metrics/partitions`, `/metrics/scheduler` on its
port), which `roles/prometheus` scrapes.

Changing `slurm_version` on a running cluster, the first move from an older source
build included, is [the upgrade playbook](slurm-upgrade.md); a plain deploy refuses it.

## Node Health Check

The default Slurm deployment includes setting up [Node Health Check](https://github.com/mej/nhc). Slurm runs it on every node every five minutes (`HealthCheckInterval`, in any node state) to validate that the hardware and software is set up as expected. Nodes which fail this check will be automatically drained in Slurm to prevent jobs running on potentially broken nodes.

However, the default configuration that is generated by DeepOps is very basic, checking that CPU, memory, and GPUs are present, that a few essential services are running, and that no GPU has a fault that needs a reset. To customize this file, you can set the `nhc_config_template` variable to point to your custom file.
The [NHC docs](https://github.com/mej/nhc/blob/master/README.md) go into detail about the configuration language.

The generated configuration also asserts that the shared filesystems are mounted read-write, so that a node which lost one is drained rather than collecting failed jobs.
The list comes from `nhc_check_mounts`, which defaults to the mountpoints in `nfs_mounts` so that it stays in step with what the `nfs` role mounts; set it explicitly to check a filesystem DeepOps does not manage, or to `[]` to skip the check.
Each mountpoint gets a `check_file_test` before its `check_fs_mount_rw`: that walks into the directory, which triggers an `x-systemd.automount` entry nothing has accessed yet (see [slurm-nfs.md](slurm-nfs.md#mounting-reliably-at-boot)).

On a node with InfiniBand it drains the node when a port a deploy once found up (`roles/facts` `infiniband.fact`) is down or runs at another rate than the best it had (NHC's `check_hw_ib`, `nhc_check_infiniband`): NCCL, UCX and Storage Scale leave such a port out without a word, and every job between nodes runs at a fraction of the bandwidth. A port that is down during a deploy stays expected, and the deploy warns of it; take one the node is to do without off the list with `nhc_infiniband_unused`. A port never found up is named by the deploy, not checked.

On GPU nodes it drains a node whose current boot logged an XID listed in `nhc_gpu_drain_xids`: by default the XIDs whose immediate action in NVIDIA's [XID catalog](https://docs.nvidia.com/deploy/xid-errors/analyzing-xid-catalog.html) is a GPU reset or a reboot (a GPU fallen off the bus, uncontained ECC, GSP errors...).
Faults of the application itself (XID 13, 31, 43, 45, 94) leave the node in service.
It also drains a node whose row remapping is pending (applied at the next GPU reset) or has failed (no spare rows left, NVIDIA's RMA criterion; `nhc_gpu_check_remapped_rows`).
The drain reason names the XID and the GPU's PCI address. Reboot the node once its jobs end: NHC returns it to service by itself when the new boot is clean. A failed row remapping stays drained until the GPU is replaced.

It drains a node that went down without a shutdown three times within 24 hours, by its journal (`nhc_unclean_boots`): one that crashes, or that its watchdog resets (`roles/crash_restart`), over and over would take new jobs each time it is back. A node whose root filesystem is in memory (a node image) keeps no journal over a boot, so nothing there can tell: the alert `HostRebootsOften` counts its boots instead, and on any other node where the boots cannot be read NHC's log says that they were not judged, and why. It returns by itself once fewer are that recent; look at why it went down first (`journalctl -b -1 -e`, `ipmitool sel elist`).

To turn NHC off, set `slurm_install_nhc: false`: `slurm_health_check_program` follows it.

## Adding a node

A node is put into service by an admin once everything about it is proven, not by the
deploy that adds it: slurmctld drains it (`new node: not tested yet`) before its slurmd
first registers (`slurm_new_nodes_drained`).

1. Install the operating system, add the host to the inventory (`slurm-node`) and give it
   its host_vars. Upgrade every package before the first deploy, so the roles meet the
   versions the archive has now: `ansible <node> -b -m apt -a "upgrade=full update_cache=true"`.
2. Deploy everything on the controller and the node: `scripts/deepops/deploy.py -l <controller>,<node>`.
3. Set the firmware as on the other nodes of its model (threads per core, NUMA, sub-NUMA
   clustering, turbo), and its BMC with `playbooks/utilities/bmc.yml -e hostlist=<node>`, which
   `deploy.py` runs only where it ran before (`bmc_fan_mode`: a new board's quiet mode can leave its GPUs too hot). Then
   reboot: kernel parameters and the GPUs' ECC mode apply only then.
   `playbooks/utilities/package-upgrade.yml -e hostlist=<node> -e maintenance_force_reboot=true`
   does both and leaves a drained node drained.
4. Deploy again until `scripts/deepops/deploy.py --list` names nothing for the node, and compare
   it with the others: `playbooks/utilities/fleet-consistency.yml` (packages, kernel, and the
   firmware and GPU settings of its model), `slurmd -C`, `/proc/cmdline`.
5. Open it to the testers alone. A drained node runs no job, in a reservation neither, so
   the reservation comes first:

   ```bash
   scontrol create reservation reservationname=new-node nodes=<node> users=<admin> \
     starttime=now duration=infinite flags=ignore_jobs
   scontrol update nodename=<node> state=resume
   python3 scripts/validation/validate_slurm.py --json --reservation new-node
   ```

   Add a job on every GPU at once, `dcgmi diag -r 3`, and the shared file systems as an
   ordinary user.
6. `scontrol delete reservationname=new-node` puts it into service. If a test failed, drain
   it before the reservation goes.

## Changing a node's GPUs

After GPUs were added, removed or replaced in a node, drained and empty:

1. Set the node's new counts in its host_vars (`slurm_gres`) and deploy
   `playbooks/slurm-cluster/slurm.yml` and `nhc.yml` (NHC's expected GPU count).
2. Give the new GPUs the settings of the others: `playbooks/nvidia-software/nvidia-ecc.yml` for the
   ECC mode (a new card comes with its maker's).
3. `scontrol show node <node>` must show the new count under `Gres`. Slurm keeps the order of a
   node's GPUs by their UUIDs: cards after the others are taken in by themselves, but one that
   comes before them (the order is by PCI address) is refused, and the node keeps its old count
   and is drained with `GPU UUID order does not match the saved order`. When the new order is
   right, `scontrol update nodename=<node> state=resume` drops the saved one and the next
   registration (`systemctl restart slurmd` on the node) saves the new. Only a node drained
   for that reason drops it: one drained by hand is resumed first, drained again by Slurm with
   that reason at its next registration, and resumed once more. A maintenance reservation
   on the node keeps jobs away meanwhile.
4. Test it before users come: `dcgmi diag -r 3` and a job on every GPU of the node.

## Monitoring Slurm

As part of the Slurm installation, Grafana and Prometheus are both deployed.

The services can be reached from the following addresses:

- Grafana: http://\<slurm-metric\>:3000 (`grafana_port`)
- Prometheus: http://\<slurm-metric\>:9090 (`prometheus_port`)

Each job's energy, and each lab's share of the cluster's over a month, can be kept in a
daily ledger beside the usage bill: [Energy ledger](energy-ledger.md)
(`slurm_enable_energy_ledger`, off by default).

What Prometheus, the log server and the accounting delete by age can be kept compressed on
a larger disk: [Record archive](record-archive.md) (`slurm_enable_record_archive`, off by
default).

The cluster's state can be mailed once a day to those who do not read the alert channel:
[Status mail](status-mail.md) (`slurm_enable_status_mail`, off by default).

## Centralized syslog

The cluster nodes forward their syslog to the first Slurm controller by default; set these to false in your DeepOps configuration to turn it off:

```
slurm_enable_rsyslog_server: false
slurm_enable_rsyslog_client: false
```

For more information about our syslog forwarding functionality, please see the [centralized syslog guide](../misc/syslog.md).

Administrators can search every host's lines in Grafana: [Log search](log-search.md)
(`slurm_enable_log_search`, off by default).

## Configuring shared filesystems

For information about configuring a shared NFS filesystem on your Slurm cluster, see the documentation on [Slurm and NFS](./slurm-nfs.md). Sharing the NFS server's disks by cgroup weight with a measured model is [I/O sharing on the NFS server](./io-fairness.md), off by default.

## Installing tools and applications

You may optionally choose to install a tool for managing additional packages on your Slurm cluster.
See the documentation on [software modules](./software-modules.md) for information on how to set this up.

## Pyxis and Enroot

[Pyxis](https://github.com/NVIDIA/pyxis) and [Enroot](https://github.com/NVIDIA/enroot) are installed by default and can be disabled by setting `slurm_install_enroot` and `slurm_install_pyxis` to no. They are the supported, release-validated container runtime for Slurm in DeepOps.

The per-user directories containers keep around jobs, and what creates and removes each, are listed in [the job environment](./job-environment.md).

On the login nodes each person's login can have its own `/tmp` and `/var/tmp`, as each job has: [each login's own /tmp](./login-private-dirs.md), off by default (`slurm_enable_login_private_dirs`).
What people leave running there over time is told apart from what they keep on purpose and, kind by kind, ended or only recorded: [login leftovers](./login-leftovers.md) (`login_leftovers_<kind>_mode`, `enforce` by default). A program that keeps asking the scheduler, or weighs a tree on the shared storage, is ended too: [login load](./login-load.md).

To build images from a Dockerfile, users run rootless Podman in a CPU job and import the result with `enroot import podman://IMAGE`; see [Building container images with rootless Podman](../container/podman.md). It is installed on the compute nodes by default (`slurm_install_podman`).

Singularity lives on upstream as [Apptainer](https://apptainer.org/), which keeps its `singularity` command and SIF images. DeepOps installs it unprivileged (no setuid) on every host with `slurm_enable_apptainer: true`; see [Apptainer](../container/apptainer.md).

## GPU graphics and video

The full NVIDIA driver is installed, so jobs can render on the GPUs (OpenGL, EGL or
Vulkan, with no display) and encode and decode video on them (NVENC, NVDEC);
`nvidia_driver_headless` keeps only CUDA. See [GPU graphics and video in jobs](./gpu-graphics.md).

## Large deployments

To minimize the requirements for the cluster management services, DeepOps deploys a single Slurm head node for cluster management, shared filesystems, and user login. However, for larger deployments, it often makes sense to run these functions on multiple separate machines.
For instructions on separating these functions, see the [large deployment guide](./large-deployments.md).

## Stateless nodes

On Rocky Linux the head node can boot the compute nodes over the network from a node
image with Warewulf 4, off by default (`slurm_enable_warewulf`): see
[Warewulf: stateless nodes booted from a node image](./warewulf.md).

## IBM Storage Scale (GPFS) file systems

Hosts and node images that mount a site's existing IBM Storage Scale cluster get its
client from the site's own copy of IBM's packages, off by default
(`slurm_enable_storage_scale_client`): see [IBM Storage Scale client](./storage-scale-client.md).

## Identity across the cluster

Slurm resolves a job's supplementary groups on the submit node and ships the resulting
**numeric** GIDs into the job, while a direct SSH login resolves them on the node
itself. Anything that depends on group membership therefore has to be made consistent
deliberately, or it will behave differently depending on how the user arrived:

- [Docker access from inside Slurm jobs](./docker-in-slurm-jobs.md) -- why adding a user
  to the `docker` group on a compute node has no effect inside a job, and how to
  publish a socket group that does work.
- [Administrator sudo on a Slurm cluster with a directory](./cluster-sudo-netgroup.md) -- why
  `sudo` group membership gives two different answers on the same node, and how a
  directory (NIS or LDAP) netgroup avoids it.

`playbooks/utilities/check-id-consistency.yml` asserts that every group the
directory (NIS or LDAP) publishes resolves to its pinned GID on every node.

## Egress policy

[Egress policy](./egress-policy.md) -- where users may connect outside the cluster
(web, DNS, NTP and rate-limited SSH), client SSH defaults, inbound filtering, and
alerts on tunnels and exposed listeners (roles/egress_policy).

## Rebooting the cluster

`playbooks/utilities/reboot.yml` reboots the targeted hosts one at a time and waits for
each to come back. `-e maintenance_serial=N` reboots N at a time, and
`-e maintenance_reboot_timeout=N` sets how long a node has to return -- the default 1800s allows for
BIOS POST and memory training on a GPU server. A compute node Slurm still schedules on
is refused: drain it first, or use `playbooks/utilities/package-upgrade.yml`, which drains,
reboots, checks and resumes (`-e maintenance_reboot_undrained=true` overrides, losing
the node's jobs).

Roles never reboot a node themselves. A change that needs one (a new driver or kernel
module, kernel options, firmware) writes `/var/run/reboot-required`; the OS update
metrics report it and package-upgrade.yml performs it. On nodes nobody uses yet,
`-e maintenance_reboot_now=true` reboots at once instead.

Before rebooting, the play detaches every NFS mount. Without that, a node holding a
`hard` mount from a server rebooting alongside it blocks in uninterruptible sleep during
its own shutdown and never reaches the reboot; see
[Slurm and NFS](./slurm-nfs.md). Nodes carrying the `nfs_detach_on_shutdown` unit are
already protected on every reboot path, including `scontrol reboot`.

A node that comes back before its NFS server boots without that share, and nothing
retries it. `playbooks/utilities/nfs-mount.yml` mounts it once the server is up.

## When a node will not finish booting

Two failure modes have taken every node of a cluster off the network at once, and neither
announces itself as what it is. [Boot failures](../deepops/boot-failures.md) records what
each looks like on the console, why it happens, and how to tell them apart.

## Out-of-band management

A node whose OS has stopped -- hung in a shutdown, halted at a boot prompt -- answers
nothing on the cluster network, and Ansible cannot reach it. Its BMC can, so configuring
one before it is needed is what keeps a bad reboot from becoming a trip to the rack.

`playbooks/utilities/bmc.yml` configures each node's BMC from the node itself, and
`playbooks/utilities/power.yml` drives chassis power from the control node afterwards.
See [out-of-band management](../deepops/bmc.md).

## Utility playbooks

[Utility playbooks](../deepops/utilities.md) lists every playbook for running the cluster
after it is deployed: power, reboots, NFS, GPU caps and the rest.

## Uninstalling Slurm

DeepOps has no automated Slurm uninstall playbook (the Kubernetes side has the Kubespray reset playbook, see [Reset the Cluster](../k8s-cluster/README.md#reset-the-cluster)). For the list of services, files, and system changes the Slurm playbook makes, and a manual procedure to undo them, see the [Slurm uninstall guide](./slurm-uninstall.md).
