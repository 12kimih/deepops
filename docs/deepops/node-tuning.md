# Node tuning: what makes GPU nodes faster, measured

Firmware, kernel and environment settings of GPU servers, each with what it did when changed,
and where this repository sets it. The tables are of PCIe GPUs without NVLink; a server with
NVLink and InfiniBand answers otherwise and has [its own section](#a-server-with-nvlink-and-infiniband).
Measured with
[`scripts/benchmark/node`](../../scripts/benchmark/node/README.md) on two-socket Intel servers
with eight PCIe 5 GPUs, two behind each PCIe switch, four a socket: *A* 5th-generation Xeon,
2 x 48 cores, *B* Xeon 6 with P-cores, 2 x 72 cores. Another machine may answer otherwise:
measure it before relying on a row.

## What matters

| Setting | Effect measured | Set by |
|---|---|---|
| PCIe ACS **off** on every bridge | With it on, all-reduce over 2, 4, 8 GPUs falls from 39, 26, 25 GB/s to 5.4, 7.0, 7.2 (*A*); serving a model over 8 GPUs from 9.9 to 3.0 requests/s; training on 2 GPUs from 5.9 to 1.1 steps/s | firmware (ACS Control: Disabled) **and** `roles/pcie_acs` |
| IOMMU translation **off**: `intel_iommu=off` (Ubuntu's kernel turns it on by itself, `CONFIG_INTEL_IOMMU_DEFAULT_ON`; Red Hat's 9 does not) | Translating: as slow as ACS on. `iommu=pt` with ACS cleared after boot: copies between GPUs and training equal to `off` within 1 %, a model served over 8 GPUs 4 % (*A*) and 6 % (*B*) slower | `roles/pcie_acs` (`pcie_acs_iommu`), on the kernel command line |
| `NCCL_P2P_LEVEL=PHB` with `NCCL_MIN_CTAS=8` in jobs | Training on 4 GPUs 20 to 50 % faster, on 8 GPUs 9 to 36 %; serving over 4 GPUs 14 to 33 %, over 8 GPUs 4 to 33 % ([table](#nccl-between-two-switches-of-one-socket)) | the channels `roles/user_environment_defaults`; `PHB` the site's `user_environment`, where GPUs reach each other by PCIe alone |
| `GLIBC_TUNABLES=glibc.malloc.hugetlb=1` in jobs | A data loader over JPEG files: 9800 to 13400 images/s (*A*), 4600 to 11300 (*B*) | `roles/user_environment_defaults` |
| Direct I/O on the loop device below a job's `/tmp` | First read 0.94 to 1.79 GB/s, 4 KiB random reads 4100 to 16200 a second | `roles/job_scratch` |
| Latency Optimized Mode **on** (Xeon 6 only) | A GPU starts 18 % sooner, 35 % sooner after an idle gap; one stream served 3.6 % faster; 20 to 30 W more at idle | firmware |

### The firmware: the maker's defaults but for two settings

Everything not named here was measured without gain (below) or never argued for, and stays as
shipped (F3, "Optimized Defaults", on two Supermicro boards; a server that was tuned by hand is
best brought back to that first):

| Setting | Default | Keep | Why |
|---|---|---|---|
| Sub-NUMA clustering (SNC) | Auto | **Disabled** | [below](#one-numa-node-a-socket-snc-off) |
| Latency Optimized Mode (Xeon 6) | Disabled | **Enabled** | the row above |
| Hyper-Threading | Enabled | Enabled | [a choice](#a-choice-not-a-gain-hyper-threading) |
| Resizable BAR | Disabled | Disabled | A data centre GPU shows its whole memory in BAR1 either way (`nvidia-smi -q -d MEMORY`); on and off, training on 4 and 8 GPUs and serving over 8 within 1 % (Hyper-Threading changed with it). Turn it on for a card whose BAR1 is 256 MiB and can grow |
| ACS Control, ASPM | Disabled | Disabled | [ACS](#acs-and-the-iommu); a sleeping link wakes late |
| VT-d | Enabled | Enabled | off in the kernel instead, for its interrupt remapping |
| C6, C1E | Auto or enabled | the same | Idle cores asleep leave busy ones more turbo |
| Turbo | Enabled | Enabled | A job's cores held at the base clock (2.3 of 4.0 GHz, *A*): starting GPU work 7.2 to 11.1 us, a data loader 2160 to 1350 images/s, a small model served 1 % slower |
| Patrol scrub, ADDDC | Enabled | Enabled | Memory errors are found and mended |
| Restore on AC Power Loss | Last State | Last State | The server comes back by itself after a power cut |

A setting changed and put back may have moved another: compare every value with a dump from
before, not the one changed.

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

### One NUMA node a socket (SNC off)

Sub-NUMA clustering (SNC) splits a socket's cores, cache and memory channels into clusters.
Memory of its own cluster is a little nearer to a core, and every GPU still hangs on one
cluster: on server *A* all four GPUs of a socket on the first, with half of the channels. The
same programs on two servers *A*, Hyper-Threading on, twice each:

| | SNC off | two clusters |
|---|---|---|
| Serving a 14B model over 8 GPUs | 11.27 requests/s | 9.6 (-15 %) |
| ... over the 4 GPUs of a socket; a 0.6B model on each GPU | 12.0; 245 | the same |
| Training a 1B model on 8 GPUs | 3.53 steps/s | 2.82 (-20 %) |
| All-reduce, 1 GiB, 8 GPUs | 31.2 GB/s | 22.5 (-28 %) |
| ... over 4 GPUs | 41.5 GB/s | the same |
| Host memory to all GPUs at once | 222 GB/s | 150 (-32 %) |
| All GPUs to host memory at once | 210 GB/s | 126 (-40 %) |
| Both ways at once | 127 GB/s | 63 (-50 %) |
| Memory bandwidth of the cores | 239 GB/s | 245 (+2 %) |
| Memory latency | 144 ns | 144 ns |

Slurm refuses such a node besides: its GPUs' cores no longer match the sockets. Pin it to
**Disabled**: a board's default is `Auto`, which leaves the choice to the processor, and some
Xeon 6 choose clusters. Server *B* showed one node a socket even with SNC enabled, probably
because 4 of 12 channels are filled; look again after memory was added.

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
all-reduce goes from 26 to 32 GB/s with 4 or 8, and no further with 12 or 16. *A4* is server
*A* with eight PCIe 4 GPUs. Each figure twice, the two runs within 1 %:

| | default | `PHB` | `PHB`, 8 channels | `SYS`, 8 channels |
|---|---|---|---|---|
| *A*, training on 4 GPUs, steps/s | 3.26 | 4.79 | 4.90 | 4.90 |
| *A*, on 8 | 2.76 | 3.52 | 3.47 | 2.69 |
| *A*, serving over 4, requests/s | 9.13 | 12.02 | 12.14 | 12.14 |
| *A*, over 8 | 9.48 | 11.27 | 11.14 | 9.07 |
| *A*, training on 4, two on each socket | 3.26 | 3.26 | 3.27 | 2.93 |
| *A4*, training on 4 | 2.14 | 2.56 | 2.58 | 2.58 |
| *A4*, on 8 | 1.95 | 1.97 | 2.12 | 2.15 |
| *A4*, serving over 4 | 5.78 | 6.65 | 6.59 | 6.59 |
| *A4*, over 8 | 6.31 | 6.46 | 6.54 | 6.80 |
| *A4*, training on 4, two on each socket | 1.87 | 1.87 | 1.89 | 1.99 |
| *B*, training on 4 | 3.86 | 4.80 | 4.91 | 4.91 |
| *B*, on 8 | 2.68 | 2.98 | 3.65 | 3.37 |
| *B*, serving over 4 | 10.33 | 12.10 | 12.20 | 12.20 |
| *B*, over 8 | 8.72 | 9.46 | 11.56 | 11.16 |

`PHB` with 8 channels is the best or within 2 % of it on *A* and *B*, and on *A4* over the GPUs
of one socket. Across the sockets of *A4* `SYS` is 4 to 9 % faster, as the link between them
keeps up with PCIe 4; with PCIe 5 it does not, and `SYS` costs up to 23 %. So one setting serves
all, and gives away little where the GPUs are older.
Google Cloud names `PHB` for its machines of
[2 and 4 GPUs of this kind](https://docs.cloud.google.com/compute/docs/accelerator-optimized-machines).

Measure before setting it, with ACS and the IOMMU off (peer-to-peer copies through a host
bridge can hang otherwise), and look at the way each pair takes:

```bash
BENCH_NCCL="X=default;NCCL_P2P_LEVEL=PHB;NCCL_P2P_LEVEL=SYS" sbatch ... bench.sbatch nccl
```

```yaml
user_environment:
  NCCL_P2P_LEVEL: {job: PHB}   # NCCL_MIN_CTAS 8 is there already, for every cluster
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

The slow run with 8 did not repeat; others were using the server. `rsize` and `wsize` of 64 KiB, 256 KiB
and 1 MiB give the same (16 connections, two runs each: reads of 950 to 1000 MiB/s, writes of 530 to
650, 107,000 to 114,000 random reads/s, but for one run each where others filled the link). Making files stays at 440 to 560 a second with any number: it waits for the server's commits.

### A read cache on the node (FS-Cache)

The kernel can keep what a node read over NFS on its own NVMe (`cachefilesd`, mount option
`fsc`), which `roles/nfs_cache` sets up where a site names a mount ([Slurm
NFS](../slurm-cluster/slurm-nfs.md#a-read-cache-on-the-node)). Reads alone, on one node (Ubuntu 6.8.0-163, NFS 4.2 with
`nconnect=16` over 10 GbE, a server of hard disks), 16 GB in 4 files and 20,000 files of
100 KB, the node's own page cache dropped before each pass:

| Read | from the server's disks | from the server's memory | from the node's cache |
|---|---|---|---|
| 4 files at once | 1036 MB/s | 1030 MB/s | 1705 MB/s |
| 1 file | 519 MB/s | 964 MB/s | 1680 MB/s |
| random | 122 MB/s | 1171 MB/s | 1750 MB/s |
| small files | 1374 a second | 9770 a second | 13138 a second |

The first pass, which fills the cache, was as fast as without it; the later ones took nothing
from the server. The checksums were right, and a file changed on the server was read new. It
is as fast as a copy in the job's `/tmp`, with nothing for the job to do, and lasts past the
job.

Jobs of one GPU, on three servers, from the server's disks without a cache and then the second
job on the node with one (one run each): ResNet-50 trained from 24,000 JPEG files, windows
drawn at random from a 6 GB file of tokens, a 29 GB model loaded onto the GPU.

| Work | *A*, 96 GB GPU | *A*, 48 GB GPU | *B*, 96 GB GPU |
|---|---|---|---|
| Images a second | 674 to 1893 | 612 to 978 | 701 to 1935 |
| Token batches a second | 1349 to 4395 | 940 to 2789 | 897 to 4390 |
| Loading the model, MB/s | 450 to 903 | 320 to 972 | 469 to 2115 |
| The GPU waits for images | 29 % to 7 % | 35 % to 4 % | 25 % to 7 % |

With the files in the server's memory the images came at 951, 953 and 1007 a second: small files
wait for the network's round trips, which only a cache on the node saves. The second job read
at most 4 MB from the server. The first job, which fills the cache, was between as fast as from
the server's memory and as slow as from its disks. Checkpoints are written to the server either
way, as fast as before.

Inside one job it helps from the second epoch on, where the data is larger than the job's
memory. 16 GB in random 1 MiB reads by 8 threads, a job of 10 GB of memory, the server holding it
all in its own:

| Epoch | without a cache | with one | with one too small for the data (8 GB) |
|---|---|---|---|
| first, which fills it | 1170 MB/s | 1101 MB/s | 1153 MB/s |
| second | 1752 MB/s, 10.7 GB from the server | 2664 MB/s, nothing from the server | 3222 MB/s, 4.5 GB from the server |
| third | 1751 MB/s, 10.7 GB | 2662 MB/s, nothing | 2591 MB/s, 7 GB |

A cache that is full slows nothing: it stops taking in and drops what was used least.

`cachefilesd` 0.10.10, the newest, aborts by a check of its own (`decant_cull_table`): it takes a
table entry for overwritten memory where bits 28 to 31 of its address are 6, which a sound heap
address is after about one start in 16 (seen in a core dump: all 306 entries sound, and
all in that range). The kernel then withdraws the cache: the jobs went on and read from
the server, and nothing but the speed told. The role builds it with that check mended: of 60
starts on a full cache none ended by itself, where the program as published did three times
in 60. Not measured: weeks of use; for kernels of the 6.12 line hangs are reported
([Red Hat 2331382](https://bugzilla.redhat.com/show_bug.cgi?id=2331382)), so try it on one node
first.

Two mounts of one export with the same options ask for the same cache: the second gets none.
It still shows `fsc` in `/proc/mounts`, and only the kernel's log says `NFS: Cache volume key
already in use`. `/proc/fs/fscache/stats` (`IO: rd= wr=`) tells whether a cache is used.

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
| Transparent huge pages `always`, huge `/dev/shm` | Nothing, and `always` takes the malloc gain above away |
| `NCCL_BUFFSIZE` | 16 MiB |
| NFS read-ahead | 128 KiB to 15 MiB on a 10 GbE link the reads already fill |
| `init_on_alloc=0` | *A* loads images 6 % faster, *B* 8 % slower, one run each; serving and training the same |
| `mitigations=off` | *B*: loading images, training and starting GPU work the same |
| `ethtool -C ... rx-usecs`, `ethtool -G ... rx` | 0, 10, 62 and adaptive; rings of 512 and 4096: the same NFS figures on an Intel X710 |

## A server with NVLink and InfiniBand

*C*: two sockets of 4th-generation Xeon (Platinum 8480+, 2 x 56 cores), eight H100 SXM joined by
NVLink, 200 Gb/s InfiniBand adapters behind the GPUs' PCIe switches. One GPU was left out of every
figure, so the runs are over one, four and seven. Medians; the number of runs is given.

### Idle state C6 open

The turbo of a few busy cores is the power the sleeping ones leave, and only C6 leaves it.
Where the firmware's performance profile does not offer C6, the kernel starts with it off, and a
busy core stays at the clock of all cores: 3.0 GHz instead of 3.8. `roles/power_policy` opens it
on the running host, without a visit to the firmware or a reboot; opened in the firmware it
measured the same.

| Work | C6 off (4 runs) | C6 on (6 runs) | |
|---|---|---|---|
| Training a model of small kernels on 4 GPUs, steps/s | 19.7 | 24.0 | +22 % |
| The same on 7 GPUs | 18.0 | 21.2 | +18 % |
| A loop in Python, million turns/s | 17.3 | 22.0 | +28 % |
| Hashing on 1 core, GB/s | 0.63 | 0.80 | +27 % |
| Hashing on 48 cores | 30.4 | 36.8 | +21 % |
| Hashing on 96 cores | 58.9 | 58.4 | the same |
| Starting a kernel on a GPU, us | 9.97 | 9.18 | 8 % sooner |
| The same after 1 ms of nothing, slowest 1 % | 15.4 | 15.7 | the same |
| Serving a 4B model, short requests, requests/s | 406 | 411 | +1.4 % (3 jobs each) |
| Serving a 120B model over 4 GPUs, first start in a job | 47.4 | 49.4 | +4 % (3 jobs each) |
| The same once it is warm | 53 to 63 | 56 to 63 | no difference to be seen |
| A model of 1B parameters trained, an 8B model served by one GPU | | | the same |

On a server of 3rd-generation Xeon without GPUs (2 x 28 cores) it is worth 3 % up to 8 busy cores
and nothing with all of them.

Work that waits for the GPU gains nothing, work that waits for the processor gains most. It is no
gain on *A* and *B*, whose firmware offers C6 already. NVIDIA found
[about 4 %](https://developer.nvidia.com/blog/nvidia-exemplar-cloud-lessons-for-unlocking-full-performance-on-ai-infrastructure/) of a training run the same way.

### Compare a server that is warm

The first start of a model in a job compiles its kernels (Triton, `torch.compile`): 12 s that
count as throughput in a short benchmark, 47 requests/s where the warm server gives 63. Later
runs fall into two speeds for the same reason: in eight, the five at 62.7 compiled nothing
new, the three at 56 to 60 had met batches of a new shape (49 to 105 new files in the cache),
with the GPUs at their highest clock in both. Drop the first run of each job, and do not
read a difference of 10 % into single runs.

### ACS and the IOMMU between a GPU and an adapter

GPU memory sent by the adapter behind the same switch, Gb/s one way and both ways at once:

| | ACS off | ACS on |
|---|---|---|
| IOMMU off | 197 and 394 (5 runs) | 169 and 256 (1) |
| `iommu=pt` | 198 and 394 (3) | 169 and 246 (2) |
| Translating | 169 and 254 (2) | 169 and 255 (1) |

Translating also costs 19 % of a local NVMe drive's 4 KiB random reads. Serving, training and
all-reduce inside the server go by NVLink and were the same within 1 % in all six. Where the
IOMMU has to be on, `iommu=pt` with ACS cleared is the way.

### NCCL by the adapters alone

Four GPUs, each beside an adapter of 200 Gb/s, NVLink and shared memory switched off, as between
hosts: 15.9 GB/s of all-reduce at 1 GiB, of the 16.7 four such links allow. Three runs each:

| Setting | 1 MiB | 1 GiB |
|---|---|---|
| `NCCL_NET_GDR_LEVEL=LOC` (no GPUDirect) | 76 % slower | 52 % slower |
| `NCCL_NET_GDR_READ=0` | 26 % slower | the same |
| `NCCL_MIN_CTAS=8` (2 runs; 4 gives the same) | 8 to 10 % faster | 3 % faster |
| `NCCL_MIN_CTAS=32`, alone or with the set Azure names for its servers (2 runs) | 60 % slower and more | the same, +2 % |
| `NCCL_IB_QPS_PER_CONNECTION=4` | the same | 3 % slower |
| Relaxed ordering, `NCCL_BUFFSIZE`, `NCCL_P2P_NET_CHUNKSIZE` | the same | the same |

NCCL opens two channels here by itself. At least eight are the default of
`roles/user_environment_defaults`, for every cluster. Two hosts, with a switch between them,
are still to be measured.

### What made no difference, or a worse one

| Setting | Runs | Effect |
|---|---|---|
| Adaptive page policy, AtoS on, dead line and LLC prefetch off, ADDDC and patrol scrub off, together | 1 | Memory 2 to 3 % slower, all GPUs to the host 8 % slower |
| Uncore RAPL and CPU physical address limit off, AVX licence granted ahead, I/O sensitive profile, together | 1 | All cores busy 8 % slower |
| ADDDC and patrol scrub off | 1 | The same |
| LLC prefetch off | 1 | Memory latency 2 to 3 % longer, the rest the same |
| VT-d off in the firmware | 1 | The same. It turns x2APIC off as well, which does not come back with it: compare every attribute with a dump taken before |
| Sub-NUMA clustering, 2 | 1 | Memory bandwidth 15 % lower, host and GPU both ways 28 % lower; Slurm refuses the node |
| Sub-NUMA clustering, 4 | 1 | Memory bandwidth 13 % lower, GPU to host 28 %, both ways 62 % |
| `kernel.numa_balancing=0`, transparent huge pages `madvise` | 2 each | The same |
| Idle state C1E off, GPU clock locked at its highest | 1 | Serving the same |
| Serving bound to the GPUs' socket, or to the other one | 2 | The same |

## A choice, not a gain: Hyper-Threading

Two threads a core against one, all cores busy: decompression +35 %, hashing +30 %, sorting
+15 %, tokenizing +12 %, JSON -2 %, pure Python -8 %, a JPEG data loader -7 to -19 %; serving
the same. Vendors disagree for the same reason. With it on, give jobs whole cores
(`roles/slurm` does so by itself on nodes with two threads a core).

A job's computing threads (`OMP_NUM_THREADS` and its like) are then as many as its CPUs, two a
core. Four jobs of 10 cores beside each other on server *A*, against one thread a core: matrix
products in NumPy 13 % slower and convolutions in PyTorch 20 %, the rest within 5 %; but with
half the threads and none bound to a core, MKL ran PyTorch's matrix products at half the speed.
Neither count wins, so the count of CPUs stays.

Turning it on, the nodes drained and empty: the firmware; then in the site's config the nodes'
`ThreadsPerCore`, `CPUs` and `RealMemory` (`slurmd -C` prints them); `slurm.yml`, accepting
the changes it refuses; and `nhc.yml`, as the health check holds a node to its CPU count. The
cores a GPU brings stay as they are set, for each partition its own, and the memory a CPU
halves with `DefMemPerCPU: auto` ([sizes](../slurm-cluster/slurm-conf.md#sizes)).

## Memory

A socket reaches its memory bandwidth only with a DIMM in every channel: with 4 of 8 filled
[half of it](https://lenovopress.lenovo.com/lp2000-balanced-memory-configurations-4th-5th-gen-2s-intel-processors),
and no setting brings the rest back. What that costs GPU work is less than it sounds. *A* has
4 of 8 channels of DDR5-4800 filled, *B* 4 of 12 of DDR5-6400, a third more bandwidth:

| | *A* | *B* | Bound by |
|---|---|---|---|
| Host memory to all eight GPUs at once | 222 GB/s | 222 GB/s | four switch uplinks, 55.5 GB/s each |
| All eight GPUs to host memory at once | 196 to 217 GB/s | 229 GB/s | on *A* partly the memory |
| Both ways at once, eight GPUs | 127 GB/s | 159 GB/s | the memory |
| Memory bandwidth of the cores | 239 to 246 GB/s | 322 GB/s | the memory |

So more DIMMs speed up what copies both ways at once or works in host memory (offloading, large
data loaders), not a model that sits in the GPUs. Count the capacity too: NVIDIA's
[reference design for servers of this kind](https://docs.nvidia.com/enterprise-reference-architectures/rtx-pro-ai-factory/latest/components.html)
asks for 128 GB a GPU and a DIMM in every channel.
