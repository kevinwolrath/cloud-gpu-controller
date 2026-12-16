# Job specification (schema_version 1)

The authoritative definition is `src/cloud_gpu_controller/schema.py`, and a working
example is [examples/job.example.json](../examples/job.example.json).

| Field | Type | Rules |
|---|---|---|
| `schema_version` | integer | must be `1` (integers only; `"1"` is rejected) |
| `name`, `project` | slug | `^[a-z0-9][a-z0-9-]{0,62}$` |
| `image` | string | pinned by digest: `name@sha256:<64 hex>` |
| `command` | list of strings | 1 to 64 items |
| `resources.gpu_type` | string | provider GPU type id |
| `resources.gpu_count` | integer > 0 | the policy may cap it (the example policy allows 1) |
| `resources.container_disk_gb` | integer > 0 | temporary disk, erased with the instance |
| `resources.temp_volume_gb` | integer ≥ 0 | temporary job-owned volume, deleted after the job |
| `limits.max_runtime_minutes` | integer > 0 | wall-clock deadline for the workload |
| `limits.max_total_usd` | decimal string > 0 | cap on everything the job may cost |
| `limits.max_hourly_rate_usd` | decimal string > 0 | cap on the instance rate |
| `limits.startup_timeout_minutes` | integer > 0, ≤ `max_runtime_minutes`, optional | from the provisioning request until the workload has started; the shorter of this and `scheduler.startup_timeout_seconds` applies, and never beyond the job's deadline |
| `limits.max_output_mb` | integer ≥ 0, optional | total output size; priced as output transfer and enforced when collecting (default: `overhead.default_output_mb` for pricing) |
| `inputs[]` | `{path, sha256, size_bytes}` | only these files are uploaded |
| `outputs[]` | `{path, required}` | retrieved and hash-verified before normal termination |
| `checkpoints` | `{path, interval_minutes}` or null | retrieved periodically; the local copy is authoritative |
| `model_cache` | `{download_gb, persistent}` | download time and temporary storage count in the estimate; `persistent: true` needs administrator approval |
| `storage.persistent` | bool | `true` needs administrator approval |
| `env` | map | upper-case names; the `CGC_AGENT_`, `RUNPOD_`, `AWS_`, `GITHUB_` and `DOCKER_` prefixes and the names the controller sets (`CGC_INPUTS`, `CGC_OUTPUTS`, `CGC_WORK`, `CGC_ALLOW_LIVE`, `CGC_TOKEN`, `CGC_SERVER`, `CGC_ADMIN_CONFIG`) are reserved |

Paths are relative POSIX paths. A path is rejected if it is absolute, starts with `~`,
or contains a drive letter, a backslash, a NUL byte, or an empty, `.` or `..` segment.

## Workload environment (container runtime)

With `provider.simulator.runtime: "docker"`, the job runs locally in a container ([runtime.py](../src/cloud_gpu_controller/runtime.py)):

| Item | Value |
|---|---|
| Image | must already be present; it is never pulled (`--pull never`) |
| Network | none (`--network none`) |
| Root filesystem | read-only |
| Privileges | all capabilities dropped, `no-new-privileges`, user `65534:65534` |
| Limits | memory, CPU, PIDs and a wall-clock timeout (`docker_*` settings in the admin config) |
| Environment | exactly `env` from the spec, nothing from the controller |
| `/job/inputs` | the declared inputs, read-only |
| `/job/outputs` | where the workload writes `outputs[].path` and the `checkpoints.path` directory |
| `/tmp` | a small tmpfs |

### On RunPod

