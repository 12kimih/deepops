# Choosing between similar roles and playbooks

A few DeepOps roles and playbooks cover the same *domain* but do genuinely different
jobs, so they are kept separate on purpose (collapsing them would remove a
choice). This guide disambiguates the ones whose names look alike. None of these
pairs are duplicates.

## CUDA: one system toolkit vs many Lmod modules

| You want | Use | What it does |
|---|---|---|
| A single CUDA in the default PATH on each GPU node | `nvidia_cuda` role / `playbooks/nvidia-software/nvidia-cuda.yml` | Installs **one** CUDA toolkit from the NVIDIA apt/dnf repo (the driver is `nvidia-driver.yml`'s). Opt-in: `slurm_install_cuda: true`, then `slurm-cluster.yml` deploys it; off removes it. |
| Several CUDA versions users pick per job | `nvidia_cuda_toolkit` role / `playbooks/slurm-cluster/nvidia-cuda-toolkit.yml` | Installs **many** CUDA versions from the official `.run` files into `/sw` as Lmod modules (`module load cuda/<ver>`). Never touches the driver. Opt-in: `slurm_install_cuda_toolkit: true`, then `slurm-cluster.yml` deploys it. |

They are mutually exclusive: when serving CUDA as modules, leave
`slurm_install_cuda: false` (the default). The host **driver** is installed once by
`nvidia_driver` (`nvidia-driver.yml`) either way -- it is GPU-gated and skips
nodes with no GPU.

## Software-module build systems (all emit Lmod modulefiles)

- `lmod` -- the module engine; required by both below.
- `easy-build` -- build software with **EasyBuild**.
- `nvidia_cuda_toolkit` -- CUDA toolkits as modules (above).

Both sit on top of `lmod` and coexist.

## GPU telemetry: agent vs exporter

- `nvidia_dcgm` -- installs the **DCGM host service** (the on-node GPU telemetry agent).
- `nvidia-dcgm-exporter` -- deploys the **Prometheus DCGM exporter** (metrics endpoint + scrape config) used by the monitoring stack.

Different layers; the monitoring stack uses the exporter.

## GPU clock control (confusingly named)

- `playbooks/utilities/nvidia-set-gpu-clocks.yml` -- **locks/resets** the clock **frequency** (`nvidia-smi -lgc`/`-rgc`) on the hosts with GPUs (`slurm-node`, or `-e hostlist=`).

## GPU power limit (persists across reboots)

- `playbooks/nvidia-software/nvidia-power-limit.yml` (`nvidia_power_limit` role) -- caps the GPU **power draw** (`nvidia-smi -pl`) and installs a `nvidia-power-limit.service` systemd unit so the cap is re-applied on every boot (nvidia-smi otherwise resets it to the card default). Set the cap per GPU model with `nvidia_power_limit_watts_by_model` (every node with that model gets it, new ones included), a host's own with `nvidia_power_limit_watts`, or `-e` for a one-off that the next run without it undoes, and target specific nodes with `-l`/`-e hostlist=`. Unlike the clock playbook above, this is a persistent, GPU-gated systemd setting, not a one-shot runtime command. The wattage lands in `/etc/nvidia-power-limit.conf`, which the systemd unit reads and the power policy (`playbooks/generic/power-policy.yml`) holds every GPU at; no job changes it.

## PCIe ACS (GPU peer-to-peer)

- `playbooks/generic/power-policy.yml` (`power_policy` role) -- holds every host's power management at full performance: the CPU governor, its EPP hint and turbo, PCIe ASPM and SATA link power at runtime, and the same plus NVMe power states on the kernel command line; on GPU hosts every GPU's power limit (the `nvidia_power_limit` cap, else the card default), default application clocks and no clock lock, with persistence mode reported. It applies at boot before slurmd and again every `power_policy_interval`, so a job or package that switches one is put back; the alerts in `roles/prometheus/files/rules/power-policy.yml` name a setting the kernel refuses (the firmware owns it) or one that keeps being switched. Nothing else changes these: no Slurm prolog or epilog part sets a CPU or GPU for a job.
- `playbooks/generic/pcie-acs.yml` (`pcie_acs` role) -- turns PCIe Access Control Services off on every device that has it, at every boot before the GPUs are opened, so GPUs below one PCIe switch talk peer to peer (NCCL's guidance for bare metal). NHC drains a node where ACS is back on; `playbooks/utilities/verify-acs.yml` reports it with the IOMMU state.

## Crash dumps

- `playbooks/generic/coredump.yml` (`coredump` role) -- hands crashing processes to **systemd-coredump** on every host, in place of apport's core handler on Ubuntu (apport itself stays). Every crash is logged to the journal; a core is stored only within the process's core size limit (`ulimit -c`, which a Slurm job takes from where it was submitted unless the site's `PropagateResourceLimits` leaves it out), readable by its owner with `coredumpctl`, and kept two weeks (the distribution's own rule). `coredump_settings` sets coredump.conf over systemd's bounds.

## Disk quotas (login nodes, /home)

- `playbooks/generic/home-links.yml` (`home_links` role) -- what programs fill in people's homes (`.cache`, `.local`) kept on the host's data disk as links, made for new accounts and moved from existing homes every hour, for homes on a host's own system disk. See [home-links.md](home-links.md).
- `playbooks/generic/host-drift.yml` (`host_drift` role) -- what was changed on each host by hand, as metrics and alerts: files and unit overrides nothing owns, conffile edits, apt runs a person typed, and PAM stacks pam-auth-update would rewrite. On every host. See [host-drift.md](host-drift.md).
- `playbooks/slurm-cluster/host-evidence.yml` (`host_evidence` role) -- the facts of a host its alerts state and no exporter gives, every minute: the processes on a GPU in no Slurm job, the memory each person's logins and jobs hold, each failed unit's result. On every host, with the monitoring. See [slurm-monitor.md](../slurm-cluster/slurm-monitor.md).
- `playbooks/generic/nfs-cache.yml` (`nfs_cache` role) -- what a host read over NFS, kept on its own disk for the next read (FS-Cache), for the mounts `nfs_cache_mounts` names. Off by default. See [slurm-nfs.md](../slurm-cluster/slurm-nfs.md#a-read-cache-on-the-node).
- `playbooks/generic/disk-metrics.yml` (`disk_metrics` role) -- what each disk says of its own health (SMART) as metrics and alerts: an SSD worn out, a disk about to fail or with errors. On every host but a virtual machine. See [disk-health.md](disk-health.md).
- `playbooks/generic/raid-metrics.yml` (`raid_metrics` role) -- a Broadcom MegaRAID controller's health from storcli as metrics and alerts: degraded arrays, failed or erroring drives, and a write cache that writes through without a CacheVault. On the hosts whose `host_vars` turn `slurm_enable_raid_metrics` on. See [raid.md](raid.md).
- `playbooks/generic/raid-policy.yml` (`raid_policy` role) -- each virtual drive of that controller at its declared cache policy (`raid_policy_vd`: write-back by default, always write-back refused); only what differs is set. On the hosts whose `host_vars` turn `slurm_enable_raid_policy` on. See [raid.md](raid.md).
- `playbooks/generic/disk-quota.yml` (`disk_quota` role) -- per-user quotas on local ext4 and XFS filesystems (a login node's disk, which it may share with the controller, its database and the logs, and the home server's `/home`) and on IBM Storage Scale file systems, with temporary larger limits approved per person. Everyone in the roster is limited, administrators too; root and the system accounts never are. It counts before it limits, exports each user's usage, and takes its mount options from `host_baseline_mount_options`. See [disk-quota.md](disk-quota.md).
- `playbooks/slurm-cluster/shared-space.yml` (`shared_space` role) -- the shared part of `/home`: datasets, models and container images the account `shared` (whose home it is) writes for everyone, and the collaboration folders of `shared_projects`, one group each, published with the other cluster groups. Nothing there is removed by a deploy. See [shared-space.md](../slurm-cluster/shared-space.md).
- `playbooks/slurm-cluster/project-disks.yml` (`project_disks` role) -- a collaboration folder that is a disk of its own, on the host that holds and exports it (`[project-server]`): the project's group and ACLs on the folder at its top, nothing on the disk touched. See [the shared space](../slurm-cluster/shared-space.md).
- `playbooks/slurm-cluster/slurm-jobs.yml` (`slurm_jobs` role) -- Slurm's job scripts (prolog, epilog, task prolog), node access and submit policy without its packages, its configuration or a restart, from the same tasks `slurm.yml` runs. Where the site holds Slurm back it is what still comes, in the node images too. See [Holding Slurm back](../slurm-cluster/slurm-upgrade.md#holding-slurm-back).
- `playbooks/slurm-cluster/slurm-settings.yml` (`slurm` role) -- the settings of `slurm.conf`, `cgroup.conf` and `slurmdbd.conf` that the Slurm that runs can take, put into the files that run, for a site that holds Slurm back; what stays is listed with why. See [Holding Slurm back](../slurm-cluster/slurm-upgrade.md#holding-slurm-back).
- `playbooks/slurm-cluster/submit-holds.yml` (`submit_holds` role) -- someone at a disk hard limit cannot submit Slurm jobs until they free space, told why at submit time; running jobs go on. No one is held for a limit before its `from` day (disk_quota_filesystems), the grace for those already past it. Run `slurm.yml` after it, so `job_submit.lua` reads the holds. See [disk-quota.md](disk-quota.md#no-new-slurm-jobs-at-a-hard-limit).
- `playbooks/generic/scratch-space.yml` (`scratch_space` role) -- every person's own directory on the fast scratch space, as under /home; their space there is their user quota (`disk_quota`)
- `playbooks/generic/cluster-bot.yml` (`cluster_bot` role) -- the cluster's Slack app: it keeps the cluster's channels and passes the bans between the hosts (`slack_bot_token`), and takes the requests people, or the administrators alone, make themselves (`cluster_bot_serves`), in Socket Mode, no port opened (the subcommands `cluster_bot.commands` lists; `slack_app_token`). See [cluster-bot.md](../slurm-cluster/cluster-bot.md).
- `playbooks/generic/slack-apps.yml` (`slack_apps` role) -- the cluster's Slack apps (the cluster bot's, the Grafana sign-in's) kept as the manifests the deploy writes for them, daily and at each deploy of their roles, through the site's manager app; on the cluster bot's host while `slack_manager_token` is set. See [cluster-bot.md](../slurm-cluster/cluster-bot.md#keeping-the-apps-as-their-manifests).

## Container registries (three different deploy targets)

- `standalone-container-registry` -- a Docker `registry` daemon on a **bare-metal** host. With `standalone_container_registry_cache_enable` it runs as a Docker Hub pull-through cache instead, which cannot be pushed to. Without it the registry takes pushes and has no authentication, so the role refuses it unless `standalone_container_registry_allow_unauthenticated_push: true` accepts that.
- `k8s-internal-container-registry` -- a registry deployed **into Kubernetes** via Helm.
- `nginx-docker-registry-cache` -- a **pull-through cache/proxy** that speeds up repeated image pulls (client + server).

## RDMA / InfiniBand drivers

- `mofed` -- the modern **DOCA-OFED** driver (apt/dnf repo, multi-OS). **Use this.**
  DOCA pins driver and firmware per release and does not publish every OS and
  architecture for each version: confirm `mofed_doca_version` for your adapter and OS
  on NVIDIA's DOCA downloads page, and validate on RDMA hardware, before deploying.
- `nvidia-network-operator` -- SR-IOV, RDMA and Multus for Kubernetes pods, from NVIDIA
  Network Operator's Helm chart.

## Time synchronization

- `chrony` (`playbooks/generic/chrony-client.yml`) -- the default and only
  time-sync path. Every host takes time from `chrony_upstream`, or, with
  `chrony_serve_hosts` set (for example the first slurm-master), only those hosts do
  and serve the rest over `cluster_networks`, keeping the cluster in step while the
  outside is unreachable. The time zone is `locale_timezone` (roles/locale), set with
  the locale by `playbooks/generic/locale.yml`; `playbooks/generic/default-target.yml`
  sets the boot target (`default_target`, multi-user.target). All three run in both
  cluster deploys.
- `crash_restart` (`playbooks/generic/crash-restart.yml`) -- a host whose kernel panics or
  whose system freezes starts again by itself ([how](crash-restart.md)); in every deploy.

## Where each component runs

A deploy places each component by its switches and host groups, and removes it from the
hosts it no longer belongs on (with its switch, or only when it is named in
`deepops_component_removals`: explicit). The table is the registry,
`deepops_component_registry` in `roles/deploy_defaults/vars/main.yml`.

<!-- BEGIN GENERATED: components -->
| Component | Role | Switches | Hosts | Needs | Removal |
|---|---|---|---|---|---|
| `chrony` | `deepops_chrony` | `chrony_install` | `slurm-cluster`, `k8s_cluster`, `server-cluster` | - | explicit |
| `ldap_server` | `ldap_server` | `ldap_suffix` | the first `ldap-server` | - | explicit |
| `nis_server` | `nis_server` | `nis_domain` | the first `nis-master` | - | explicit |
| `nis_client` | `nis_client` | `directory_service` | `all` | - | explicit |
| `sssd_client` | `sssd_client` | `directory_service` | `all` | - | explicit |
| `rsyslog_server` | `rsyslog_server` | `kube_enable_rsyslog_server`, `slurm_enable_rsyslog_server` | the first `slurm-master`, the first `kube_control_plane` | - | with its switch |
| `rsyslog_client` | `rsyslog_client` | `kube_enable_rsyslog_client`, `slurm_enable_rsyslog_client` | `slurm-cluster`, `k8s_cluster` | - | with its switch |
| `log_search` | `log_search` | `slurm_enable_log_search`, `slurm_enable_rsyslog_server` | the first `slurm-master` | `docker` | with its switch |
| `fail2ban` | `fail2ban` | `kube_enable_fail2ban`, `server_enable_fail2ban`, `slurm_enable_fail2ban` | `slurm-cluster`, `k8s_cluster`, `server-cluster` | - | explicit |
| `docker` | `docker` | `server_enable_docker` | `server-cluster` | - | explicit |
| `standalone_container_registry` | `standalone-container-registry` | `kube_enable_container_registry`, `slurm_enable_container_registry` | `slurm-master`, `kube_control_plane` | `docker` | with its switch |
| `nginx_docker_cache` | `nginx-docker-registry-cache` | `slurm_enable_nginx_docker_cache` | `slurm-cache` | `docker` | with its switch |
| `nginx_docker_cache_client` | `nginx-docker-registry-cache-client` | `slurm_enable_nginx_docker_cache` | `slurm-node` | `docker` | with its switch |
| `gpu_operator` | `nvidia-gpu-operator` | `deepops_gpu_operator_enabled` | the first `kube_control_plane` | - | with its switch |
| `k8s_gpu_plugin` | `nvidia-k8s-gpu-device-plugin` | `deepops_gpu_operator_enabled` | the first `kube_control_plane` | - | with its switch |
| `k8s_nfs_client` | `nfs-client-provisioner` | `k8s_nfs_client_provisioner` | the first `kube_control_plane` | - | with its switch |
| `prometheus` | `prometheus` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-metric`, `server-metric` | `docker` | with its switch |
| `alertmanager` | `alertmanager` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-metric`, `server-metric` | `docker` | with its switch |
| `thanos` | `thanos` | `monitoring_scope`, `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-metric`, `server-metric` | `docker`, `prometheus` | with its switch |
| `grafana` | `grafana` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-metric`, `server-metric` | `docker`, `prometheus` | with its switch |
| `web_gateway` | `web_gateway` | `server_enable_web_gateway`, `slurm_enable_web_gateway` | `slurm-metric`, `server-metric` | `grafana` | with its switch |
| `node_exporter` | `prometheus-node-exporter` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-cluster`, `server-cluster` | `docker` | with its switch |
| `ipmi_exporter` | `prometheus-ipmi-exporter` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-cluster`, `server-cluster` | `docker` | with its switch |
| `dcgm_exporter` | `nvidia-dcgm-exporter` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-node`, `server-cluster` | `docker`, `nvidia_container_toolkit` | with its switch |
| `io_usage` | `io_usage` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-cluster`, `server-cluster` | `node_exporter` | with its switch |
| `host_evidence` | `host_evidence` | `server_enable_monitoring`, `slurm_enable_monitoring` | `slurm-cluster`, `server-cluster` | `node_exporter` | with its switch |
| `slurm_metrics` | `slurm_metrics` | `slurm_enable_monitoring` | `slurm-metric` | `node_exporter` | with its switch |
| `slurm_backup` | `slurm_backup` | `slurm_backup_destinations`, `slurm_enable_backup` | the first `slurm-master` | - | with its switch |
| `gpu_diag_idle` | `gpu_diag_idle` | `install_dcgm`, `slurm_enable_gpu_diag_idle` | the first `slurm-master` | - | with its switch |
| `node_fill` | `node_fill` | `deepops_deploy_holds`, `slurm_enable_node_fill` | the first `slurm-master` | - | with its switch |
| `node_recovery` | `node_recovery` | `slurm_enable_node_recovery` | the first `slurm-master` | - | with its switch |
| `energy_ledger` | `energy_ledger` | `slurm_enable_energy_ledger`, `slurm_enable_monitoring` | the first `slurm-master` | - | with its switch |
| `status_mail` | `status_mail` | `slurm_enable_monitoring`, `slurm_enable_status_mail` | the first `slurm-master` | - | with its switch |
| `record_archive` | `record_archive` | `slurm_enable_monitoring`, `slurm_enable_record_archive` | `slurm-metric`, the first `slurm-master` | - | with its switch |
| `nfsd_usage` | `nfsd_usage` | `slurm_enable_monitoring`, `slurm_enable_nfsd_usage` | `slurm-nfs` | `node_exporter` | with its switch |
| `fs_usage` | `fs_usage` | `slurm_enable_fs_usage`, `slurm_enable_monitoring` | `slurm-cluster` | `node_exporter` | with its switch |
| `io_fairness` | `io_fairness` | `slurm_enable_io_fairness` | `slurm-nfs` | - | with its switch |
| `job_notice` | `job_notice` | `slurm_enable_job_notices` | `slurm-master` | - | with its switch |
| `submit_holds` | `submit_holds` | `slurm_enable_submit_holds` | `slurm-master` | - | with its switch |
| `slurm_usage_report` | `slurm_usage_report` | `slurm_enable_monitoring` | `slurm-metric` | `prometheus` | with its switch |
| `openhpc_repos` | `openhpc_repos` | `slurm_enable_openhpc_repos` | `slurm-cluster` | - | with its switch |
| `lmod` | `lmod` | `server_enable_lmod`, `slurm_install_lmod` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `cluster_tools` | `cluster_tools` | `server_enable_cluster_tools`, `slurm_install_cluster_tools` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `nfs` | `nfs` | `k8s_deploy_nfs_server`, `slurm_enable_nfs_server` | `slurm-nfs`, the first `kube_control_plane` | - | explicit |
| `nfs_client` | `nfs_client` | `slurm_enable_nfs_client_nodes` | `slurm-nfs-client` | - | explicit |
| `nfs_cache` | `nfs_cache` | `nfs_cache_mounts`, `slurm_enable_nfs_client_nodes` | `slurm-nfs-client` | - | with its switch |
| `nvidia_driver` | `nvidia_driver` | `deepops_gpu_operator_enabled`, `gpu_operator_preinstalled_nvidia_software`, `server_enable_nvidia_driver`, `slurm_cluster_install_nvidia_driver` | `slurm-cluster`, `k8s_cluster`, `server-cluster` | - | explicit |
| `nvidia_container_toolkit` | `nvidia_container_toolkit` | `deepops_gpu_operator_enabled`, `server_enable_nvidia_container_toolkit` | `k8s_cluster`, `server-cluster` | - | with its switch |
| `nvidia_power_limit` | `nvidia_power_limit` | `slurm_cluster_configure_gpu_power_limit` | `slurm-node` | - | with its switch |
| `pcie_acs` | `pcie_acs` | `server_enable_pcie_acs`, `slurm_disable_pcie_acs` | `slurm-node`, `server-cluster` | - | with its switch |
| `power_policy` | `power_policy` | `server_enable_power_policy`, `slurm_enable_power_policy` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `hpcsdk` | `nvidia_hpc_sdk` | `server_enable_hpcsdk`, `slurm_install_hpcsdk` | the first `slurm-login`, `server-cluster` | - | with its switch |
| `cuda` | `nvidia_cuda` | `slurm_install_cuda` | `slurm-cluster` | - | with its switch |
| `cuda_host_compiler` | `cuda_host_compiler` | `server_enable_cuda_toolkit`, `slurm_install_cuda_toolkit` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `cuda_toolkit` | `nvidia_cuda_toolkit` | `server_enable_cuda_toolkit`, `slurm_install_cuda_toolkit` | the first `slurm-master`, `server-cluster` | `cuda_host_compiler` | with its switch |
| `openhpc_software` | `openhpc_software` | `slurm_enable_openhpc_software` | the first `slurm-master` | `openhpc_repos` | with its switch |
| `miniforge` | `miniforge` | `slurm_enable_miniforge` | the first `slurm-master` | - | with its switch |
| `job_examples` | `job_examples` | `slurm_enable_job_examples` | the first `slurm-master` | - | with its switch |
| `easybuild` | `easy-build` | `slurm_install_easybuild` | the first `slurm-master` | - | with its switch |
| `enroot` | `enroot` | `server_enable_enroot`, `slurm_install_enroot` | `slurm-cluster`, `server-cluster` | `nvidia_container_toolkit` | with its switch |
| `pyxis` | `pyxis` | `slurm_install_enroot`, `slurm_install_pyxis` | `slurm-cluster` | `enroot` | with its switch |
| `apptainer` | `apptainer` | `server_enable_apptainer`, `slurm_enable_apptainer` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `podman` | `podman` | `server_enable_podman`, `slurm_install_podman` | `slurm-node`, `server-cluster` | - | with its switch |
| `bubblewrap` | `bubblewrap` | `server_enable_bubblewrap`, `slurm_enable_bubblewrap` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `container_storage_gc` | `container_storage_gc` | `server_enable_container_storage_gc`, `slurm_enable_container_storage_gc` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `rolling_updates` | `rolling_updates` | `slurm_enable_rolling_updates` | the first `slurm-master` | - | with its switch |
| `openmpi` | `openmpi` | `slurm_cluster_install_openmpi` | `slurm-cluster` | - | with its switch |
| `job_scratch` | `job_scratch` | `slurm_enable_job_scratch` | `slurm-node` | - | with its switch |
| `nhc` | `nhc` | `slurm_install_nhc` | `slurm-node` | - | with its switch |
| `dcgm` | `nvidia_dcgm` | `install_dcgm`, `server_enable_dcgm` | `slurm-node`, `server-cluster` | - | with its switch |
| `dns_resolver` | `dns_resolver` | `server_enable_dns_resolver`, `slurm_enable_dns_resolver` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `host_drift` | `host_drift` | `server_enable_host_drift`, `slurm_enable_host_drift` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `user_path_check` | `user_path_check` | `server_enable_monitoring`, `server_enable_user_path_check`, `slurm_enable_monitoring`, `slurm_enable_user_path_check` | `slurm-login`, `server-cluster` | `node_exporter` | with its switch |
| `home_links` | `home_links` | `server_enable_home_links`, `slurm_enable_home_links` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `disk_metrics` | `disk_metrics` | `server_enable_disk_metrics`, `slurm_enable_disk_metrics`, `software_disk_tools` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `raid_metrics` | `raid_metrics` | `server_enable_raid_metrics`, `slurm_enable_raid_metrics` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `raid_policy` | `raid_policy` | `server_enable_raid_policy`, `slurm_enable_raid_policy` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `egress_policy` | `egress_policy` | `server_enable_egress_policy`, `slurm_enable_egress_policy` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `ingress_policy` | `ingress_policy` | `server_enable_ingress_policy`, `slurm_enable_ingress_policy` | `slurm-cluster`, `server-cluster` | - | with its switch |
| `nat_gateway` | `nat_gateway` | `slurm_enable_nat_gateway` | `slurm-cluster` | - | with its switch |
| `coredump` | `coredump` | `kube_enable_coredump`, `server_enable_coredump`, `slurm_enable_coredump` | `slurm-cluster`, `k8s_cluster`, `server-cluster` | - | with its switch |
| `tigervnc` | `tigervnc` | `server_enable_tigervnc` | `server-cluster` | - | explicit |
| `rdma_core` | `rdma_core` | `kube_enable_rdma_core`, `slurm_enable_rdma_core` | `slurm-cluster`, `k8s_cluster` | - | with its switch |
| `disk_quota` | `disk_quota` | `server_enable_disk_quota`, `slurm_enable_disk_quota`, `slurm_enable_storage_scale_quota` | `slurm-login`, `slurm-nfs`, `scratch-server`, `storage-scale-admin`, `server-cluster` | - | with its switch |
| `local_tmp` | `local_tmp` | `server_enable_local_tmp`, `slurm_enable_local_tmp` | `slurm-login`, `server-cluster` | - | with its switch |
| `login_private_dirs` | `login_private_dirs` | `server_enable_login_private_dirs`, `slurm_enable_login_private_dirs` | `slurm-login`, `server-cluster` | - | with its switch |
| `ssh_rate` | `ssh_rate` | `server_enable_ssh_rate`, `slurm_enable_ssh_rate` | `slurm-login`, `server-cluster` | - | with its switch |
| `shared_space` | `shared_space` | `slurm_enable_shared_space` | the first `slurm-nfs` | - | with its switch |
| `project_disks` | `project_disks` | `slurm_enable_project_disks` | `project-server` | - | with its switch |
| `package_mirror` | `package_mirror` | `package_mirror_root` | `package-mirror` | - | with its switch |
| `shared_data_watch` | `shared_data_watch` | `slurm_enable_shared_data_watch` | the first `slurm-nfs`, `slurm-nfs-client` | `node_exporter` | with its switch |
| `scratch_space` | `scratch_space` | `slurm_enable_scratch_space` | `scratch-server` | - | with its switch |
| `storage_scale_client` | `storage_scale_client` | `slurm_enable_storage_scale_client` | `storage-scale-client`, `warewulf-image` | - | explicit |
| `warewulf` | `warewulf` | `slurm_enable_warewulf` | the first `warewulf-server` | - | explicit |
| `cluster_bot` | `cluster_bot` | `server_enable_cluster_bot`, `slurm_enable_cluster_bot` | the first `slurm-master`, the first `server-metric` | - | with its switch |
| `slack_apps` | `slack_apps` | `server_enable_slack_apps`, `slurm_enable_slack_apps` | the first `slurm-master`, the first `server-metric` | - | with its switch |
<!-- END GENERATED: components -->
