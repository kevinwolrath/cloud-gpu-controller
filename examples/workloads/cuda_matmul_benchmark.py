"""Minimal CUDA benchmark with deterministic, independently verifiable output.

usage: cuda_matmul_benchmark.py [--n N] [--out PATH]

Builds two N x N integer-valued matrices,
    A[i][k] = ((7 * i + 3 * k) % 11) - 5    and    B[k][j] = ((5 * k + 2 * j) % 13) - 6,
multiplies them on the GPU in float32 (every product and sum is an integer well inside
float32's exact range for N <= 16384), and writes ``$CGC_OUTPUTS/result.json`` with:

* ``total``: sum of all entries of C = A @ B
* ``trace``: sum of C[i][i]
* ``rowsum_sha256``: sha256 of the row sums of C as decimal text, one per line
* ``backend``, ``device``, ``n`` and the elapsed GPU time.

All three values can be recomputed in O(N^2) without a GPU (see verify_cuda_benchmark.py),
so the downloaded result proves the computation ran correctly.

Without CUDA the script exits with status 3, unless ``CGC_BENCH_ALLOW_CPU=1`` is set (offline
tests only), in which case a pure-Python path computes the same values.
"""

import argparse
import hashlib
import json
import os
import sys
import time


def a(i, k):
    return ((7 * i + 3 * k) % 11) - 5


def b(k, j):
    return ((5 * k + 2 * j) % 13) - 6


def summarise(rowsums, trace, n, backend, device, seconds):
    text = "".join(f"{int(r)}\n" for r in rowsums)
    return {"n": n, "total": int(sum(int(r) for r in rowsums)), "trace": int(trace),
            "rowsum_sha256": hashlib.sha256(text.encode()).hexdigest(), "backend": backend, "device": device,
            "seconds": round(seconds, 6)}


def with_cuda(n):
    import torch

    if not torch.cuda.is_available():
        return None
    torch.backends.cuda.matmul.allow_tf32 = False  # keep float32 exact for these integer values
    dev = torch.device("cuda")
    i = torch.arange(n, device=dev).unsqueeze(1)
    k = torch.arange(n, device=dev).unsqueeze(0)
    am = (((7 * i + 3 * k) % 11) - 5).to(torch.float32)
    bm = (((5 * i + 2 * k) % 13) - 6).to(torch.float32)  # rows indexed by k, columns by j
    torch.cuda.synchronize()
    start = time.perf_counter()
    c = am @ bm
    torch.cuda.synchronize()
    seconds = time.perf_counter() - start
    c64 = c.to(torch.int64)
    rowsums = c64.sum(dim=1).cpu().tolist()
    trace = int(torch.diagonal(c64).sum().item())
    return summarise(rowsums, trace, n, "torch-cuda", torch.cuda.get_device_name(0), seconds)


def with_python(n):
    start = time.perf_counter()
    bt = [[b(k, j) for k in range(n)] for j in range(n)]
    rowsums, trace = [], 0
    for i in range(n):
        row = [a(i, k) for k in range(n)]
        cij = [sum(x * y for x, y in zip(row, col, strict=True)) for col in bt]
        rowsums.append(sum(cij))
        trace += cij[i]
    return summarise(rowsums, trace, n, "python-cpu", "cpu", time.perf_counter() - start)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=4096)
    parser.add_argument("--out", default=os.path.join(os.environ.get("CGC_OUTPUTS", "."), "result.json"))
    args = parser.parse_args()
    if not 1 <= args.n <= 16384:
        sys.exit("n must be between 1 and 16384")
    result = None
    try:
        result = with_cuda(args.n)
    except ImportError:
        result = None
    if result is None:
        if os.environ.get("CGC_BENCH_ALLOW_CPU") != "1":
            print("CUDA is not available; refusing to report a CPU result", file=sys.stderr)
            sys.exit(3)
        result = with_python(args.n)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2, sort_keys=True)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