The job runs in a pod created from `image`, started by the controller's pod agent (see
[runpod.md](providers/runpod.md#workload-channel-req-37-req-38)):

| Item | Value |
|---|---|
| Image | pulled by RunPod; it must contain `python3` (or the configured `agent_python`), version 3.8 or newer |
| Working directory | `/job/work` (container disk, erased with the pod) |
| Inputs | `/job/inputs/<path>`, published only after their sha256 matched; also `$CGC_INPUTS` |
| Outputs | write `outputs[].path` and the `checkpoints.path` directory under `/job/outputs` (`$CGC_OUTPUTS`) |
| Environment | the image's environment plus `env` from the spec; the agent's own variables, `RUNPOD_API_KEY` and access secrets are removed |
| Network | outbound internet, as RunPod provides it (needed for model downloads); budget downloads with `model_cache.download_gb` |
| Lifetime | killed at the deadline; the pod is terminated when the agent exits |

Commands are relative to `/job/work`, so a script shipped as an input runs as
`["python3", "../inputs/run.py"]`. The controller has no workload-specific logic (REQ-44).
Examples: a plain Python job ([examples/job.example.json](../examples/job.example.json)),
a ComfyUI workflow through the generic runner
([examples/jobs/comfyui.example.json](../examples/jobs/comfyui.example.json),
[examples/workloads/comfyui_run.py](../examples/workloads/comfyui_run.py)) and the CUDA
benchmark ([examples/live-benchmark/](../examples/live-benchmark/)).

## Budget phases (REQ-43)

The estimate prices every phase at the worst-case GPU rate, plus container-disk storage,
plus the safety margin. `cgc estimate` lists them:

| Phase | Source |
|---|---|
| provisioning | `overhead.provisioning_minutes` |
| model download | `model_cache.download_gb` at `overhead.model_download_mbps` |
| container start | `overhead.container_start_minutes` (image pull, agent start) |
| input transfer | the sum of `inputs[].size_bytes` at `overhead.transfer_mbps` (or the download rate) |
| execution | `limits.max_runtime_minutes` |
| output transfer | `limits.max_output_mb` (or `overhead.default_output_mb`) at the same rate |
| cleanup | `overhead.teardown_minutes` |

The deadline is the submission time plus every phase but cleanup (transfers only when
`transfer_mbps` is set). The reservation covers the whole estimate and is **never extended**:
a startup timeout or a slow transfer ends the job inside the original deadline and budget.
A job whose estimate exceeds `limits.max_total_usd`, a project or the global budget, or
whose GPUs would exceed `limits.max_concurrent_gpus`, is rejected before anything is created.

## Artifacts and transfers

- **Inputs.** Only declared inputs can be staged (`PUT /v1/jobs/{id}/inputs?path=`, or `cgc submit --inputs DIR`). Each is checked against its `sha256` and `size_bytes`. On RunPod they are uploaded in chunks; an interrupted upload resumes from the bytes the pod holds, and the pod publishes a file only after its size and sha256 match. A file that never matches fails the job before the workload starts.
- **Outputs and checkpoints** are copied by [transfer.py](../src/cloud_gpu_controller/transfer.py):
  - in chunks of `transfer.chunk_bytes` into a `.part` file, with the offset stored in the database, so an interruption or a controller restart resumes where it stopped;
  - limits are checked before reading: `max_output_bytes` per file, `max_total_output_bytes` per job, `max_files`;
  - a file is published only after its size and sha256 match the workload's manifest. A mismatch is retried up to `max_attempts` in total, then the output is reported missing;
  - files the spec does not declare are never copied, and symlinks in the workload's output directory are ignored.
- **Deadline.** Every chunk checks the job deadline first. At the deadline the job is terminated regardless, missing outputs are listed, and partial files are deleted.
- **Checkpoints.** Files under `checkpoints.path` are fetched every `interval_minutes` while the job runs, and once more before normal termination.
- **Manifest.** `artifacts/<job>/manifest.json`, also served by `GET /v1/jobs/{id}/manifest`, lists the inputs, verified outputs and checkpoints (path, sha256, size), the missing outputs, and the model-cache cost share of the estimate. `cgc fetch <job> --dest DIR` downloads the verified files and checks every hash again.
