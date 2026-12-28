#!/bin/bash
# Measure one node in one state: README.md in this directory. From this directory:
#   sbatch --wait --job-name=<state> --nodelist=<node> --gres=gpu:<type>:<all> bench.sbatch [part,...]
#SBATCH --time=00:40:00
#SBATCH --output=node-bench-%x-%N-%j.log
bench=${BENCH_DIR:-/scratch/${USER}/node-bench}
src=${SLURM_SUBMIT_DIR:-$PWD}
parts=${1:-state,copies,p2p,nccl,launch,loader,cpu,pages,memory,serve,train}
small=${BENCH_MODEL_SMALL:-Qwen3-0.6B}
large=${BENCH_MODEL_LARGE:-Qwen3-14B}
gpus=$(nvidia-smi -L | wc -l)
python=/tmp/venv/bin/python
export HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 TOKENIZERS_PARALLELISM=false
# The programs vLLM compiles for this GPU, kept for the node's next run.
XDG_CACHE_HOME=${bench}/cache/$(hostname -s)
export XDG_CACHE_HOME VLLM_CACHE_ROOT=${XDG_CACHE_HOME}/vllm TRITON_CACHE_DIR=${XDG_CACHE_HOME}/triton FLASHINFER_WORKSPACE_BASE=${XDG_CACHE_HOME}

has() { [[ ",${parts}," == *",$1,"* ]]; }
say() { echo "### $* (${SECONDS} s)"; }
[ -x "${python}" ] || tar -C /tmp -I zstd -xf "${bench}/venv.tar.zst"
nccl_lib=$(echo /tmp/venv/lib/python3*/site-packages/nvidia/nccl/lib)

if has state; then
    say state
    # What this boot really has, whatever was meant: a unit or the firmware may have put it back.
    tr ' ' '\n' </proc/cmdline | grep -iE 'iommu|acs|idle|cstate|aspm|mitigations|init_on' || true
    echo "iommu groups $(find /sys/kernel/iommu_groups -mindepth 1 -maxdepth 1 | wc -l)"
    grep -H . /sys/devices/system/cpu/smt/active /sys/devices/system/node/online \
        /proc/sys/kernel/numa_balancing /sys/kernel/mm/transparent_hugepage/enabled \
        /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor \
        /sys/devices/system/cpu/cpu0/power/energy_perf_bias 2>/dev/null
    nvidia-smi --query-gpu=index,name,pcie.link.gen.max,pcie.link.width.current,power.limit,driver_version --format=csv,noheader
    nvidia-smi topo -m
    cat "${bench}/bin/VERSIONS"
fi

copy() { "${bench}/bin/nvbandwidth" -t "$1" -b 256 -i 2 2>&1 | grep -E '^ *[0-9]+ |^SUM'; }
if has copies; then
    for t in host_to_device_memcpy_ce device_to_host_memcpy_ce host_to_device_bidirectional_memcpy_ce host_device_latency_sm; do
        say "copies ${t}"
        copy "${t}"
    done
fi
if has p2p && [ "${gpus}" -gt 1 ]; then
    for t in device_to_device_memcpy_read_ce device_to_device_bidirectional_memcpy_read_ce; do
        say "p2p ${t}"
        copy "${t}"
    done
fi

# allreduce GPUS SIZE [NAME=value...]: GB/s of one size, checked ("wrong" must be 0)
allreduce() {
    local n=$1 size=$2
    shift 2
    env LD_LIBRARY_PATH="${nccl_lib}" "$@" "${bench}/bin/all_reduce_perf" -g "${n}" -b "${size}" -e "${size}" -n 30 -w 5 -c 1 2>&1 |
        awk '/^ +[0-9]+ +[0-9]+ +float/ {printf "  %s B %s us %s GB/s wrong %s\n", $1, $6, $8, $9}'
}
if has nccl; then
    for n in 2 4 8; do
        [ "${n}" -le "${gpus}" ] || continue
        # BENCH_NCCL: states to compare, ";" between them, e.g. "X=0;NCCL_P2P_LEVEL=PHB"
        IFS=';' read -ra states <<<"${BENCH_NCCL:-NCCL_DEBUG=}"
        for state in "${states[@]}"; do
            say "nccl all-reduce, ${n} GPUs, ${state}"
            for size in 8 256K 4M 64M 1G; do
                # shellcheck disable=SC2086 # a state may hold several variables
                allreduce "${n}" "${size}" ${state}
            done
        done
    done
    say "nccl paths"
    env LD_LIBRARY_PATH="${nccl_lib}" NCCL_DEBUG=INFO "${bench}/bin/all_reduce_perf" -g "${gpus}" -b 8M -e 8M -n 2 2>&1 |
        grep -oE '[0-9]+\[[0-9]+\] -> [0-9]+\[[0-9]+\].* via [A-Za-z0-9/_ ]+' | sort | uniq -c
fi

if has launch; then
    for _ in 1 2; do
        say launch
        "${python}" "${src}/launch.py"
    done
fi
if has loader; then
    for _ in 1 2 3; do
        say loader
        "${python}" "${src}/loader.py"
    done
fi
if has cpu; then
    say cpu
    "${python}" "${src}/cpu.py" "${bench}/models/${small}/tokenizer.json"
fi
if has pages; then
    say pages
    "${python}" "${src}/pages.py"
fi
if has memory; then
    say memory
    OMP_PROC_BIND=spread OMP_PLACES=cores OMP_NUM_THREADS=$(lscpu -p=core,socket | grep -v '^#' | sort -u | wc -l) "${bench}/bin/memory"
fi

vllm_bench() { "${python}" -m vllm.entrypoints.cli.main bench "$@" 2>&1 | grep -E 'Throughput|Avg latency|99% percentile|Error'; }
if has serve; then
    say "serve one stream, ${small}, one GPU"
    for _ in 1 2; do
        CUDA_VISIBLE_DEVICES=0 vllm_bench latency --model "${bench}/models/${small}" --input-len 32 --output-len 512 \
            --batch-size 1 --num-iters-warmup 2 --num-iters 6 --max-model-len 1024
    done
    say "serve many requests, ${large}, ${gpus} GPUs together"
    vllm_bench throughput --model "${bench}/models/${large}" --dataset-name random --random-input-len 1024 \
        --random-output-len 256 --num-prompts $((40 * gpus)) --max-model-len 2048 --gpu-memory-utilization 0.85 \
        --seed 1 --tensor-parallel-size "${gpus}"
fi
if has train; then
    for n in 2 4 8; do
        [ "${n}" -le "${gpus}" ] || continue
        say "train ${n} GPUs"
        "${python}" -m torch.distributed.run --standalone --nproc-per-node="${n}" "${src}/train.py" 2>&1 | grep -E '^train|Error'
    done
fi
say end
