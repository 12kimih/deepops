# Validating a DeepOps deployment

DeepOps ships small validation tools that answer one question with a stable,
machine-readable contract: **did the deployment work?** They are safe to run
repeatedly, designed for both humans and automation (including AI agents),
and complement the heavier workload tests under `workloads/`.

All of these tools:

- print one human-readable line per check by default, or a single flat JSON
  object with `--json`
- exit `0` when every check passes, `1` when any check fails, and `2` on
  usage or environment errors
- fail loudly with a `failures` list explaining exactly what is wrong

## Preflight: `scripts/validation/deepops_doctor.py`

Run from the DeepOps repository root on the provisioning machine before
running cluster playbooks:

```bash
uv run python scripts/validation/deepops_doctor.py            # uv run: Ansible is in .venv
uv run python scripts/validation/deepops_doctor.py --remote   # adds SSH checks
uv run python scripts/validation/deepops_doctor.py --json
```

Local checks: Ansible present, Galaxy dependencies installed at their pinned versions,
the Kubespray submodule checked out at the commit this checkout records, the
configuration directory present, the vault password file present (Ansible starts nothing
without it), and the inventory parseable with at least one host. With `--remote` it also verifies host
reachability (`ansible -m ping`), reports which hosts have NVIDIA PCI
devices, and reports sshd systemd overrides (see the GPU visibility note
below).

## Slurm: `scripts/validation/validate_slurm.py`

Run on any Slurm cluster node after `playbooks/slurm-cluster.yml`:

```bash
python3 scripts/validation/validate_slurm.py
python3 scripts/validation/validate_slurm.py --json
python3 scripts/validation/validate_slurm.py --skip-gpu-job   # read-only
python3 scripts/validation/validate_slurm.py --json --reservation <name>  # in a maintenance window
```

Checks controller reachability, node availability, configured `gres/gpu`
resources, and (by default) submits a GPU batch job (`sbatch --wait`: a site may
refuse interactive jobs) running `nvidia-smi` on one node. Nodes are read from `scontrol --json` through the cluster tools'
Slurm module, so a node counts as available exactly when `sq` and the metrics
count it schedulable (not down, not responding, drained, draining or in
maintenance; a powered-down node is available, Slurm powers it up).
`node_states` counts each full state (`idle`, `mixed+drain`). With `--reservation`
(or `SLURM_RESERVATION`, as sbatch reads it) the job runs in that reservation, and the
reservation's nodes count as available though a maintenance reservation marks them
MAINTENANCE. The job is named `deepops-validate-<pid>` and asks for GPUs of the type with
the most configured GPUs (`--gpu-type` picks another), on the QoS `--qos` names, as many
on one node as the site's submit policy takes first: Slurm is asked with `--test-only`
for 1, 2, ... GPUs (no job starts) and the smallest count it takes is the job's
(`gpus_in_job`), which must be the GPUs the job sees (`gpus_visible_in_job`). Its output
goes to a temporary file under `~/.cache/deepops-validate`, which the nodes share with
the home directory, removed at the end;
when it does not start within `--gpu-job-timeout` seconds it is cancelled, so
it does not wait in the queue to take a GPU later. Where it only waited its turn (Slurm's
reason `Resources` or `Priority`, in `gpu_job_waiting`), every GPU is in use: a job
without a GPU then shows that jobs start and end (`cpu_job_ok`), and the verdict fails
because no GPU was seen, unless `--allow-busy-gpus` is given. No GPU configured on any node
(`no_gpus`) is a failure, unless `--allow-no-gpus` says the cluster is to have none: the job
without a GPU then runs alone, and `gpu_job_ok` stays false. The GPU job also reports
whether its `/tmp` was its own (`private_tmp_in_job`): with a `NamespaceType`
set (`slurm_job_private_dirs`, docs/slurm-cluster/epilog-job-scoped-cleanup.md)
one that was not is a failure. It also reports whether it sees NVIDIA's Vulkan driver
and EGL vendor (`graphics_in_job`): without them a job renders on the CPU without an
error, so their absence is a failure unless `--headless` says the site installs the
compute-only driver (`nvidia_driver_headless`, docs/slurm-cluster/gpu-graphics.md).
Example JSON:

```json
{
  "ok": true,
  "slurm_version": "26.05.1",
  "controller_reachable": true,
  "nodes_total": 1,
  "nodes_available": 1,
  "nodes_unavailable": 0,
  "node_states": {"idle": 1},
  "gpus_configured": 1,
  "no_gpus": false,
  "gpu_job_ran": true,
  "gpu_job_ok": true,
  "gpus_in_job": 1,
  "gpus_visible_in_job": 1,
  "reservation": "",
  "private_tmp_expected": true,
  "private_tmp_in_job": true,
  "graphics_expected": true,
  "graphics_in_job": true,
  "failures": []
}
```

### GPU visibility note

