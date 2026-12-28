// Triad bandwidth over all threads, and the latency of a random chase on one.
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

int main(void) {
    const size_t n = 1ul << 30, lines = 1ul << 26, step = 8, hops = 20000000;  // 3 x 8 GiB; 4 GiB of lines
    double *a = aligned_alloc(4096, n * 8), *b = aligned_alloc(4096, n * 8), *c = aligned_alloc(4096, n * 8);
    if (!a || !b || !c) return 1;
#pragma omp parallel for schedule(static)
    for (size_t i = 0; i < n; i++) a[i] = 1, b[i] = 2, c[i] = 3;
    double best = 0;
    for (int run = 0; run < 8; run++) {
        double t = now();
#pragma omp parallel for schedule(static)
        for (size_t i = 0; i < n; i++) a[i] = b[i] + 3.0 * c[i];
        t = now() - t;
        if (n * 24 / t > best) best = n * 24 / t;
    }
    size_t *p = (size_t *)b;
    for (size_t i = 0; i < lines; i++) p[i * step] = i;
    unsigned long long x = 88172645463325252ull;  // xorshift64: one cycle through every line (Sattolo)
    for (size_t i = lines - 1; i > 0; i--) {
        x ^= x << 13, x ^= x >> 7, x ^= x << 17;
        size_t j = x % i, t = p[i * step];
        p[i * step] = p[j * step];
        p[j * step] = t;
    }
    size_t at = 0;
    double t = now();
    for (size_t i = 0; i < hops; i++) at = p[at * step];
    t = now() - t;
    printf("memory: triad %.1f GB/s, latency %.1f ns (%zu)\n", best / 1e9, t / hops * 1e9, at & 1);
    return 0;
}
