# Platforms

deepops deploys to four operating systems: Ubuntu 24.04 and 26.04, Rocky Linux 9 and
10. One table names them, `deepops_platforms` in `roles/platforms/vars/main.yml`, with
the facts that identify each (Ubuntu by its release, Rocky Linux by its major version),
the container its molecule scenarios run in, and the roles not yet ported to it.

<!-- BEGIN GENERATED: os-matrix -->
| Platform | Ported | Roles not yet ported | Not offered there |
|---|---|---|---|
| Ubuntu 24.04 | in part | `fs_usage`, `miniforge`, `openhpc_software`, `package_mirror`, `storage_scale_client`, `storage_scale_filesets` | - |
| Ubuntu 26.04 | in part | `ai_agent_rules`, `alertmanager`, `apptainer`, `ara_server`, `bmc`, `break_glass`, `bubblewrap`, `cluster_bot`, `cluster_sudoers`, `cluster_tools`, `cluster_tools_lib`, `container_storage_gc`, `coredump`, `crash_restart`, `cuda_host_compiler`, `deepops_chrony`, `deepops_hosts`, `default_target`, `deploy_lock`, `disk_quota`, `dns_resolver`, `docker`, `docker-login`, `docker_socket_group`, `easy-build`, `egress_policy`, `energy_ledger`, `enroot`, `facts`, `fail2ban`, `fs_usage`, `gpu_diag_idle`, `grafana`, `home_links`, `host_baseline`, `host_drift`, `host_evidence`, `ingress_policy`, `io_fairness`, `io_usage`, `job_notice`, `job_scratch`, `journald`, `k8s-internal-container-registry`, `kerberos_client`, `ldap_server`, `lmod`, `local_tmp`, `locale`, `log_search`, `login_private_dirs`, `login_shells`, `maas-controller`, `maintenance`, `maintenance_window`, `miniforge`, `mofed`, `move-home-dirs`, `nat_gateway`, `netapp-trident`, `netplan`, `nfs`, `nfs-client-provisioner`, `nfs_client`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `nhc`, `nis_client`, `nis_server`, `node_recovery`, `node_user_policy`, `nvidia-dcgm-exporter`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia-network-operator`, `nvidia-peer-memory`, `nvidia_container_toolkit`, `nvidia_cuda`, `nvidia_cuda_toolkit`, `nvidia_dcgm`, `nvidia_driver`, `nvidia_ecc`, `nvidia_hpc_sdk`, `nvidia_power_limit`, `openhpc_repos`, `openhpc_software`, `openmpi`, `os_updates`, `package_mirror`, `package_repos`, `pcie_acs`, `people`, `podman`, `power_policy`, `prometheus`, `prometheus-ipmi-exporter`, `prometheus-node-exporter`, `prometheus-slurm-exporter`, `pyxis`, `raid_metrics`, `raid_policy`, `rdma_core`, `record_archive`, `rolling_updates`, `root_access`, `rsyslog_client`, `rsyslog_server`, `runai`, `scratch_space`, `serial_console`, `shared_data_watch`, `shared_space`, `site_secrets`, `slack_apps`, `slurm`, `slurm_backup`, `slurm_jobs`, `slurm_metrics`, `slurm_usage_report`, `ssh_rate`, `sshd`, `sssd_client`, `stale_files`, `standalone-container-registry`, `status_mail`, `storage_scale_client`, `storage_scale_filesets`, `submit_holds`, `thanos`, `tigervnc`, `user_path_check`, `warewulf`, `web_gateway` | - |
| Rocky Linux 9 | in part | `bmc`, `docker-login`, `docker_socket_group`, `easy-build`, `home_links`, `k8s-internal-container-registry`, `kerberos_client`, `maas-controller`, `mofed`, `move-home-dirs`, `netapp-trident`, `netplan`, `nfs`, `nfs-client-provisioner`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia_cuda`, `nvidia_hpc_sdk`, `openmpi`, `prometheus-slurm-exporter`, `rolling_updates`, `runai`, `shared_space`, `standalone-container-registry`, `tigervnc` | `nis_client`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nis_server`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nvidia-network-operator`: NVIDIA supports it on Red Hat Enterprise Linux and names no Rocky Linux; `shared_data_watch`: the release's kernel (5.14) cannot watch a network filesystem with fanotify |
| Rocky Linux 10 | in part | `bmc`, `bubblewrap`, `disk_quota`, `dns_resolver`, `docker-login`, `docker_socket_group`, `easy-build`, `egress_policy`, `fs_usage`, `home_links`, `ingress_policy`, `k8s-internal-container-registry`, `kerberos_client`, `maas-controller`, `miniforge`, `mofed`, `move-home-dirs`, `nat_gateway`, `netapp-trident`, `netplan`, `nfs`, `nfs-client-provisioner`, `nfsd_usage`, `nginx-docker-registry-cache`, `nginx-docker-registry-cache-client`, `node_recovery`, `nvidia-dgx`, `nvidia-dgx-firmware`, `nvidia-gpu-operator`, `nvidia-k8s-gpu-device-plugin`, `nvidia-k8s-gpu-feature-discovery`, `nvidia-mig-manager`, `nvidia_cuda`, `nvidia_hpc_sdk`, `openhpc_software`, `openmpi`, `os_updates`, `package_mirror`, `pcie_acs`, `prometheus-slurm-exporter`, `raid_metrics`, `raid_policy`, `rolling_updates`, `runai`, `shared_data_watch`, `shared_space`, `standalone-container-registry`, `tigervnc` | `nis_client`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nis_server`: Red Hat ended NIS with RHEL 8, and no repository has its packages; accounts come from LDAP; `nvidia-network-operator`: NVIDIA supports it on Red Hat Enterprise Linux and names no Rocky Linux |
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

A role that can never be ported to a platform, because what it installs is not made for
it, is in `not_offered` instead, with the reason. The check below stops a play for it as
for a pending one and says that reason; no scenario of it runs there.

## What a deploy does on a platform

Every managed role depends first on `roles/platforms`, with `platforms_role` set to its
own name. Before the role, or anything it depends on, changes a host, the check reads
the host's distribution and stops the play when the host runs none of the platforms or
the role is still pending on its platform. It holds for a role the play lists and for one
a task includes, whole or a part of it. A host is judged once in a run, for the first such
role: the roles after it read what was found, and only one still pending on the platform
is judged again. The controller (localhost outside the inventory) is no target.

A component whose role is pending on a host's platform never ran there, so it has
nothing there to remove: where the host should not have it, the component map
(`roles/deploy_defaults`) keeps it rather than removing it, and the check lets the
role's play pass, since the role has nothing to do. Where the host should have it, it
stays present, and the check stops the play. A deploy therefore runs on a platform
before every role is ported to it, and stops only at a component the host needs.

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
3. Take the role off the platform's `pending` list in your working tree: until then the
   check above stops its scenarios too, and `molecule.py` does not list them.
4. Run them on the platform (`scripts/deepops/molecule.py test ROLE@PLATFORM`), and commit
   the shorter list only when they pass.

## Retired

Ubuntu 22.04 and EL 8 are no longer platforms: their tables, task files and branches
were removed. A host still on one is refused by the check above.
