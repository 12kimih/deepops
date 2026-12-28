"""What the kernel's handling of fresh memory costs: page-locked memory taken, pages touched
one by one, a large tensor cleared; then copies to every GPU at once."""

import mmap
import threading
import time

import torch

GIB = 1 << 30


def took(work, runs=2):
    best = float("inf")
    for _ in range(runs):
        began = time.perf_counter()
        work()
        best = min(best, time.perf_counter() - began)
    return best


def touch():
    with mmap.mmap(-1, 4 * GIB) as memory:
        for at in range(0, 4 * GIB, 4096):
            memory[at] = 1


def lock():
    torch.empty(8 * GIB, dtype=torch.uint8, pin_memory=True)


# once: torch keeps page-locked memory for the next request
print(f"page-locked 8 GiB: {took(lock, 1):.2f} s")
print(f"4 GiB touched page by page: {took(touch):.2f} s")
print(f"16 GiB of zeros: {took(lambda: torch.zeros(16 * GIB, dtype=torch.uint8)):.2f} s")

gpus = range(torch.cuda.device_count())
hosts = [torch.empty(2 * GIB, dtype=torch.uint8, pin_memory=True) for _ in gpus]
devices = [torch.empty(2 * GIB, dtype=torch.uint8, device=gpu) for gpu in gpus]


def fill(gpu):
    for _ in range(4):
        devices[gpu].copy_(hosts[gpu], non_blocking=True)
    torch.cuda.synchronize(gpu)


def fill_all():
    threads = [threading.Thread(target=fill, args=(gpu,)) for gpu in gpus]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


print(f"host to every GPU at once: {8 * GIB * len(hosts) / took(fill_all, 3) / 1e9:.1f} GB/s")
