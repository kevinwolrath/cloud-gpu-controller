"""Verify a result.json from cuda_matmul_benchmark.py without a GPU, in O(N^2).

usage: verify_cuda_benchmark.py RESULT_JSON [--allow-cpu]

    row_sum(i) = sum_k A[i][k] * (sum_j B[k][j])
    trace      = sum_i sum_k A[i][k] * B[k][i]
    total      = sum_i row_sum(i)

Exit status 0 when every value matches (and, unless --allow-cpu, the result came from CUDA).
"""

import hashlib
import json
import sys


def a(i, k):
    return ((7 * i + 3 * k) % 11) - 5


def b(k, j):
    return ((5 * k + 2 * j) % 13) - 6


def expected(n):
    bsum = [sum(b(k, j) for j in range(n)) for k in range(n)]
    rowsums = [sum(a(i, k) * bsum[k] for k in range(n)) for i in range(n)]
    trace = sum(a(i, k) * b(k, i) for i in range(n) for k in range(n))
    text = "".join(f"{r}\n" for r in rowsums)
    return {"total": sum(rowsums), "trace": trace, "rowsum_sha256": hashlib.sha256(text.encode()).hexdigest()}


def verify(result, require_gpu=True):
    """Return a list of problems; an empty list means the result is correct."""
    problems = []
    n = result.get("n")
    if not isinstance(n, int) or not 1 <= n <= 16384:
        return ["n is missing or out of range"]
    want = expected(n)
    for key, value in want.items():
        if result.get(key) != value:
            problems.append(f"{key} mismatch: got {result.get(key)!r}, expected {value!r}")
    if require_gpu and result.get("backend") != "torch-cuda":
        problems.append(f"backend is {result.get('backend')!r}, not torch-cuda")
    return problems


def main():
    with open(sys.argv[1], encoding="utf-8") as fh:
        result = json.load(fh)
    problems = verify(result, require_gpu="--allow-cpu" not in sys.argv[2:])
    for p in problems:
        print(p)
    print("OK" if not problems else "FAILED")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
