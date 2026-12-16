# First live benchmark (issue #7) — prepared, not enabled

These files configure the proposed first live RunPod benchmark. **Live mode is off in every
file and nothing here has been run.** Running it spends real money and needs the owner's
explicit approval on issue #7.

| Policy item | Value | Where |
|---|---|---|
| Total expenditure ceiling (including overhead) | US$1.00 | `policy.json` `budgets.global_usd`, `job.json` `limits.max_total_usd` |
| Maximum GPU rate | US$0.75/hour | `policy.json` `limits.max_hourly_rate_usd`, `job.json` |
| Maximum session duration | 30 minutes: 25-minute deadline window (8 provisioning + 7 container start + 10 execution) plus 5 minutes of teardown | `policy.json` `overhead`, `job.json` `limits.max_runtime_minutes` |
| Concurrent GPUs | 1 | `policy.json` `limits.max_concurrent_gpus`, `max_gpus_per_job` |
| Automatic retries | 0 | `admin-config.json` `scheduler.max_create_attempts: 1` |
| Persistent storage / model cache | disabled | `policy.json` `storage`, `job.json` (`temp_volume_gb: 0`) |
| Independent watchdog | required | `admin-config.json` `watchdog.required: true` |

Worst-case estimate at US$0.75/hour: about US$0.45 (all phases, 20% safety margin). The
estimate is reserved in full before anything is created and is never extended.

## Workload

`examples/workloads/cuda_matmul_benchmark.py` multiplies two deterministic integer
matrices (n = 4096) on the GPU in float32 (TF32 off; every product and partial sum is an
exactly representable integer) and writes `result.json`. `verify_cuda_benchmark.py`
recomputes the expected sum, trace and row-sum hash in pure Python and rejects any result
not produced on a CUDA device:

```bash
python examples/workloads/verify_cuda_benchmark.py state/artifacts/<job_id>/outputs/result.json
```

The image is pinned by digest (`pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime`).

## Before it can run (owner)

1. Approve the spend on issue #7.
2. Create the controller and supervisor API keys and put them in `secrets/` (mode 600).
   Self-serve RunPod keys cannot be limited to terminate-only; see
   `docs/providers/runpod.md` "Credentials". Run `cgc admin check-credentials`.
3. `cgc admin gen-secret secrets/channel.secret` and `cgc admin gen-secret secrets/watchdog.token`.
4. Start the watchdog on a separate host (`docs/operations.md` "Independent watchdog") and
   forward it to `127.0.0.1:8766` on the controller host (for example with `ssh -L`).
5. Copy `../runpod-storage-rates.example.json` to `runpod-storage-rates.json` and update it
   from RunPod's pricing page.
6. Only then set `live_mode_enabled`, `provider.runpod.live_enabled` and `CGC_ALLOW_LIVE=1`.
