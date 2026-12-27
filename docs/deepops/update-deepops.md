# Update DeepOps

Updating a cluster deployed with DeepOps

- [Update DeepOps](#update-deepops)
  - [Updating the DeepOps repository](#updating-the-deepops-repository)
    - [A note on DeepOps updates](#a-note-on-deepops-updates)
    - [Updating the repository](#updating-the-repository)
    - [Porting your configuration](#porting-your-configuration)
  - [Updating Kubernetes clusters](#updating-kubernetes-clusters)
    - [Overview](#overview)
    - [Re-deploying the full cluster](#re-deploying-the-full-cluster)
    - [Component-based upgrades](#component-based-upgrades)
      - [Updating Kubernetes](#updating-kubernetes)
        - [Troubleshooting: failure to drain node when Kubeflow is installed](#troubleshooting-failure-to-drain-node-when-kubeflow-is-installed)
      - [Update verification](#update-verification)
      - [Updating the NVIDIA GPU Operator](#updating-the-nvidia-gpu-operator)
      - [Updating NVIDIA Kubernetes components (no GPU Operator)](#updating-nvidia-kubernetes-components-no-gpu-operator)
        - [Overview](#overview-1)
        - [Updating the NVIDIA driver](#updating-the-nvidia-driver)
        - [Updating the NVIDIA Container Toolkit](#updating-the-nvidia-container-toolkit)
        - [Updating NVIDIA GPU Feature Discovery](#updating-nvidia-gpu-feature-discovery)
        - [Updating the NVIDIA GPU Device Plugin](#updating-the-nvidia-gpu-device-plugin)
    - [Updating the monitoring stack](#updating-the-monitoring-stack)
      - [Minor version upgrades](#minor-version-upgrades)
      - [Major version upgrades](#major-version-upgrades)
    - [Updating OS packages](#updating-os-packages)
      - [On Ubuntu](#on-ubuntu)
      - [On RHEL](#on-rhel)
  - [Updating Slurm clusters](#updating-slurm-clusters)
    - [Overview](#overview-2)
    - [Component-based upgrades](#component-based-upgrades-1)
      - [Updating Slurm](#updating-slurm)
      - [Updating the NVIDIA driver](#updating-the-nvidia-driver-1)
      - [Updating the CUDA toolkit](#updating-the-cuda-toolkit)
      - [Updating the monitoring stack](#updating-the-monitoring-stack-1)
      - [Updating Enroot and Pyxis](#updating-enroot-and-pyxis)
    - [Installing a new HPC SDK](#installing-a-new-hpc-sdk)
    - [Updating OS packages](#updating-os-packages-1)

## Updating the DeepOps repository

### A note on DeepOps updates

DeepOps should be considered a deployment toolkit, rather than an integrated bundle of released software. A newer version brings new software that can be deployed and new settings.

The versions of the components are pinned in it ([Versions](versions.md)), so updating DeepOps brings the component versions it was tested with. A site that needs another one sets it in its configuration.

When updating a cluster deployed with DeepOps, we generally recommend updating individual components based on the particular features or bugfixes you want to track, rather than performing blanket updates. For example, you may want to upgrade the NVIDIA driver on a different schedule than Kubernetes.

### Updating the repository

DeepOps has no release tags: `main` is the version to run, and every commit on it has passed the checks of [Testing](testing.md). Move the clone your deploys run from, and its configuration, with

```bash
uv run scripts/deepops/sync.py
```

It fast-forwards both, with the submodules a clone has checked out, and refuses while a deploy runs (`--wait` moves them between two of its playbooks, and the deploy goes on with what that brought). It then says what the move changed: each host's components that are behind now, the playbooks that deploy them, and any Ansible collection to install anew (`uv run scripts/deepops/galaxy.py`). Nothing on a host has changed yet: see what a deploy would do, then run it, a first host before the rest:

```bash
uv run scripts/deepops/deploy.py --list        # what is behind, and where
uv run scripts/deepops/deploy.py --check       # what deploying it would change
uv run scripts/deepops/deploy.py -l <host>     # a first host
uv run scripts/deepops/deploy.py               # every host
uv run scripts/deepops/deploy.py --stop        # end the running one after the playbook it is in
```

It asks the cluster's Prometheus what is behind ([component state](component-state.md#the-component-record)), so it serves Slurm clusters and standalone servers; a Kubernetes cluster is updated as below.

### Porting your configuration

Settings change between versions. Two commands show what that means for your cluster:

```bash
uv run scripts/deepops/config_lint.py       # settings that were renamed or removed, with their new name
uv run scripts/deepops/settings.py diff     # what changes on each host since its last deploy
```

## Updating Kubernetes clusters

### Overview

This section assumes you are performing a disruptive upgrade to the cluster. This means that we expect you are not running any production workloads on the cluster, and should expect pods or even nodes to be restarted at will.

If you plan to perform a more graceful upgrade, we recommend that you upgrade each node individually, [safely draining it before the upgrade](https://kubernetes.io/docs/tasks/administer-cluster/safely-drain-node/) and then uncordoning it after.

### Re-deploying the full cluster

**Warning:** re-deploying the cluster will remove any persistent volumes stored on the cluster.
By default, persistent volumes are stored on the first Kubernetes management node under `/export/deepops_nfs` as defined by the Ansible variables `k8s_nfs_server` and `k8s_nfs_export_path`, and exported using the NFS client provisioner. As a result of running the below `reset.yml`, all PVs stored in this directory will be moved to `/export_deepops_nfs/archived_<pv_uuid>`; however it is advised that you manually ensure your critical data is backed up on external storage before trying this procedure.

In some instances, you may want to start fresh with a newly-deployed Kubernetes cluster, rather than upgrading existing components.

Before resetting the cluster, check out the DeepOps commit it was last deployed from, with its submodules (`git submodule update`): the reset undoes what that Kubespray installed. Each host names the commit in `/etc/ansible/facts.d/deepops_deploy.fact`.

First, reset the cluster using the Kubespray reset playbook:

```bash
ansible-playbook submodules/kubespray/reset.yml
```

Ensure this playbook has completed cleanly before continuing.

Once the cluster has been reset, edit your DeepOps configuration to specify your desired software versions, or remove any pinned versions that you want to allow to be upgraded. If you want to move the DeepOps repository, do that as well.

Then re-run the DeepOps k8s-cluster playbook:

```bash
ansible-playbook playbooks/k8s-cluster.yml
```

And re-deploy any desired workloads.

### Component-based upgrades

#### Updating Kubernetes

For updating Kubernetes itself to a new revision, we recommend following the upgrade instructions provided by Kubespray for the particular version of DeepOps in use.
Find the Kubespray release the submodule pins with `git -C submodules/kubespray describe --tags`, and follow that release's upgrade documentation.

When performing an update, it's important to make sure that your configured versions align with the supported versions in the version of Kubespray you are using.
In particular,

- If your `config/group_vars/k8s_cluster.yml` pins `helm_version`, make sure that version is listed in `helm_archive_checksums` in `submodules/kubespray/roles/kubespray_defaults/vars/main/checksums.yml`, or remove the pin.
  Kubespray's default is the first version listed there:

  ```bash
  grep -A3 "^helm_archive_checksums:" submodules/kubespray/roles/kubespray_defaults/vars/main/checksums.yml
  ```

- Make sure the `kube_version` you are using appears in the list of supported versions in `kubectl_checksums`, in the same `checksums.yml` file.

- Read the "Urgent Upgrade Notes" of every Kubespray release you move across and remove or rename the settings they list in your `config/`.

- Rerun `./scripts/setup.sh` after the submodule moves: it rebuilds `.venv-kubespray` from the new release's `requirements.txt`, and `playbooks/k8s-cluster.yml` stops early on an Ansible version Kubespray does not support.

Additionally, please note that Kubespray can only upgrade between one minor version of Kubernetes at a time.
This means that you may need to upgrade multiple times between your current version and your desired version of Kubernetes.
Other cluster components managed by Kubespray may have similar staged-upgrade requirements.
For example, the network plugin version installed by an older DeepOps release may need to be upgraded through an intermediate DeepOps/Kubespray release before a newer Kubespray release will accept it.

For example, to upgrade from Kubernetes version 1.19.9 and 1.21.1, you might use a workflow like this:

```bash
# Starting at version v1.19.9
ansible-playbook -e kube_version=v1.20.7 submodules/kubespray/upgrade-cluster.yml
ansible-playbook -e kube_version=v1.21.1 submodules/kubespray/upgrade-cluster.yml
```

Where each version of Kubernetes in the chain should be supported by the Kubespray release in use.

##### Troubleshooting: failure to drain node when Kubeflow is installed

If Kubeflow has been installed on your Kubernetes cluster, you may find that the upgrade process fails due to an inability to drain nodes where Istio pods are running.
The default configuration for Istio sets a [pod disruption budget](https://kubernetes.io/docs/tasks/run-application/configure-pdb/) which may prevent these pods from being migrated.

In this case, you can work around the issue by disabling the Istio pod disruption budgets and restoring them following the upgrade.

1. Show the pod disruption budget configuration for the Istio namespace
   ```bash
   kubectl -n istio-system get pdb
   NAME                     MIN AVAILABLE   MAX UNAVAILABLE   ALLOWED DISRUPTIONS   AGE
   cluster-local-gateway    1               N/A               1                     3m40s
   istio-galley             1               N/A               0                     3m40s
   istio-ingressgateway     1               N/A               0                     3m40s
   istio-pilot              1               N/A               0                     3m40s
   istio-policy             1               N/A               1                     3m40s
   istio-sidecar-injector   1               N/A               1                     3m40s
   istio-telemetry          1               N/A               0                     3m40s
   ```
1. Save the pod disruption configuration to a file
   ```bash
   kubectl -n istio-system get pdb -o yaml > config/istio-pdb.yaml
   ```
1. Remove the pod disruption budget objects from the active cluster
   ```bash
   $ for x in $(kubectl -n istio-system get pdb  | grep -v NAME | awk '{print $1}'); do echo ${x}; kubectl -n istio-system delete pdb ${x}; done
   cluster-local-gateway
   poddisruptionbudget.policy "cluster-local-gateway" deleted
   istio-galley
   poddisruptionbudget.policy "istio-galley" deleted
   istio-ingressgateway
   poddisruptionbudget.policy "istio-ingressgateway" deleted
   istio-pilot
   poddisruptionbudget.policy "istio-pilot" deleted
   istio-policy
   poddisruptionbudget.policy "istio-policy" deleted
   istio-sidecar-injector
   poddisruptionbudget.policy "istio-sidecar-injector" deleted
   istio-telemetry
   poddisruptionbudget.policy "istio-telemetry" deleted
   ```
1. Proceed with your Kubernetes upgrade
1. Once the upgrade is complete, restore the pod disruption budget configuration
   ```bash
   kubectl apply -f config/istio-pdb.yaml
   poddisruptionbudget.policy/cluster-local-gateway created
   poddisruptionbudget.policy/istio-galley created
   poddisruptionbudget.policy/istio-ingressgateway created
   poddisruptionbudget.policy/istio-pilot created
   poddisruptionbudget.policy/istio-policy created
   poddisruptionbudget.policy/istio-sidecar-injector created
   poddisruptionbudget.policy/istio-telemetry created
   ```

#### Update verification

All of the NVIDIA-specific K8s components and most of the DeepOps included services rely on Helm for installation and upgrade. These installation packages include built-in validation steps as part of the install. To verify that a component has been installed and upgraded correctly there are two commands you can run. Note that any NVIDIA-provided pods or Helm applications will have a name such as `nvidia-<service>-<uuid>`.

Verify the Helm install is in a Ready or Completed state by running:

```bash
helm list -aA
```

Verify the Pods are all in a Ready or Completed state by running:

```bash
kubectl get pods -A
```

#### Updating the NVIDIA GPU Operator

The [NVIDIA GPU Operator](https://github.com/NVIDIA/gpu-operator) automates the process of setting up all necessary components for a Kubernetes cluster to make use of NVIDIA GPUs. The GPU Operator is used in a DeepOps cluster when `deepops_gpu_operator_enabled` is set to true. In general, the below steps can be applied to upgrade the GPU Operator helm charts, but for certain major releases their may be additional upgrade steps, please refer to the GPU Operator release notes before performing this upgrade.

To update to a new version of the GPU operator, set the following parameter in your DeepOps configuration:

```yaml
gpu_operator_chart_version: "<version>"
```

Substituting in your desired version. The current default is in `roles/nvidia-gpu-operator/defaults/main.yml`.

Then re-run the GPU operator playbook:

```bash
ansible-playbook playbooks/k8s-cluster/nvidia-gpu-operator.yml
```

#### Updating NVIDIA Kubernetes components (no GPU Operator)

##### Overview

DeepOps offers the option to configure each of the necessary NVIDIA components individually on the cluster, rather than using the GPU Operator. This option is used when `deepops_gpu_operator_enabled` is set to false. This is likely the configuration you used if setting up a cluster with NVIDIA DGX systems.

##### Updating the NVIDIA driver

As [for Slurm clusters](#updating-the-nvidia-driver-1), with the node cordoned and drained in Kubernetes (`kubectl drain <node> --ignore-daemonsets`) before the driver changes and uncordoned after its reboot. If you are using MIG-enabled GPUs, keep the MIG configuration persistent with the [nvidia-mig-manager systemd](https://github.com/NVIDIA/mig-parted/tree/master/deployments/systemd) service or the [GPU Operator's MIG manager](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/gpu-operator-mig.html).

##### Updating the NVIDIA Container Toolkit

The NVIDIA Container Toolkit is pinned by `nvidia_container_toolkit_version` (empty installs the latest). Set the version in your DeepOps configuration and re-run:

```bash
ansible-playbook playbooks/container/nvidia-container-toolkit.yml [-l <list-of-nodes>]
```

##### Updating NVIDIA GPU Feature Discovery

Updating GFD should typically be non-disruptive, and does not need to be run on a per-node basis.

To update to a new version of GFD, set the following variable in your DeepOps configuration:

```yaml
k8s_gpu_feature_discovery_chart_version: "<version>"
```

substituting your desired version of the feature discovery chart. The current default is in `roles/nvidia-k8s-gpu-feature-discovery/defaults/main.yml`.

Then run:

```bash
ansible-playbook playbooks/k8s-cluster/nvidia-k8s-gpu-feature-discovery.yml
```

##### Updating the NVIDIA GPU Device Plugin

Updating the GPU Device Plugin should typically be non-disruptive, and does not need to be run on a per-node basis.

To update to a new version, set the following variable in your DeepOps configuration:

```yaml
k8s_gpu_plugin_chart_version: "<version>"
```

substituting your desired version of the device plugin chart. The current default is in `roles/nvidia-k8s-gpu-device-plugin/defaults/main.yml`.

Then run:

```bash
ansible-playbook playbooks/k8s-cluster/nvidia-k8s-gpu-device-plugin.yml
```

### Updating the monitoring stack

We deploy our monitoring stack using the [kube-prometheus-stack project](https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack).

Metrics data is stored using a Kubernetes persistent volume with PVC named `monitoring/prometheus-kube-prometheus-stack-prometheus-db-prometheus-kube-prometheus-stack-prometheus-0`.
By default, this data is stored on the first Kubernetes management node and exported using NFS from `/export/deepops_nfs`. Before upgrading the monitoring stack, we recommend backing this data up.

To check which version of this stack was deployed by default using your deployment script, run:

```bash
helm list -n monitoring
NAME                    NAMESPACE       REVISION        UPDATED                                 STATUS          CHART                           APP VERSION
kube-prometheus-stack   monitoring      1               2021-10-14 15:27:58.663573206 +0000 UTC deployed        kube-prometheus-stack-10.0.2    0.42.1
```

Here, the deployed version of kube-prometheus-stack is 10.0.2.

The procedure for updating the stack will be different depending on whether it is a minor version update of the kube-prometheus-stack (e.g., 10.0.2 to 10.3.4) or a major update (e.g., 10.x to 11.x).

#### Minor version upgrades

To perform a minor version upgrade, run:

```bash
helm upgrade -n monitoring kube-prometheus-stack prometheus-community/kube-prometheus-stack --version 10.3.4
```

Substituting your desired version number.

#### Major version upgrades

For DeepOps 26.12 upgrades from 88.6.5 to 92.14.0, follow the
[pinned monitoring upgrade procedure](../k8s-cluster/monitoring-upgrade-92.md),
including CRD updates and rotating control-plane scrape credentials.

For other major version upgrades, see the instructions documented in the [README for the kube-prometheus-stack project](https://github.com/prometheus-community/helm-charts/blob/main/charts/kube-prometheus-stack/README.md).

### Updating OS packages

#### On Ubuntu

To update the underlying OS packages, run the maintenance upgrade: one node at a time it drains the node, upgrades every package, reboots it when the upgrade needs it, checks it and returns it to Slurm (a failed node stops the run, still drained):

```bash
ansible-playbook playbooks/utilities/apt-upgrade.yml -e hostlist=<list-of-nodes>
```

#### On Rocky Linux: holding a minor release

Rocky Linux's repositories follow its newest minor release, and only that one gets fixes;
the previous one moves to the vault (`dl.rockylinux.org/vault/rocky/<minor>`), which never
changes again. Software tested against one minor (a parallel file system's kernel module, a
driver) may need to stay on it: `os_updates_rocky_minor: "9.7"` (per group or host, off by
default) points the host's Rocky repositories at that minor's vault tree
(`roles/os_updates`), so every install and update takes exactly that minor's packages, the
kernel included. The price is that minor's end: no more fixes, security ones included. To
move a host, raise the setting, run `playbooks/generic/os-updates.yml` on it and
`dnf distro-sync`, in a window. A Slurm build host held so builds in that minor's image
([Slurm packages](../slurm-cluster/slurm-upgrade.md#how-slurm-is-installed)).

#### Every month, on its own (Slurm clusters)

Unattended upgrades take security fixes daily but never the held-back stacks
(`os_updates_held_back`, each glob with its reason: the kernel, libc, systemd, the GPU
driver and CUDA, Slurm, the container runtime, and the stateful databases, MariaDB and
slapd, whose own scripts stop them and may migrate their data): those change only in a
window, on a node without jobs. A stateless daemon (ssh, chrony, unbound, sssd, apache2)
takes its own security update and restarts, as the distribution does. A deploy's install
that would upgrade or remove a held package is refused unless its role owns that stack
(`plugins/action/repo_package.py`). With
`slurm_enable_rolling_updates` (`playbooks/slurm-cluster/rolling-updates.yml`,
`roles/rolling_updates`) the controller takes the compute nodes through that each month,
one at a time, through Slurm itself:

- On the first Monday (`rolling_updates_start_on_calendar`) a round begins; every hour
  (`rolling_updates_step_on_calendar`) it moves on.
- It asks Slurm to reboot one node once its jobs end
  (`scontrol reboot ASAP nextstate=RESUME`, with the reason `os_updates_rolling_reason`).
  Slurm drains the node and waits for its jobs (their own time limits bound the wait).
- Which node: of those still pending, the one whose jobs end soonest (an idle node
  first), so the round waits least. A node with nothing to do is not drained: no package
  a full upgrade would install and no reboot asked for, by `os_updates`' metrics
  (`os_updates_pending_packages{kind="all"}`, `os_updates_reboot_required`) read from
  Prometheus (`rolling_updates_prometheus_url`). What cannot be read is never "nothing
  to do": without Prometheus, without a sample, with a measurement over two days old or
  one apt could not make, or with package lists not refreshed within the node's declared
  age (`os_updates_lists_max_age_days`), the node is taken as having updates, and the
  journal says so.
- Slurm then runs the node's RebootProgram, `/usr/local/libexec/deepops-reboot`
  (`os_updates_reboot_program`, installed by `roles/os_updates`). With the round's
  reason it first upgrades every package, held-back stacks included, with the same
  command the maintenance playbook runs (`deepops-upgrade`); any other reboot, an
  admin's `scontrol reboot`, only reboots. With `slurm_enable_rolling_updates`,
  `roles/slurm` renders that RebootProgram and a ResumeTimeout of
  `os_updates_reboot_seconds`, the upgrade's and the reboot's budgets together
  (`os_updates_reboot_upgrade_seconds`, 2700, and `os_updates_reboot_boot_seconds`,
  1800): Slurm runs RebootProgram with no time limit and marks a node DOWN ("reboot
  timed out") when it has not registered within ResumeTimeout. The round is armed only
  on that: the role (`rolling-updates ... check`), each start and each pick read
  `scontrol show config` and ask for no reboot while RebootProgram is another program
  (each node would reboot without its upgrade) or ResumeTimeout is shorter; a site's
  own slurm.conf template must say both, and slurm.yml refuses it otherwise.
- A reboot that takes longer than ResumeTimeout stops the round on that node: slurmctld
  marks it DOWN, and with ReturnToService=2 the next registration of a slurmd still
  upgrading returns it to service unrebooted. `deepops-reboot` therefore reboots after
  the upgrade only while Slurm still holds the node for it (REBOOT_ISSUED, or DOWN,
  and no job): a job Slurm placed there meanwhile is never killed by the reboot. It
  logs how long the upgrade took (`journalctl -t deepops-reboot`): read it on the first
  rounds and set the budgets from it.
- Slurm puts the node back when slurmd registers and its health check (NHC: the GPUs,
  slurmd, the node's services) passes; the round takes the next node.
- What the node kept up before the upgrade must run after it. A full upgrade may remove
  packages and runs their scripts, so `deepops-reboot` first writes down the units that
  run (`units-kept snapshot`, `cluster_tools.units_kept`, the guard's own snapshot; a
  node that cannot take the snapshot is not upgraded), and NHC's `check_units_kept`
  compares those the boot target pulls in on the new boot: a unit still on the node that neither runs nor has a
  start job queued fails the check, Slurm drains the node with the units as the reason
  and the round stops there. A unit the boot has not reached when the check first runs
  (as slurmd starts) is judged at the next run. The maintenance playbook holds its own
  upgrade and reboot to the same units (`roles/host_baseline` `units_before.yml` and
  `units_after.yml`, as around every package removal), failing the play before it
  returns the node. Without a reboot in between that guard watches every service,
  socket, timer, path and mount that ran (one a socket or D-Bus started included), says
  a unit restarted meanwhile, and fails on one left down or failed.
- A node already drained or down is passed over, like one with nothing to do, and
  looked at again each time a node is picked: a drain lifted or an update published
  while the round runs still reaches it. When no node is left to take, the round ends:
  those still out are skipped and named (`rolling_updates_node`), the others counted up
  to date (`rolling_updates_nodes{state="up_to_date"}`). A node that does not come back
  stops the round (`RollingUpdateStopped`) and stays as it is.
- `sudo /usr/local/libexec/rolling-updates /etc/cluster-tools/rolling-updates.json status`
  on the controller prints the round: the node in progress and why it was taken, each
  pending node and why it was last passed over, the nodes done, up to date and skipped.
  `systemctl start rolling-updates-start.service` begins a round before the first Monday.

The controller and the NFS server are never in the round: their held-back stacks wait for
a maintenance window, and `OsUpdatesOverdue` says when any update has waited over 40
days, `OsUpdatesPiledUp` when `prometheus_os_updates_piled_up` (100) are pending however
long they have waited. `OsUnattendedUpgradesBehind` says when the daily unattended run
left security fixes it installs itself (a failed or partial run);
`sudo unattended-upgrade --dry-run -d` says why each waits.

apt plans an upgrade from the package lists it last fetched, and plans with success from
lists of any age: a host that cannot refresh them reads nothing pending for ever. Each
host therefore exports when its lists were last refreshed with success
(`os_updates_lists_last_success_timestamp_seconds`: the stamp an apt hook of
`roles/os_updates` writes after every `apt-get update` that fetched something, or the
distribution's own `update-success-stamp`, whichever is newer) and the age it declares
for them (`os_updates_lists_max_age_days`, 3). Past it `OsPackageListsStale` says so, and
the rolling update no longer takes the host's "nothing pending" as known.

#### On RHEL

The same playbook runs dnf on Red Hat family nodes (`maintenance_dnf_nobest`); dnf writes no `/var/run/reboot-required`, so the maintenance role decides the reboot from what was upgraded:

```bash
ansible-playbook -K playbooks/utilities/apt-upgrade.yml -e hostlist=<list-of-nodes>
```

## Updating Slurm clusters

### Overview

This section assumes you are performing a disruptive upgrade to the cluster. This means that we expect you are not running any production workloads on the cluster, and should expect nodes to be restarted at will.

If you plan to perform a more graceful upgrade, we recommend that you upgrade each node individually, draining it and then resuming it in Slurm.

### Component-based upgrades

#### Updating Slurm

Slurm is built once into `slurm-smd` packages on the controller and installed from that repository; a version change goes through the upgrade playbook, which orders it as Slurm requires (slurmdbd, slurmctld, then the nodes, each drained), and a plain deploy refuses one. Set `slurm_version` and its `slurm_checksums` entry (the SHA256 of the release tarball), then follow [Upgrading Slurm](../slurm-cluster/slurm-upgrade.md#upgrading-slurm):

```bash
ansible-playbook -K playbooks/slurm-cluster/slurm-upgrade.yml
```

How many major releases one upgrade may cross is `slurm_upgrade_max_majors`; read the release notes of the target version first.

#### Updating the NVIDIA driver

Updates within the driver branch (`nvidia_driver_branch`) are ordinary package upgrades. They go out with the other packages, one node at a time, with the node drained, rebooted, checked and returned:

```bash
ansible-playbook -K playbooks/utilities/apt-upgrade.yml -e hostlist=<list-of-nodes>
```

To move to another branch, set it in your DeepOps configuration (the CUDA toolkits, DCGM and the toolkit modules follow its CUDA major, `roles/nvidia_versions`):

```yaml
nvidia_driver_branch: "<branch>"
```

and switch the nodes, one at a time: each is drained and its jobs waited for, its driver replaced, rebooted, checked (slurmd, every GPU, DCGM, NHC) and returned; a failed node stays drained and stops the run:

```bash
ansible-playbook -K playbooks/utilities/nvidia-driver-switch.yml -e hostlist=<one-node>   # first one, then the rest
```

Removing the running driver breaks every GPU job until the reboot, so `playbooks/nvidia-software/nvidia-driver.yml` (and the cluster deploy) refuses a branch switch on a node that still takes jobs and names this playbook. On Ubuntu the driver comes from the Ubuntu archive (`-server-open`); on RHEL and related distros from NVIDIA's CUDA repository module stream. Open kernel modules are the default (`nvidia_driver_kernel_modules: "open"`, Turing and newer), and from 615 the only ones NVIDIA ships. The default branch, R620, supports Turing and newer GPUs only: the role refuses it on a host with an older GPU (Maxwell, Pascal, Volta), which keeps R580, the last branch for them, with `nvidia_driver_branch: "580"` and `nvidia_driver_kernel_modules: "proprietary"` in its host or group variables.

Moving from R580 to R620 (the default since R620 became the newest long-term support branch) is such a switch: the deploy refuses it on nodes that take jobs until each has gone through the playbook above. Before it, check that Hopper GPUs carry a VBIOS of 96.00.68.00.xx or newer (`nvidia-smi --query-gpu=name,vbios_version --format=csv` in a job): NVIDIA's 620 release notes say the driver fails to initialize Hopper GPUs of subrevision 3 with an older one, and the role stops a switch that finds one. The default CUDA module (`module load cuda`) and the system-wide toolkit move to CUDA 13.5, the release R620 ships with. To stay on R580 for now, set `nvidia_driver_branch: "580"`.

To take the driver off hosts (the GPU Operator brings its own, or the hosts left GPU work), turn its switch off (`slurm_cluster_install_nvidia_driver: false`, or on Kubernetes `gpu_operator_preinstalled_nvidia_software: false`) and name it in `deepops_component_removals: [nvidia_driver]`; a switch alone leaves it installed. The deploy refuses a Slurm node that still takes or runs jobs, purges the driver's packages with what only they pulled in, its persistence unit and archive pin, and asks for a reboot to unload the module (`playbooks/utilities/apt-upgrade.yml` reboots it drained). The container toolkit and DCGM are components of their own, with their own switches.

On DGX systems follow the DGX User Guide instead.

#### Updating the CUDA toolkit

CUDA is served as Lmod modules, one per CUDA minor, by default. When NVIDIA releases a new patch or minor, regenerate the role's catalog (it pins each runfile with NVIDIA's checksum) and re-run the playbook, in a maintenance window since the previous patch of a minor is removed:

```bash
python3 scripts/deepops/cuda_releases.py      # rewrites cuda_releases in roles/cuda_toolkit_defaults/defaults
ansible-playbook -K playbooks/slurm-cluster/nvidia-cuda-toolkit.yml   # slurm_install_cuda_toolkit: true
```

Every minor from `cuda_toolkit_oldest` through the driver branch's CUDA major is a module; on Rocky Linux and Ubuntu 26.04 only those NVIDIA ships for the release (the catalog's `shipped`: Rocky Linux 10's start at 13.0, Ubuntu 26.04's at 13.3, because no CUDA before 13.2 compiles against its C library). A cluster that moves its toolkit host to Ubuntu 26.04 therefore loses the CUDA 11 and 12 modules: builds with them move to a container. The toolkits install from the runfiles on every platform, into the shared tree on the host that owns it (the first slurm-master): the nodes that mount the tree install none. The default is the newest up to the CUDA release the driver branch ships with (`nvidia_driver_branch`; each CUDA release's branch is the table `nvidia_cuda_release_driver_branch` in `roles/nvidia_versions`, which needs a row for every catalog minor and refuses a branch newer than its newest row), so a plain `module load cuda` builds what the driver runs. A newer minor runs on the driver through NVIDIA's forward compatibility libraries of its release (the platform's own package, from the catalog's `compat`: Ubuntu's deb, the RHEL release's RPM, unpacked into `<toolkit>/compat` where NVIDIA's matrix `nvidia_cuda_compat_driver_branches` supports the driver's branch), which its module puts first, so its programs need the module loaded when they run; the module skips them on a host whose running driver is at or past theirs. It is marked in `module avail`, says so when loaded, and is the default only with `cuda_toolkit_default_from: newest` (default `driver`). Raising the driver branch moves the default, the marks and the libraries. Each module gives nvcc a host compiler it accepts (`cuda_toolkit_host_gcc`, installed by `roles/cuda_host_compiler` on every host), a minor with none the distribution carries is not offered, and the role builds a CUDA program with every module as an unprivileged user after installing.

For the single system-wide toolkit instead (`slurm_install_cuda: true`), the package follows the driver's CUDA release (`cuda_version`, for example `cuda-toolkit-13-5` for R620; set it to pin another); re-run `playbooks/nvidia-software/nvidia-cuda.yml`.

#### Updating the monitoring stack

The monitoring stack on a Slurm cluster deployed with DeepOps is container-based, and each image is pinned by tag and digest (`repo:tag@sha256:...`) in one variable: `prometheus_container`, `grafana_container`, `alertmanager_container`, `node_exporter_container`, `ipmi_exporter_container` and `dcgm_exporter_container`. The playbooks pull the pinned image at deploy time (`roles/container_image`, which refuses an unpinned reference); the units only run the local image and never pull when they start, so a moved tag or a registry outage cannot change or break a restart.

To upgrade, print the new pin and set it in your DeepOps configuration (or, for a new default, in the role's defaults), then re-run the playbook. The image reference is part of the unit file, so a new pin changes the unit and the playbook restarts the service.

```bash
uv run python scripts/deepops/image_pins.py pin prom/prometheus:<new tag>   # repo:tag@sha256:..., the line to pin
uv run python scripts/deepops/image_pins.py check                           # every pinned tag still points at its digest
```

From the provisioning node:

```bash
ansible-playbook -e hostlist=slurm-metric playbooks/slurm-cluster/prometheus.yml
ansible-playbook -e hostlist=slurm-metric playbooks/slurm-cluster/grafana.yml
ansible-playbook -e hostlist=slurm-metric playbooks/slurm-cluster/alertmanager.yml
ansible-playbook playbooks/slurm-cluster/prometheus-node-exporter.yml
ansible-playbook -l slurm-node playbooks/slurm-cluster/nvidia-dcgm-exporter.yml
```

`roles/nvidia-dcgm-exporter/files/dcgm-custom-metrics.csv` is the pinned release's own `default-counters.csv` with deepops' rows enabled (its header lists them). A new dcgm-exporter release can rename fields or change their units, as 4.9.0 did (Hz, J, 0 to 1 ratios, bytes): start from that release's file, enable the same rows, and move the Prometheus rules and dashboards in the same change. `tests/monitoring/test_dcgm_counters.py` fails while anything reads a field the file does not export.

#### Updating Enroot and Pyxis

Enroot is installed from NVIDIA's release packages: set `enroot_version` and the checksum of every release file your hosts install (`enroot_checksums`, keyed by file name; `roles/enroot/defaults/main.yml` lists the current ones, and a setting in your config replaces the role's whole list), then run:

```bash
ansible-playbook -K playbooks/container/enroot.yml [-l <list-of-nodes>]
```

Pyxis is a Slurm plugin built with the Slurm packages, against exactly that Slurm: set `slurm_pyxis_version` and its `slurm_pyxis_checksums` entry, then run the Slurm playbook, which builds and installs it with Slurm ([slurm-upgrade.md](../slurm-cluster/slurm-upgrade.md)):

```bash
ansible-playbook -K playbooks/slurm-cluster/slurm.yml
```

### Installing a new HPC SDK

The NVIDIA HPC SDK is installed in versioned directories, so that new versions are installed alongside the old ones.

To install a newer HPC SDK, first configure the version variables in your DeepOps configuration:

```yaml
hpcsdk_major_version: "<YY>"
hpcsdk_minor_version: "<M>"
hpcsdk_file_cuda: "<the newest CUDA that release bundles>"
hpcsdk_arch: "x86_64"
```

Then re-run the playbook to install:

```bash
ansible-playbook -l <install-node> playbooks/nvidia-software/nvidia-hpc-sdk.yml
```

Note that we typically install the HPC SDK in an NFS-shared directory, so this playbook only has to be executed on one node. The cluster login node is typically used.

### Updating OS packages

The maintenance upgrade is the same for both kinds of cluster: see [Updating OS packages](#updating-os-packages) above.