On DeepOps Slurm clusters, GPUs are hidden from ordinary SSH sessions on
cluster nodes; `nvidia-smi` outside a Slurm job may report
`No devices were found` even when the GPUs and driver are healthy. This is
expected behavior, not a failure. The authoritative check is the GPU job
this script runs.

## Users' paths: `scripts/validation/validate_user_paths.py`

A deploy runs as root, so it proves nothing about what an ordinary user can do (enroot's
helpers, for one, need capabilities root always has). This suite runs what the user
documentation tells people to run, **as an ordinary user** (it refuses root), and reports
each step as `pass`, `fail` or `skip` with why, the command and the tail of its output. A
tier asked for whose every step was skipped (no idle node for its job) proved nothing: it
is named in `unproven`, and the run is not `ok`:

```bash
python3 scripts/validation/validate_user_paths.py                 # local tier
python3 scripts/validation/validate_user_paths.py --tiers local,policy --json
python3 scripts/validation/validate_user_paths.py --list          # every step
```

Run it on a login node after every deploy that changed a component users use. The
`local` tier submits no job and puts no load on the shared disks: the cluster tools,
Slurm's read commands, every module (load, show, unload) and a compile with each CUDA
module, the default CUDA module against the nodes' driver (from Prometheus), uv's
packed-environment recipe (offline), enroot import, create, start and remove of a small
pinned image, the registry credentials file (`--credentials FILE` checks an example
instead of `~/.config/enroot/.credentials`), the environment of login and non-login
`bash`/`zsh` (what `ssh host cmd` gets, with nothing printed besides the command's own
output) and of a real `ssh <this host> cmd` (skipped for an operator), the shared model cache (`--expect-model` names
models it must hold), the dashboard's address and the links of the login message.

