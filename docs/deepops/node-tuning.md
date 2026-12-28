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
| IOMMU translation **off**: `intel_iommu=off` | Translating: as slow as ACS on. `iommu=pt` with ACS cleared after boot: copies between GPUs and training equal to `off` within 1 %, a model served over 8 GPUs 4 % (*A*) and 6 % (*B*) slower | the kernel command line |
| `NCCL_P2P_LEVEL=PHB` in jobs | Training on 4 GPUs 3.26 to 4.80 steps/s (*A*), 3.86 to 4.81 (*B*), on 8 2.76 to 3.53 and 2.68 to 2.98; a model served over 8 GPUs 9.45 to 11.31 requests/s and 8.70 to 9.46 | the site's `user_environment` |
| `NCCL_MIN_CTAS=8` beside it | *B* over 8 GPUs: training 2.98 to 3.65 steps/s, serving 9.46 to 11.55 requests/s; over 4, 4.81 to 4.91. *A*: over 8 GPUs 1 % slower | the same, on such servers alone |
| `GLIBC_TUNABLES=glibc.malloc.hugetlb=1` in jobs | A data loader over JPEG files: 9800 to 13400 images/s (*A*), 4600 to 11300 (*B*) | `roles/user_environment_defaults` |
| Direct I/O on the loop device below a job's `/tmp` | First read 0.94 to 1.79 GB/s, 4 KiB random reads 4100 to 16200 a second | `roles/job_scratch` |
| Latency Optimized Mode **on** (Xeon 6 only) | A GPU starts 18 % sooner, 35 % sooner after an idle gap; one stream served 3.6 % faster; 20 to 30 W more at idle | firmware |

### ACS and the IOMMU

ACS makes a PCIe switch send what one GPU writes to another up to the processor and back. The
IOMMU does the same by translating. Three things turn ACS on, and one setting does not undo
the others:

- **The firmware.** With "ACS Control: Disabled" server *B* still booted with it on at 45 ports.
- **The kernel**, whenever an IOMMU is on, `iommu=pt` included (`pci_request_acs()`): 42 ports
  against the 20 the firmware had left on server *A*. This is most of why `pt` is found slower
  than `off`: with ACS on both are slow, with it cleared the GPUs copy to each other alike. What
  remains is the serving row above: 9.49 requests/s in one run against 9.80 to 9.90 in six (*A*),
  8.66 against 9.20 to 9.23 in three (*B*).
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
`NCCL_MIN_CTAS` ([the least number of channels](https://docs.nvidia.com/deeplearning/nccl/user-guide/docs/env.html),
`NCCL_MIN_NCHANNELS` before 2.17) helps where NCCL opens too few by itself: over 8 GPUs of *B*
all-reduce goes from 26 to 32 GB/s with 4 or 8, and no further with 12 or 16.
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

### Small files over NFS

A server that answers `sync` commits each new entry while it holds the directory, so files made
in one directory are made one after another, by however many processes. Sixteen writers, 8 KiB
files, two runs each:

| Server | one directory | a directory each |
|---|---|---|
| NVMe RAID 5 | 470 to 520 files/s | 2,700 to 2,900 files/s |
| HDD RAID 5, write-through | 110 to 130 files/s | 280 to 300 files/s |

A program that writes many files does best with a directory for each worker, or one archive.

`mkfs.xfs` takes the array's chunk, up to 256 KiB, for the stripe unit of the log, and pads
every log write to it (`xfs_info`, `log ... sunit=`). On test images on the same NVMe array a
unit of 4 KiB made synced files 1.3 to 1.4 times as fast from one thread, 1.5 to 1.7 times
where the entry is committed with the directory held, and 0.7 to 0.8 times from sixteen
independent threads. It is a choice for a new filesystem, not a reason to change one in use.

### NFS connections

One client on 10 GbE, two runs each (4 KiB random reads 64 deep; opening and reading small
files from 16 threads):

| `nconnect` | random reads/s | small files/s | streaming |
|---|---|---|---|
| 1 | 58,000 to 61,000 | 8,600 to 9,900 | the link's rate |
| 4 | 87,000 to 89,000 | 9,100 to 10,100 | the link's rate |
| 8 | 38,000 (streams slower too) and 103,000 | 13,300 to 14,300 | 706 MB/s, then the link's rate |
| 16 | 111,000 to 113,000 | 11,700 to 14,200 | the link's rate |

The slow run with 8 did not repeat; others were using the server. Making files stays at 440 to 560 a second with any number: it waits for the server's commits.

### The GPU's power limit

One GPU of *A* serving a 4B model, two runs each: 14.57 requests/s at 450 W, 13.95 at 400 (-4 %),
13.18 at 350 (-10 %), 11.65 at 300 (-20 %). `roles/power_policy` puts the site's limit back
every 15 minutes, so a comparison has to fit between two of its runs.

## What made no difference

Within 2 %, on the same programs; leave them at their defaults.

| Setting | Tried |
|---|---|
| Largest PCIe read request | 512 and 4096 bytes |
| `kernel.numa_balancing` | 0 and 1 |
| Idle states C6, C1E off | A GPU starts sooner after a pause (*B* 181 to 14 us), busy cores lose turbo (8.9 to 9.7 us back to back), serving and training the same |
| Energy bias (EPB) 0 against the kernel's 6 | *A* and *B*, twice each |
| UPI link power saving (L0p, L1) off, the third UPI link on | *A*, together |
| KTI prefetch and Stale AtoS on, LLC dead line allocation off | *A*, together: a data loader 2.5 % slower; *B*, with XPT prefetch and the workload profile "HPC" |
| Hardware P-states, native mode | *A* |
| LLC prefetch, adaptive page policy, relaxed ordering | *A*, all together |
| Sub-NUMA clustering | Memory latency 143 and 142 ns; Slurm refuses the node (its GPUs' cores no longer match the sockets) |
| Transparent huge pages `always`, huge `/dev/shm` | Nothing, and `always` takes the malloc gain above away |
| `NCCL_BUFFSIZE` | 16 MiB |
| NFS read-ahead | 128 KiB to 15 MiB on a 10 GbE link the reads already fill |
| `init_on_alloc=0` | *A* loads images 6 % faster, *B* 8 % slower, one run each; serving and training the same |
| `mitigations=off` | *B*: loading images, training and starting GPU work the same |
| `ethtool -C ... rx-usecs`, `ethtool -G ... rx` | 0, 10, 62 and adaptive; rings of 512 and 4096: the same NFS figures on an Intel X710 |

## A choice, not a gain: Hyper-Threading

Two threads a core against one, all cores busy: decompression +35 %, hashing +30 %, sorting
+15 %, tokenizing +12 %, JSON -2 %, pure Python -8 %, a JPEG data loader -7 to -19 %; serving
the same. Vendors disagree for the same reason. With it on, give jobs whole cores
(`roles/slurm` does so by itself on nodes with two threads a core).

## Memory

A socket reaches its memory bandwidth only with a DIMM in every channel. A server with 4 of 8
or 12 channels filled has half or a third of it, and no setting brings it back.
