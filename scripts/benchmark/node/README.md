# Measure what a setting does to a GPU node

One batch job measures a node in one state: copies between host and GPUs, between GPUs, NCCL,
how soon a GPU starts, a data loader, CPU work, memory, serving and training a model. Run it
before and after a change (firmware, kernel argument, live setting) and compare. What came of
it on the clusters so far: [Node tuning](../../../docs/deepops/node-tuning.md).

Drain the node or reserve it first: the job takes every GPU, and a state changed under other
people's jobs changes theirs.

```bash
export BENCH_DIR=/scratch/$USER/node-bench     # shared storage every node sees
cd scripts/benchmark/node
sbatch --wait --gres=gpu:<type>:1 build.sbatch # once
hf download Qwen/Qwen3-0.6B --local-dir "$BENCH_DIR/models/Qwen3-0.6B"
hf download Qwen/Qwen3-14B --local-dir "$BENCH_DIR/models/Qwen3-14B"
```

One state:

```bash
sbatch --wait --job-name=base --nodelist=<node> --gres=gpu:<type>:<all> bench.sbatch
ssh <node> 'sudo bash -s acs-on' < setting.sh
sbatch --wait --job-name=acs-on --nodelist=<node> --gres=gpu:<type>:<all> bench.sbatch state,p2p,nccl,serve,train
ssh <node> 'sudo bash -s restore' < setting.sh
```

| Part | Answers |
|---|---|
| `state` | What this boot really has: kernel arguments, IOMMU groups, threads, links, versions |
| `copies` | Host to GPU and back, each GPU, and the latency between them |
| `p2p` | GPU to GPU, every pair |
| `nccl` | All-reduce over 2, 4 and 8 GPUs, results checked, and the way each pair takes. `BENCH_NCCL="X=0;NCCL_P2P_LEVEL=PHB"` compares settings in one job |
| `launch` | How soon a GPU starts, back to back and after 1 ms idle |
| `loader` | Images a second of torch's DataLoader |
| `cpu` | Eight kinds of loader work: one process, one a core, one a thread |
| `pages` | Page-locked and fresh memory, and copies to all GPUs at once |
| `memory` | Triad bandwidth and random latency |
| `serve` | vLLM: one stream on one GPU, many requests over all GPUs |
| `train` | A billion parameters under DDP, with and without the exchange |

States of `setting.sh` (nothing outlives a reboot): `acs-on`, `max-read-512`, `max-read-4096`,
`no-c6`, `no-c1e`, `bias-0`, `uncore-max`, `no-numa-balancing`, `huge-pages-always`,
`restore`, `show`.

A kernel argument: a file of its own that sorts last, replacing the argument the node has
(two of a kind side by side leave it to the kernel which one counts), then a reboot:

```bash
# /etc/default/grub.d/zz-bench.cfg, removed afterwards; then update-grub
GRUB_CMDLINE_LINUX="$(echo "$GRUB_CMDLINE_LINUX" | sed -E 's/intel_iommu=[a-z,]+//g') intel_iommu=on iommu=pt"
```

## Reading the figures

- Two runs of one state differ by 1 to 2 %: take less than 3 % for nothing, and measure in the
  order A, B, A, so that a warmer or busier node does not pass for the setting.
- Read the `state` part of the very run. Units put their settings back
  (`roles/pcie_acs`, `roles/power_policy`), and firmware may ignore what its menu says.
- Change one thing at a time; a batch only to rule several out together, split if it moves
  anything.
- A node health check may drain the node for the state itself (ACS on): resume it for the run.
- The first run on a node compiles GPU programs; leave it out.
