"""torch's DataLoader as people write it: JPEG in, resize, crop, tensor, batches of 64, one
worker a core; images a second after a warm-up."""

import io
import multiprocessing
import os
import resource
import time

import numpy as np
import torch
from cores import by_core
from PIL import Image
from torch.utils.data import DataLoader, Dataset

SECONDS = 8


def jpeg():
    noise = np.random.default_rng(0).integers(0, 255, (60, 80, 3), np.uint8)
    out = io.BytesIO()
    Image.fromarray(noise).resize((800, 600), Image.Resampling.BICUBIC).save(out, "JPEG", quality=90)
    return out.getvalue()


class Images(Dataset):
    def __init__(self):
        self.data = jpeg()

    def __len__(self):
        return 10**9

    def __getitem__(self, index):
        image = Image.open(io.BytesIO(self.data)).convert("RGB").resize((256, 256)).crop((16, 16, 240, 240))
        return torch.from_numpy(np.array(image)).permute(2, 0, 1).float().div_(255), index % 1000


if __name__ == "__main__":
    hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))  # each batch in flight is a file
    torch.set_num_threads(1)
    workers = len(by_core())
    batches = iter(DataLoader(Images(), batch_size=64, num_workers=workers, multiprocessing_context="fork"))
    for _ in range(workers * 6):
        next(batches)
    began, images = time.monotonic(), 0
    while time.monotonic() - began < SECONDS:
        next(batches)
        images += 64
    print(f"loader: {images / (time.monotonic() - began):.0f} images/s with {workers} workers", flush=True)
    for child in multiprocessing.active_children():
        child.kill()  # an endless dataset's workers do not end by themselves
    os._exit(0)
