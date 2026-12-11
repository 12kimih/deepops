# Platforms

deepops deploys to four operating systems: Ubuntu 24.04 and 26.04, Rocky Linux 9 and
10. One table names them, `deepops_platforms` in `roles/platforms/vars/main.yml`, with
the facts that identify each (Ubuntu by its release, Rocky Linux by its major version),
the container its molecule scenarios run in, and the roles not yet ported to it.

<!-- BEGIN GENERATED: os-matrix -->
| Platform | Ported | Roles not yet ported |
|---|---|---|
| Ubuntu 24.04 | yes | - |
| Ubuntu 26.04 | in part | `ai_agent_rules`, `alertmanager`, `ara_server`, `bmc`, `break_glass`, `bubblewrap`, `cluster_bot`, `cluster_sudoers`, `cluster_tools`, `cluster_tools_lib`, `container_storage_gc`, `coredump`, `cuda_host_compiler`, `deepops_chrony`, `deepops_hosts`, `default_target`, `deploy_lock`, `disk_quota`, `dns_resolver`, `docker`, `docker-login`, `docker_socket_group`, `easy-build`, `egress_policy`, `enroot`, `facts`, `fail2ban`, `gpu_diag_idle`, `grafana`, `host_baseline`, `host_drift`, `host_evidence`, `ingress_policy`, `io_fairness`, `io_usage`, `job_notice`, `job_scratch`, `journald`, `k8s-internal-container-registry`, `kerberos_client`, `ldap_server`, `lmod`, `locale`, `login_private_dirs`, `login_shells`, `maas-controller`, `maintenance`, `maintenance_window`, `mofed`, `move-home-dirs`, `netapp-trident`, `netplan`, `nfs`, `nfs-client-provisioner`, `nfs_client`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `nhc`, `nis_client`, `nis_server`, `node_user_policy`, `nvidia-dcgm-exporter`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia-network-operator`, `nvidia-peer-memory`, `nvidia_container_toolkit`, `nvidia_cuda`, `nvidia_cuda_toolkit`, `nvidia_dcgm`, `nvidia_driver`, `nvidia_ecc`, `nvidia_hpc_sdk`, `nvidia_power_limit`, `open_ondemand`, `openhpc_repos`, `openmpi`, `os_updates`, `package_repos`, `pcie_acs`, `people`, `podman`, `power_policy`, `prometheus`, `prometheus-ipmi-exporter`, `prometheus-node-exporter`, `prometheus-slurm-exporter`, `pyxis`, `raid_metrics`, `raid_policy`, `rolling_updates`, `root_access`, `rsyslog_client`, `rsyslog_server`, `runai`, `scratch_space`, `serial_console`, `shared_space`, `site_secrets`, `slurm`, `slurm_backup`, `slurm_metrics`, `slurm_usage_report`, `ssh_rate`, `sshd`, `sssd_client`, `stale_files`, `standalone-container-registry`, `submit_holds` |
| Rocky Linux 9 | in part | `ai_agent_rules`, `alertmanager`, `ara_server`, `bmc`, `break_glass`, `bubblewrap`, `cluster_bot`, `cluster_sudoers`, `cluster_tools`, `cluster_tools_lib`, `container_storage_gc`, `coredump`, `cuda_host_compiler`, `deepops_chrony`, `deepops_hosts`, `default_target`, `deploy_lock`, `disk_quota`, `dns_resolver`, `docker`, `docker-login`, `docker_socket_group`, `easy-build`, `egress_policy`, `enroot`, `facts`, `fail2ban`, `gpu_diag_idle`, `grafana`, `host_baseline`, `host_drift`, `host_evidence`, `ingress_policy`, `io_fairness`, `io_usage`, `job_notice`, `job_scratch`, `journald`, `k8s-internal-container-registry`, `kerberos_client`, `ldap_server`, `lmod`, `locale`, `login_private_dirs`, `login_shells`, `maas-controller`, `maintenance`, `maintenance_window`, `mofed`, `move-home-dirs`, `netapp-trident`, `netplan`, `nfs`, `nfs-client-provisioner`, `nfs_client`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `nhc`, `nis_client`, `nis_server`, `node_user_policy`, `nvidia-dcgm-exporter`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia-network-operator`, `nvidia-peer-memory`, `nvidia_container_toolkit`, `nvidia_cuda`, `nvidia_cuda_toolkit`, `nvidia_dcgm`, `nvidia_driver`, `nvidia_ecc`, `nvidia_hpc_sdk`, `nvidia_power_limit`, `open_ondemand`, `openhpc_repos`, `openmpi`, `os_updates`, `pcie_acs`, `people`, `podman`, `power_policy`, `prometheus`, `prometheus-ipmi-exporter`, `prometheus-node-exporter`, `prometheus-slurm-exporter`, `pyxis`, `raid_metrics`, `raid_policy`, `rolling_updates`, `root_access`, `rsyslog_client`, `rsyslog_server`, `runai`, `scratch_space`, `serial_console`, `shared_space`, `site_secrets`, `slurm`, `slurm_backup`, `slurm_metrics`, `slurm_usage_report`, `ssh_rate`, `sshd`, `sssd_client`, `stale_files`, `standalone-container-registry`, `submit_holds` |
| Rocky Linux 10 | in part | `ai_agent_rules`, `alertmanager`, `ara_server`, `bmc`, `break_glass`, `bubblewrap`, `cluster_bot`, `cluster_sudoers`, `cluster_tools`, `cluster_tools_lib`, `container_storage_gc`, `coredump`, `cuda_host_compiler`, `deepops_chrony`, `deepops_hosts`, `default_target`, `deploy_lock`, `disk_quota`, `dns_resolver`, `docker`, `docker-login`, `docker_socket_group`, `easy-build`, `egress_policy`, `enroot`, `facts`, `fail2ban`, `gpu_diag_idle`, `grafana`, `host_baseline`, `host_drift`, `host_evidence`, `ingress_policy`, `io_fairness`, `io_usage`, `job_notice`, `job_scratch`, `journald`, `k8s-internal-container-registry`, `kerberos_client`, `ldap_server`, `lmod`, `locale`, `login_private_dirs`, `login_shells`, `maas-controller`, `maintenance`, `maintenance_window`, `mofed`, `move-home-dirs`, `netapp-trident`, `netplan`, `nfs`, `nfs-client-provisioner`, `nfs_client`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `nhc`, `nis_client`, `nis_server`, `node_user_policy`, `nvidia-dcgm-exporter`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia-network-operator`, `nvidia-peer-memory`, `nvidia_container_toolkit`, `nvidia_cuda`, `nvidia_cuda_toolkit`, `nvidia_dcgm`, `nvidia_driver`, `nvidia_ecc`, `nvidia_hpc_sdk`, `nvidia_power_limit`, `open_ondemand`, `openhpc_repos`, `openmpi`, `os_updates`, `pcie_acs`, `people`, `podman`, `power_policy`, `prometheus`, `prometheus-ipmi-exporter`, `prometheus-node-exporter`, `prometheus-slurm-exporter`, `pyxis`, `raid_metrics`, `raid_policy`, `rolling_updates`, `root_access`, `rsyslog_client`, `rsyslog_server`, `runai`, `scratch_space`, `serial_console`, `shared_space`, `site_secrets`, `slurm`, `slurm_backup`, `slurm_metrics`, `slurm_usage_report`, `ssh_rate`, `sshd`, `sssd_client`, `stale_files`, `standalone-container-registry`, `submit_holds` |
<!-- END GENERATED: os-matrix -->

## What ported means

A managed role (a component of `deepops_component_registry` or one of
`deepops_managed_roles`, `roles/deploy_defaults/vars/main.yml`) is ported to a platform
when both hold:

- **It installs there as the upstream documents for that platform say.** Its
  conformance record (`conformance/`, [Upstream conformance records](conformance.md))
  lists the documents read for that platform, from the prerequisites on, and the code
  that meets each requirement. A package the distribution ships is pinned to this
  table: taking a role off a platform's `pending` list makes
  `scripts/deepops/conformance.py check` fail until its record names that platform,
  which means its documents were read for it.
- **Its scenarios pass there.** `scripts/deepops/molecule.py list` runs every scenario
  on every platform its role is not pending on, in that platform's image; CI runs each.

Only then does the role leave `pending`. `pending: all` means no role is ported yet.

## What a deploy does on a platform

Every managed role depends first on `roles/platforms`, with `platforms_role` set to its
own name. Before the role, or anything it depends on, changes a host, the check reads
the host's distribution and stops the play when the host runs none of the platforms or
the role is still pending on its platform. It runs once per role and play, for a role
the play lists and for one a task includes, whole or a part of it. The controller
(localhost outside the inventory) is no target.

Nothing else names a supported release. Role metadata lists no platforms, and a table
keyed by release (the Slurm build images, the DGX OS releases) holds only releases of
this table; `tests/platforms` checks both.

## Porting a role

1. Read the upstream installation documents for the platform, the newest for the
   pinned version, from the prerequisites on; write them into the role's conformance
   record with the requirements they set and the code that meets each.
2. Write the platform's path in the role: the distribution's package manager, its
   names for packages, services, paths and groups, as those documents give them. A
   difference between platforms is a variable of the role (or a filter for a shared
   vocabulary, like `plugins/filter/arch.py`), never a copy of the tasks.
3. Run its scenarios on the platform (`scripts/deepops/molecule.py test ROLE@PLATFORM`).
4. Take the role off the platform's `pending` list.

## Retired

Ubuntu 22.04 and EL 8 are no longer platforms: their tables, task files and branches
were removed. A host still on one is refused by the check above.
