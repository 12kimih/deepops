"""How soon a GPU starts work, back to back and after a pause (idle states, turbo and uncore show here)."""

import statistics
import time

import torch

x = torch.ones(8, device="cuda")
host = torch.ones(1, pin_memory=True)


def launch():
    x.add_(1)
    torch.cuda.synchronize()


def timed(work, runs, pause=0.0):
    """(median, 99th percentile) of WORK in microseconds."""
    for _ in range(500):
        work()
    took = []
    for _ in range(runs):
        if pause:
            time.sleep(pause)
        began = time.perf_counter_ns()
        work()
        took.append((time.perf_counter_ns() - began) / 1000)
    took.sort()
    return statistics.median(took), took[int(runs * 0.99)]


for name, work, runs, pause in (
    ("launch", launch, 20000, 0.0),
    ("copy of 4 bytes", lambda: host.to("cuda"), 20000, 0.0),
    ("launch after 1 ms idle", launch, 3000, 0.001),
):
    median, p99 = timed(work, runs, pause)
    print(f"{name}: {median:.2f} us, 99th percentile {p99:.2f}")
