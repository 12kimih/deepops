---
name: diagnose-driver-install
description: Diagnose NVIDIA driver installation failures on DeepOps-managed nodes (nvidia-smi errors, "No devices were found", DKMS build failures, or GPU pods crash-looping). Use before reinstalling anything.
---

# Diagnose an NVIDIA driver install

Work through these in order; most "driver failures" are one of the first
three and need no reinstall.

## 1. Are you being fooled by GPU hiding?

On DeepOps **Slurm** nodes, GPUs are hidden from ordinary SSH sessions by
design. Bare `nvidia-smi` over SSH reporting `No devices were found` on an
otherwise healthy node is expected.

```bash
python3 scripts/validation/validate_slurm.py --json   # on a cluster node: a GPU batch job
```

`gpu_job_ok: true` means a job sees its GPUs: the driver is fine. Stop here. By hand it is
a batch job (`sbatch --wait --gres=gpu:<type>:<count> --wrap nvidia-smi`): a site may
refuse interactive ones, and a GPU count its nodes do not give.

## 2. Is the hardware visible at all?

```bash
lspci | grep -i nvidia
```

No output → not a driver problem. The GPU is absent, unseated, or bound by
VFIO passthrough or platform firmware; escalate to hardware support before
touching software.

## 3. Open vs proprietary kernel modules

`nvidia-smi: No devices were found` immediately after a clean install is the
classic symptom of the wrong module flavor for the GPU generation:

- Turing and newer (T4, A100, H100, RTX PRO Blackwell): open kernel modules
  supported; the DeepOps default `nvidia_driver_kernel_modules: open` is correct.
- Volta and older (V100, P100, GTX 10xx): open modules are **not** supported,
  and no branch after 580 supports these GPUs at all (the default R620 ships
  open modules only; the role refuses it on such a host). Set
  `nvidia_driver_branch: "580"` and `nvidia_driver_kernel_modules: proprietary`
  in the host's or its group's variables under `config/` and rerun the driver play.

Check what is loaded: `modinfo nvidia | grep -i license` (open modules say
MIT/GPL, proprietary says NVIDIA).

## 4. Did the kernel module actually build and load?

```bash
dkms status                        # driver module state per kernel
dmesg | grep -iE 'nvidia|nvrm' | tail -20
lsmod | grep nvidia
```

- On Ubuntu with the default `nvidia_driver_install_method: ubuntu_repo`
  nothing is compiled: Canonical's signed, precompiled
  `linux-modules-nvidia-<branch>-server-open-<flavour>` package carries the
  module. Check it matches the running kernel
  (`dpkg -l 'linux-modules-nvidia-*' | grep "$(uname -r)"`); a missing one
  means a kernel the driver's modules do not cover yet: kernels change only
  in `playbooks/utilities/package-upgrade.yml`, which brings their modules.
- With `nvidia_repo` (and on Rocky Linux), DKMS builds the module: an error for
  the running kernel → usually missing headers (`linux-headers-$(uname -r)`;
  on Rocky `kernel-devel-matched-$(uname -r)`, which the role installs) or a
  kernel updated after the driver install (`dkms status -m nvidia`). Install
  headers or reboot into the matching kernel, then rerun the driver play.
- Module loaded but `nvidia-smi` fails → check `dmesg` for RmInitAdapter or
  fallen-off-the-bus errors; these are hardware/firmware territory.

## 5. Rerun the play, don't hand-fix

After correcting configuration, converge with the playbook rather than
manual package surgery, then validate:

```bash
ansible-playbook -l <host> playbooks/nvidia-software/nvidia-driver.yml
python3 scripts/validation/validate_slurm.py --json    # or validate_k8s.py
```

Reruns are idempotent; a healthy converged rerun reports `changed=0`.

## Kubernetes-specific notes

GPU Operator crash-looping driver pods: `kubectl logs -n <gpu-operator
namespace> <driver-pod>` usually names the same root causes: missing
headers, wrong module flavor, or a node reboot needed. Fix via the operator
values or node state, not by installing drivers by hand on the host (the
operator owns the driver on Kubernetes nodes unless DeepOps was configured
for host drivers).