The `policy` tier starts no job either: it reads the rules in force (`--expect-limit
/home=8T` for documented limits, the notice services, this login's caps) and asks Slurm
with `--test-only` about each submit rule the site's submit policy turns on (an
unknown or missing GPU type, a GPU count or memory option it refuses, two GPU types, an
interactive GPU job on the default QoS): the refusal, or not, is the answer. The policy is
read from `cluster.json` (`submit_policy`, published by the cluster tools from
`slurm_job_submit_policy`), so a configless login without `job_submit.lua` asks too,
when `scontrol show config` says slurmctld runs it (`JobSubmitPlugins` lua). A GPU job
asks for the fewest GPUs a node takes for its type (`gpus_per_node_by_qos` of `--qos`,
else its partitions' `gpus_per_node_by_partition`, else `gpus_per_node`).

The job tiers run only when named, on the QoS `--qos` names (a smoke job must not take a
team's quota), in the reservation `--reservation` (or `SLURM_RESERVATION`) names, whose
nodes they may then take though in maintenance. Every job is a batch job that waits for itself (`sbatch --wait`; a site
may refuse interactive GPU jobs on the default QoS). Before each job the suite reads the
nodes and jobs once and pins the job (`--nodelist`) to a node whose free cores of the kind
the job may use (a CPU job never gets the cores `RestrictedCoresPerGPU` keeps for GPU
jobs, nor specialized ones), memory and GPUs cover it, or, with `--may-preempt QOS`, a
node where every running job is of that QoS (Slurm orders preemption candidates by QoS priority, partition and size, and may
preempt "not strictly in preemption priority order", so any job on the node could be
chosen); with no such node the step is skipped, never queued. `--node NAME[,NAME]`
limits every job to the named nodes (a canary node a fix reached first): a named node
that does not fit is a skip, never a reason to take another. Slurm is then asked the
same request with `--test-only`: unless it starts now and preempts no job of another QoS
(sbatch's `Preempts:` line), the job is not submitted; a job not started within
`--start-within` seconds (default 15; one read of its state) is cancelled with Slurm's
pending reason. `job-cpu` runs small CPU
jobs one after another (one batch job with its probes, one on the same node after it,
once the first one's epilog is done, which must end COMPLETED and leave the node in
service (`job_next_on_node`), a two-task array capped at one, a held job it cancels; its SSH steps are skipped for an
operator, whom the nodes let in without a job before pam_slurm_adopt: `--operator`,
on by default for members of sudo, wheel or admin, `--no-operator` to force them;
its core dump step for an account that reads everybody's journal: a member of wheel, adm or
systemd-journal); `job-gpu` builds a CUDA program
with the default module here, then runs one job with the fewest GPUs the policy takes on a
node, whose steps must each see the GPUs the job holds (`SLURM_GPUS_ON_NODE`) and whose
CPUs and memory must be the partition's defaults for them (`DefCpuPerGPU` each, in whole
cores where `CR_ONE_TASK_PER_CORE` gives each task whole cores). A job is cancelled on a
timeout or an interrupt; its work directory is a `mktemp` directory under the user's
scratch directory, removed at the end.

Each job tier ends by waiting until its jobs' epilogs are done (`sbatch --wait` returns
when a job ends, before slurmd's epilog has; one `squeue` every 10 seconds, at most 300)
and fails when a node its jobs ran on no longer takes jobs, naming the node's state and
reason (`job_nodes_in_service`, `gpu_node_in_service`): an epilog that fails drains the
node, and the job itself still reads COMPLETED.

The jobs are submitted without the caller's values of the names the cluster sets inside
a job (the entries with a job value of `user_environment_defaults`, every
`user_environment_cpu_knobs` name, `CLUSTER_CPUS` and `CLUSTER_BUILD_JOBS`): a value the
user set wins in a job, so with the caller's own `UV_CACHE_DIR` the steps would judge
the caller, not the cluster. Podman in the jobs reads its registry logins only from an
empty file the suite gives it (`REGISTRY_AUTH_FILE`; an explicit file is the only one
read, `containers-auth.json(5)`), never the caller's stored ones; enroot and Pyxis use
stored credentials only for an image named with a user (`docker://USER@registry#image`),
which no step does.

### After each change, by itself

`roles/user_path_check` (`playbooks/generic/user-path-check.yml`, on the login nodes and the
standalone servers; `slurm_enable_user_path_check`, `server_enable_user_path_check`) runs
the local tier as the service account `user-path-check`, which has no rights of its own.
Every hour `cluster_tools.user_path_check` compares the host with the one of the last run:
its boot, its installed packages and deepops' record. It runs the suite once a change has
settled, again an hour after a run that failed, and after `user_path_check_period_days`
(7) without a change. `UserPathFailed` speaks when a step fails twice in a row, and says what
people cannot use for it, in the few words the suite has for each step (`what`);
`journalctl -u user-path-check` says why each failed. It stays silent about what another
alert explains: Slurm's controller or accounting down, or the dashboards' host, web server or
certificate. The steps that judge a login are skipped there (`--service-account`): run the
suite as a person for those.

### Proving what changed, and the coverage gate

`--record FILE` writes the run's result with the components it proved (every step of
theirs that ran passed; the steps are `user:` in `roles/deploy_defaults/vars/main.yml`)
and the source digests their hosts were deployed from at that time
(`os_updates_component_source_info`); `--textfile FILE` writes the same as
`deepops_user_paths_proven_source_info{component, source}`,
`deepops_user_paths_run_timestamp_seconds{tier}` and
`deepops_user_paths_failed_steps{tier}` for node_exporter.

`scripts/validation/user_paths_coverage.py check` (in `scripts/check.sh`) fails when a
component or managed role does not say whether users use it, names a step the suite
lacks, a step proves nothing, or a command in this repository's user pages
(`scripts/validation/user_paths_docs.yml`) has neither a step nor a reason it cannot be
tested. A site's own user documentation runs the same gate from its repository:

```bash
python3 <deepops>/scripts/validation/user_paths_coverage.py docs docs/ --allow user-paths-allow.yml
```

where `user-paths-allow.yml` lists `not_testable: [{command: <regex>, why: <text>}]`.

## Kubernetes: `scripts/validation/validate_k8s.py`

Run anywhere `kubectl` reaches the cluster after `playbooks/k8s-cluster.yml`:

```bash
python3 scripts/validation/validate_k8s.py
python3 scripts/validation/validate_k8s.py --cuda-smoke
python3 scripts/validation/validate_k8s.py --json --cuda-smoke
```

Checks API reachability, node readiness, allocatable `nvidia.com/gpu`
resources, and GPU Operator pod health. With `--cuda-smoke` it creates a
temporary `deepops-validate` namespace, runs a CUDA pod that requests one GPU
and lists it with `nvidia-smi -L`, and deletes the namespace on success (the
namespace is kept on failure for debugging).

For an exhaustive every-GPU job test, see `scripts/k8s/verify_gpu.sh`.

## KAI Scheduler / Run:ai: `scripts/validation/validate_runai.py`

Run anywhere `kubectl` reaches the cluster after `playbooks/k8s-cluster/runai.yml`
(only if you enabled `runai_mode`; see [the guide](../k8s-cluster/runai.md)):

```bash
python3 scripts/validation/validate_runai.py --json
python3 scripts/validation/validate_runai.py --json --memory-enforcement
python3 scripts/validation/validate_runai.py --json --mode platform --platform-domain <fqdn>
python3 scripts/validation/validate_runai.py --json --verify-uninstalled
```

It proves that a pod scheduled by KAI ran `nvidia-smi` and completed, that two
half-GPU pods shared one GPU, optionally that a pod past its GPU-memory share is
refused, and (platform) that the control plane answers and the cluster is
Connected. `--verify-uninstalled` is read-only and passes only when no
`kai-scheduler`/`runai*` namespace or release is left. The JSON carries
`schema_version`, `ok`, one `*_ran`/`*_ok` pair per check, and `failures`.

## Testing the tools

```bash
python3 -m unittest discover -s scripts/validation/tests
```
