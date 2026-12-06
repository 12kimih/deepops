#!/usr/bin/env python3
"""Check that each CUDA module builds a CUDA program as a user meets it: an unprivileged
account (nobody) with a clean environment, a login shell, `module load cuda/<minor>`, then
a plain `nvcc`. Compiling needs no GPU. Prints each module that fails and exits 1;
roles/nvidia_cuda_toolkit runs it after installing.

  cuda-compile-check.py --modules cuda/11.8,cuda/13.0
"""

import argparse
import os
import pwd
import shlex
import shutil
import subprocess
import sys
import tempfile

PROGRAM = """#include <cstdio>
__global__ void kernel(int *p) { *p = 42; }
int main() {
  int *d = nullptr, h = 0;
  cudaMalloc(&d, sizeof h);
  kernel<<<1, 1>>>(d);
  cudaError_t e = cudaMemcpy(&h, d, sizeof h, cudaMemcpyDeviceToHost);
  printf("%s %d\\n", cudaGetErrorString(e), h);
  return e;
}
"""


def command(module, module_path=""):
    """The shell line a user would type, ending in the module's nvcc and host compiler."""
    use = f"module use {shlex.quote(module_path)} && " if module_path else ""
    return (
        f"{use}module load {shlex.quote(module)} && nvcc -o check check.cu"
        ' && echo "nvcc=$(command -v nvcc) ccbin=${NVCC_CCBIN:-} prepend=${NVCC_PREPEND_FLAGS:-}"'
    )


def run(module, workdir, user, module_path=""):
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": user.pw_dir if user else os.environ.get("HOME", "/"),
        "USER": user.pw_name if user else os.environ.get("USER", ""),
        "LOGNAME": user.pw_name if user else os.environ.get("USER", ""),
        "TERM": "dumb",
        "TMPDIR": workdir,
    }

    def drop():
        os.setgid(user.pw_gid)
        os.setgroups([])
        os.setuid(user.pw_uid)

    return subprocess.run(
        ["/bin/bash", "-l", "-c", command(module, module_path)],
        env=env,
        cwd=workdir,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=600,
        preexec_fn=drop if user else None,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--modules", required=True)
    parser.add_argument("--user", default="nobody", help="dropped to when run as root")
    parser.add_argument("--module-path", default="", help="a module tree put first (tests)")
    opts = parser.parse_args()
    user = pwd.getpwnam(opts.user) if os.geteuid() == 0 else None
    failed, passed = [], []
    for module in filter(None, opts.modules.split(",")):
        workdir = tempfile.mkdtemp(prefix="cuda-compile-check.")
        try:
            if user:
                os.chown(workdir, user.pw_uid, user.pw_gid)
            with open(os.path.join(workdir, "check.cu"), "w") as source:
                source.write(PROGRAM)
            out = run(module, workdir, user, opts.module_path)
            if out.returncode == 0 and os.path.exists(os.path.join(workdir, "check")):
                passed.append(f"{module}: {out.stdout.strip().splitlines()[-1]}")
            else:
                text = (out.stdout + out.stderr).strip()
                failed.append(f"{module}: {text[-600:] or f'exit {out.returncode}'}")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    print("\n".join(passed))
    if failed:
        print("These modules do not build a CUDA program:")
        print("\n".join(f"  {f}" for f in failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
