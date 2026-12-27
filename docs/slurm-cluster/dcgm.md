# DCGM

Installing NVIDIA Datacenter GPU Manager

- [DCGM](#dcgm)
  - [Introduction](#introduction)
  - [Profiling a program](#profiling-a-program)

## Introduction

[NVIDIA Datacenter GPU Manager](https://developer.nvidia.com/dcgm) is a suite of tools for managing and monitoring NVIDIA GPUs in cluster environments. It includes active health monitoring, comprehensive diagnostics, system alerts and governance policies including power and clock management. It can be used standalone by system administrators and easily integrates into cluster management, resource scheduling and monitoring products from NVIDIA partners.

DCGM is included by default on NVIDIA DGX. On other systems the [`nvidia_dcgm`](../../roles/nvidia_dcgm) role installs DCGM 4 from NVIDIA's package repositories, built for the CUDA major version of the driver branch (`datacenter-gpu-manager-4-cuda13` for a 580 or newer driver, `-cuda12` for 525 to 575, and `-cuda12` for Maxwell, Pascal and Volta GPUs on any driver, as NVIDIA's guide says; the role reads the GPUs' compute capability), and removes the 3.x series, which stops on a CUDA 13 driver with "Detected unsupported Cuda version". There is nothing to download by hand:

- run the [nvidia-dcgm](../../playbooks/nvidia-software/nvidia-dcgm.yml) playbook directly, or
- leave `install_dcgm: true` (the example configuration's default) and `slurm-cluster.yml` runs it on the compute nodes.

## Profiling a program

Nsight Compute, Nsight Systems' GPU metrics and CUPTI read the GPU's hardware counters, and
two things stand in an ordinary user's way.

**Permission.** The driver keeps the counters to administrators
(`ERR_NVGPUCTRPERM`), so that no program can infer from them what another one on the same
GPU computes. `nvidia_driver_profiling_counters: true` ([`nvidia_driver`](../../roles/nvidia_driver))
opens them to every user of the host, for the GPUs they can open. Off by default. Before
you turn it on: each job must hold whole GPUs, since whoever shares one could watch the
other by its counters (NVIDIA grants them for the host, never for one GPU); and a profiler
still meets the exporter, below. The switch has not been tried on a GPU host yet.

**The exporter.** "Due to current hardware limitations, collection of profiling metrics
with DCGM will conflict with usage of other developer tools from NVIDIA such as Nsight
Systems or Nsight Compute" ([DCGM's guide](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)).
[`nvidia-dcgm-exporter`](../../roles/nvidia-dcgm-exporter) reads such fields all the time: the
dashboards and the alerts rest on them. NVIDIA's way out,
`dcgmi profile --pause`, speaks to the node's host engine; the exporter runs an engine of its
own inside its container, which `dcgmi` cannot reach, and a pause is for the whole node,
never for one job's GPUs. So counters are read on a node set aside for it: an administrator
drains or reserves the node, stops the exporter
(`systemctl stop docker.dcgm-exporter.service`), and starts it again afterwards. Until then
the node's GPUs have no figures.
