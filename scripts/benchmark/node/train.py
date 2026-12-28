"""Data-parallel training of a model of a billion parameters (torch DDP, bf16): steps a
second, and the same step without the exchange of gradients."""

import contextlib
import os
import time

import torch
import torch.distributed as dist
from torch import nn
from torch.nn.functional import cross_entropy, scaled_dot_product_attention
from torch.nn.parallel import DistributedDataParallel

WIDTH, LAYERS, WORDS = 2048, 18, 32000


class Block(nn.Module):
    def __init__(self):
        super().__init__()
        self.before, self.after = nn.LayerNorm(WIDTH), nn.LayerNorm(WIDTH)
        self.heads, self.out = nn.Linear(WIDTH, 3 * WIDTH), nn.Linear(WIDTH, WIDTH)
        self.feed = nn.Sequential(nn.Linear(WIDTH, 4 * WIDTH), nn.GELU(), nn.Linear(4 * WIDTH, WIDTH))

    def forward(self, x):
        batch, length, _ = x.shape
        q, k, v = self.heads(self.before(x)).view(batch, length, 3, 16, -1).permute(2, 0, 3, 1, 4)
        seen = scaled_dot_product_attention(q, k, v, is_causal=True).transpose(1, 2)
        x = x + self.out(seen.reshape(batch, length, WIDTH))
        return x + self.feed(self.after(x))


def main():
    gpu = int(os.environ["LOCAL_RANK"])
    torch.cuda.set_device(gpu)
    dist.init_process_group("nccl")
    torch.manual_seed(0)
    layers = [Block() for _ in range(LAYERS)]
    net = nn.Sequential(nn.Embedding(WORDS, WIDTH), *layers, nn.Linear(WIDTH, WORDS, bias=False)).cuda()
    model = DistributedDataParallel(net, gradient_as_bucket_view=True)
    optimizer = torch.optim.AdamW(model.parameters(), fused=True)
    words = torch.randint(0, WORDS, (4, 513), device=gpu)

    def seconds(steps, exchange):
        """Mean seconds of one step."""
        torch.cuda.synchronize()
        dist.barrier()
        began = time.perf_counter()
        for _ in range(steps):
            with contextlib.nullcontext() if exchange else model.no_sync():
                with torch.autocast("cuda", dtype=torch.bfloat16):
                    guess = model(words[:, :-1])
                cross_entropy(guess.flatten(0, 1).float(), words[:, 1:].flatten()).backward()
            optimizer.step()
            optimizer.zero_grad(set_to_none=False)
        torch.cuda.synchronize()
        return (time.perf_counter() - began) / steps

    seconds(5, True)
    whole = seconds(25, True)
    seconds(3, False)
    alone = seconds(25, False)
    if gpu == 0:
        size = sum(p.numel() for p in net.parameters()) / 1e9
        print(
            f"train {size:.2f}B parameters on {dist.get_world_size()} GPUs: {1 / whole:.2f} steps/s, "
            f"{whole * 1e3:.0f} ms a step, {alone * 1e3:.0f} ms without the exchange",
            flush=True,
        )
    dist.destroy_process_group()


if __name__ == "__main__":
    main()
