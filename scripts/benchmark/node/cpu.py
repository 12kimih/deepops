"""Work of data loaders without memory traffic between processes: one process alone, one a
core, one a thread (Hyper-Threading shows here). Argument: a tokenizer.json."""

import hashlib
import io
import json
import multiprocessing
import os
import sys
import time
import zlib

import numpy as np
from cores import by_core
from PIL import Image
from tokenizers import Tokenizer

SECONDS = 4
rng = np.random.default_rng(0)
words = "the of and model token memory a to in is data layer loss train batch cache value index".split()
text = " ".join(rng.choice(words, 3000))
tokenizer = Tokenizer.from_file(sys.argv[1])
document = json.dumps([{"id": i, "text": text[i : i + 60], "v": i / 7} for i in range(800)])
packed = zlib.compress((text * 20).encode(), 6)
block = rng.bytes(1 << 20)
numbers = rng.random(60000, np.float32)
image = Image.fromarray(rng.integers(0, 255, (600, 800, 3), np.uint8))
photo = io.BytesIO()
image.resize((80, 60)).resize((800, 600)).save(photo, "JPEG", quality=90)


def python_loop():
    counts = {}
    for i in range(60000):
        counts[i % 997] = counts.get(i % 997, 0) + i * 3 % 7


WORK = {
    "tokenize": lambda: tokenizer.encode(text),
    "json": lambda: json.loads(document),
    "zlib": lambda: zlib.decompress(packed),
    "sha256": lambda: hashlib.sha256(block).digest(),
    "jpeg": lambda: np.asarray(Image.open(io.BytesIO(photo.getvalue())).resize((224, 224)), np.float32),
    "resize": lambda: image.resize((224, 224), Image.Resampling.BICUBIC),
    "sort": lambda: np.sort(numbers),
    "python": python_loop,
}


def rate(work, cpus):
    """WORK done a second by one process on each of CPUS together."""
    total, start = multiprocessing.Value("d", 0.0), multiprocessing.Event()

    def run(cpu):
        os.sched_setaffinity(0, {cpu})
        work()
        start.wait()
        began, done = time.monotonic(), 0
        while time.monotonic() - began < SECONDS:
            work()
            done += 1
        with total.get_lock():
            total.value += done / (time.monotonic() - began)

    processes = [multiprocessing.Process(target=run, args=(cpu,)) for cpu in cpus]
    for process in processes:
        process.start()
    time.sleep(1.5)
    start.set()
    for process in processes:
        process.join()
    return total.value


if __name__ == "__main__":
    multiprocessing.set_start_method("fork")
    cores = by_core()
    threads = [cpu for core in cores for cpu in core]
    firsts = [core[0] for core in cores]
    for name, work in WORK.items():
        alone, every = rate(work, firsts[:1]), rate(work, firsts)
        line = f"{name}: alone {alone:.0f}/s, one a core ({len(cores)}) {every:.0f}/s, {every / len(cores) / alone:.0%} each"
        if len(threads) > len(cores):
            line += f"; one a thread ({len(threads)}) {rate(work, threads) / every - 1:+.0%}"
        print(line, flush=True)
