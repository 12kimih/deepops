#!/bin/bash
# Build what bench.sbatch runs, once per cluster, into BENCH_DIR (shared storage):
#   sbatch [--qos=... --reservation=...] --gres=gpu:<type>:1 build.sbatch
# Needs nvcc (a CUDA module, CUDA_MODULE), uv, git, gcc, cmake 3.20+ and Boost's
# program_options (libboost-program-options-dev; boost-devel).
#SBATCH --job-name=node-bench-build
#SBATCH --time=01:00:00
#SBATCH --output=node-bench-build-%j.log
set -euo pipefail
bench=${BENCH_DIR:-/scratch/${USER}/node-bench}
src=${SLURM_SUBMIT_DIR:-$PWD}
vllm=${VLLM_VERSION:-0.36.0}
mkdir -p "${bench}/bin" "${bench}/out" "${bench}/models"

if ! command -v nvcc >/dev/null; then
    set +eu
    # shellcheck source=/dev/null
    source /etc/profile
    module load "${CUDA_MODULE:-cuda}"
    set -eu
fi
cuda=$(dirname "$(dirname "$(command -v nvcc)")")

# The Python environment is one file on shared storage and unpacked on each node: a run
# never reads its thousands of files over the network.
uv venv -q --python 3.12 /tmp/venv
uv pip install -q --python /tmp/venv/bin/python --link-mode=copy "vllm==${vllm}" pillow
tar -C /tmp -I 'zstd -T0 -1' -cf "${bench}/venv.new" venv
mv "${bench}/venv.new" "${bench}/venv.tar.zst"

# nccl-tests against the NCCL that PyTorch brings: what users' programs run.
nccl=$(echo /tmp/venv/lib/python3*/site-packages/nvidia/nccl)
git clone -q --depth 1 https://github.com/NVIDIA/nccl-tests /tmp/nccl-tests
make -C /tmp/nccl-tests -j "$(nproc)" MPI=0 CUDA_HOME="${cuda}" NCCL_HOME="${nccl}"
cp /tmp/nccl-tests/build/{all_reduce,alltoall}_perf "${bench}/bin/"

git clone -q --depth 1 https://github.com/NVIDIA/nvbandwidth /tmp/nvbandwidth
cmake -S /tmp/nvbandwidth -B /tmp/nvbandwidth/build -DCMAKE_BUILD_TYPE=Release
cmake --build /tmp/nvbandwidth/build -j "$(nproc)"
cp /tmp/nvbandwidth/build/nvbandwidth "${bench}/bin/"

gcc -O3 -march=native -fopenmp -mcmodel=large "${src}/memory.c" -o "${bench}/bin/memory"
{
    echo "vllm ${vllm}; $(nvcc --version | tail -1)"
    git -C /tmp/nccl-tests log -1 --format='nccl-tests %H'
    git -C /tmp/nvbandwidth log -1 --format='nvbandwidth %H'
    /tmp/venv/bin/python -c 'import torch; print("torch", torch.__version__, "nccl", torch.cuda.nccl.version())'
} | tee "${bench}/bin/VERSIONS"
