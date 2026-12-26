# DGX Software Stack Role

The `nvidia-dgx` role installs NVIDIA DGX platform software on supported DGX
systems after a base operating system has been installed.

This role is intended for DGX hardware only. It checks the system product name
and stops on non-DGX systems.

## Supported Paths

The role has two implementation paths:

| Base OS | DGX software path | Notes |
| ------- | ----------------- | ----- |
| Ubuntu 24.04 | DGX OS 7 software stack | Uses the official DGX OS 7 repository archive and unified `nvidia-system-*` packages. |
| Red Hat Enterprise Linux 9 / Rocky Linux 9 | DGX Software for RHEL 9 | Uses the official NVIDIA repository setup RPM and DGX configuration groups. |

NVIDIA publishes a stack of its own for two more platforms, which the role does not
install yet: DGX OS 8 for Ubuntu 26.04
([guide](https://docs.nvidia.com/baseos/dgx-os-8-user-guide/8.1.1/deploying-ubuntu-and-the-base-os-software))
and BaseOS 8 for Red Hat Enterprise Linux 10 and Rocky Linux 10
([guide](https://docs.nvidia.com/dgx/dgx-el10-user-guide/installing_dgx_software.html)).
The role stops there; it never installs another release's stack.

The DGX OS 4 to 6 (Ubuntu 18.04 to 22.04) and RHEL 7 and 8 paths have been removed
([Platforms](platforms.md)); the role stops on any release its tables do not name. The
Red Hat path is not yet ported to Rocky Linux ([Platforms](platforms.md)).

## Official References

- [Customizing Ubuntu Installation with DGX Software](https://docs.nvidia.com/dgx/dgx-os-7-user-guide/installing_on_ubuntu.html)
- [DGX Software for Red Hat Enterprise Linux 9 User Guide](https://docs.nvidia.com/dgx/dgx-el9-user-guide/index.html)

## Red Hat Enterprise Linux 9

The role follows the official Red Hat DGX software guides:

1. Optionally enable the required Red Hat subscription repositories on RHEL.
   This is skipped automatically on Rocky Linux.
2. Install the NVIDIA DGX repository setup RPM for EL9.
3. Install the DGX configuration group for the detected DGX platform.
4. Optionally install the NVIDIA driver module and support packages.
5. Optionally install the NVIDIA Container Runtime group.

The driver stream is the DGX driver branch, `nvidia_dgx_driver_branch` (`580`,
roles/nvidia_versions), which the DGX OS 7 path installs too and which DCGM and the
CUDA toolkit on a DGX follow (`datacenter-gpu-manager-4-cuda13` and
`cuda-toolkit-13-0` for R580, never the newer CUDA of `nvidia_driver_branch`); NVSwitch
systems install the open-kernel-module stream by default. Change the branch there when
a validated DGX release note calls for another stream; `dgx_redhat_driver_branch` only
adds `-dkms` for the DKMS stream, and another branch there is refused:

```bash
-e dgx_redhat_driver_branch=580-dkms
```

RHEL subscription repository management is enabled by default only when
`ansible_distribution == 'RedHat'`. Disable it if subscriptions are managed
outside DeepOps:

```bash
-e '{"dgx_redhat_manage_subscription_repos": false}'
```


## Ubuntu 24.04 / DGX OS 7

The role follows the DGX OS 7 guide:

1. Install the architecture-specific DGX OS 7 repository archive from
   `https://repo.download.nvidia.com/baseos/ubuntu/noble/`.
2. Install the unified DGX OS 7 metapackages: `nvidia-system-core`,
   `nvidia-system-utils`, and `nvidia-system-extra`.
3. Install `nvidia-system-station` for DGX Station and DGX Spark systems.
4. Install kernel tools and `nvidia-peermem-loader`.
5. Optionally install the open GPU kernel module driver packages of the DGX driver
   branch (`nvidia_dgx_driver_branch`, Release 580), including Fabric Manager,
   NVLSM/NVSDM, or IMEX packages for the DGX platform that requires them.
6. DCGM (`datacenter-gpu-manager-4-cuda13` and the `nvidia-dcgm` service) comes from
   roles/nvidia_dcgm, which `playbooks/nvidia-dgx/nvidia-dgx.yml` runs after the DGX
   role through `playbooks/nvidia-software/nvidia-dcgm.yml`, on every host it runs on
   whatever the cluster map says (`install_dcgm: false` leaves DCGM out).

## Upgrading DGX systems

The role installs the DGX software; it does not upgrade every package. Upgrade with
the rolling maintenance playbook, which drains each node, finishes an interrupted
dpkg, upgrades, reboots with the shared filesystems detached and checks the node
before it takes jobs again:

```bash
ansible-playbook -K playbooks/utilities/apt-upgrade.yml -e hostlist=<dgx group>
```

On Red Hat, add `-e maintenance_dnf_nobest=true` for the guide's `dnf update --nobest`.
The old switches (`dgx_os6_upgrade_packages`, `dgx_os7_upgrade_packages`,
`dgx_redhat_upgrade_packages`, `dgx_full_upgrade`) are refused with this pointer.

## Validation

Full validation requires real DGX hardware and access to NVIDIA/OS package
repositories. At minimum, run syntax validation before opening a PR:

```bash
ansible-playbook --syntax-check playbooks/nvidia-dgx/nvidia-dgx.yml
```

On hardware, validate the role with the target OS and DGX model, reboot if the
driver was installed, then verify:

```bash
nvidia-smi
sudo docker run --gpus=all --rm "$IMAGE" nvidia-smi   # IMAGE: ngc_ready_cuda_container (docs/deepops/versions.md)
```

Use the RHEL UBI CUDA image from the official guide when validating the RHEL
path.
