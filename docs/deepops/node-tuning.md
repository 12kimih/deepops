# Node tuning: what makes GPU nodes faster, measured

Firmware, kernel and environment settings of PCIe GPU servers (no NVLink), each with what it
did when changed alone, and where this repository sets it. Measured with
[`scripts/benchmark/node`](../../scripts/benchmark/node/README.md) on two-socket Intel servers
with eight PCIe 5 GPUs, two behind each PCIe switch, four a socket: *A* 5th-generation Xeon,
2 x 48 cores, *B* Xeon 6 with P-cores, 2 x 72 cores. Another machine may answer otherwise:
measure it before relying on a row, above all one with NVLink or InfiniBand.

## What matters

| Setting | Effect measured | Set by |
|---|---|---|
| PCIe ACS **off** on every bridge | With it on, all-reduce over 2, 4, 8 GPUs falls from 39, 26, 25 GB/s to 5.4, 7.0, 7.2 (*A*); serving a model over 8 GPUs from 9.9 to 3.0 requests/s; training on 2 GPUs from 5.9 to 1.1 steps/s | firmware (ACS Control: Disabled) **and** `roles/pcie_acs` |
| IOMMU translation **off**: `intel_iommu=off`, or `iommu=pt` with ACS cleared after boot | Translating: as slow as ACS on. `pt` equals `off` within 1 % once ACS is off | the kernel command line |
| `NCCL_P2P_LEVEL=PHB` in jobs | All-reduce over 4 GPUs 26 to 41 GB/s, over 8 25 to 31; training 3.25 to 4.79 steps/s on 4 GPUs, 2.76 to 3.52 on 8 | the site's `user_environment` |
| `GLIBC_TUNABLES=glibc.malloc.hugetlb=1` in jobs | A data loader over JPEG files: 9800 to 13400 images/s (*A*), 4600 to 11300 (*B*) | `roles/user_environment_defaults` |
| Direct I/O on the loop device below a job's `/tmp` | First read 0.94 to 1.79 GB/s, 4 KiB random reads 4100 to 16200 a second | `roles/job_scratch` |
| Latency Optimized Mode **on** (Xeon 6 only) | A GPU starts 18 % sooner, 35 % sooner after an idle gap; one stream served 3.6 % faster; 20 to 30 W more at idle | firmware |

### ACS and the IOMMU

ACS makes a PCIe switch send what one GPU writes to another up to the processor and back. The
IOMMU does the same by translating. Three things turn ACS on, and one setting does not undo
the others:

- **The firmware.** With "ACS Control: Disabled" server *B* still booted with it on at 45 ports.
- **The kernel**, whenever an IOMMU is on, `iommu=pt` included (`pci_request_acs()`): 42 ports
  against the 20 the firmware had left on server *A*. This is why `pt` is often found slower
  than `off`: with ACS cleared afterwards they are equal, with ACS on both are slow.
- Nothing afterwards: `roles/pcie_acs` clears it at each boot, and the node health check drains
  a node where it is on.

Leave VT-d itself **enabled** in the firmware: above 255 logical CPUs the kernel needs its
interrupt remapping, which works with `intel_iommu=off`.

### NCCL between two switches of one socket

NCCL uses peer-to-peer copies up to `PXB`, GPUs behind the same switches, and host memory for
the rest ([paths.cc](https://github.com/NVIDIA/nccl/blob/master/src/graph/paths.cc): "By default
don't use P2P across CPU Host Bridges"; the reason given is that host memory
[is faster](https://github.com/NVIDIA/nccl/issues/896)). On these servers it is not: two GPUs of
one socket copy at 55 GB/s whichever switch they are behind, host memory gives 25. `PHB` allows
the pairs of one socket and keeps host memory across sockets. `SYS` allows those too and was
slower over 8 GPUs on *A* (23 GB/s): a ring crosses the socket link in both directions.
Google Cloud names `PHB` for its machines of
[2 and 4 GPUs of this kind](https://docs.cloud.google.com/compute/docs/accelerator-optimized-machines).

Measure before setting it, with ACS and the IOMMU off (peer-to-peer copies through a host
bridge can hang otherwise), and look at the way each pair takes:

```bash
BENCH_NCCL="X=default;NCCL_P2P_LEVEL=PHB;NCCL_P2P_LEVEL=SYS" sbatch ... bench.sbatch nccl
```

```yaml
user_environment:
  NCCL_P2P_LEVEL: {job: PHB}
```

## What made no difference

Within 2 %, on the same programs; leave them at their defaults.

| Setting | Tried |
|---|---|
| Largest PCIe read request | 512 and 4096 bytes |
| `kernel.numa_balancing` | 0 and 1 |
| Idle states C6, C1E off | A GPU starts sooner after a pause (*B* 181 to 14 us), busy cores lose turbo (8.9 to 9.7 us back to back), serving and training the same |
| Energy bias (EPB) 0 against the kernel's 6 | *A* |
| Hardware P-states, native mode | *A* |
| LLC prefetch, adaptive page policy, relaxed ordering | *A*, all together |
| Sub-NUMA clustering | Memory latency 143 and 142 ns; Slurm refuses the node (its GPUs' cores no longer match the sockets) |
| Transparent huge pages `always`, huge `/dev/shm` | Nothing, and `always` takes the malloc gain above away |
| `NCCL_MIN_NCHANNELS`, `NCCL_BUFFSIZE` | 4 and 8 channels, 16 MiB |
| NFS read-ahead | 128 KiB to 15 MiB on a 10 GbE link the reads already fill |

## A choice, not a gain: Hyper-Threading

Two threads a core against one, all cores busy: decompression +35 %, hashing +30 %, sorting
+15 %, tokenizing +12 %, JSON -2 %, pure Python -8 %, a JPEG data loader -7 to -19 %; serving
the same. Vendors disagree for the same reason. With it on, give jobs whole cores
(`roles/slurm` does so by itself on nodes with two threads a core).

## Memory

A socket reaches its memory bandwidth only with a DIMM in every channel. A server with 4 of 8
or 12 channels filled has half or a third of it, and no setting brings it back.
