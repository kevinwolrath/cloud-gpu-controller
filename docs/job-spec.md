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
| `inputs[]` | `{path, sha256, size_bytes}` | only these files are uploaded |
| `outputs[]` | `{path, required}` | retrieved and hash-verified before normal termination |
| `checkpoints` | `{path, interval_minutes}` or null | retrieved periodically; the local copy is authoritative |
| `model_cache` | `{download_gb, persistent}` | download time and temporary storage count in the estimate; `persistent: true` needs administrator approval |
| `storage.persistent` | bool | `true` needs administrator approval |
| `env` | map | upper-case names; `CGC_`, `RUNPOD_`, `AWS_`, `GITHUB_` and `DOCKER_` prefixes are reserved |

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

## Artifacts and transfers

- **Inputs.** Only declared inputs can be staged (`PUT /v1/jobs/{id}/inputs?path=`, or `cgc submit --inputs DIR`). Each is checked against its `sha256` and `size_bytes`.
- **Outputs and checkpoints** are copied by [transfer.py](../src/cloud_gpu_controller/transfer.py):
  - in chunks of `transfer.chunk_bytes` into a `.part` file, with the offset stored in the database, so an interruption or a controller restart resumes where it stopped;
  - limits are checked before reading: `max_output_bytes` per file, `max_total_output_bytes` per job, `max_files`;
  - a file is published only after its size and sha256 match the workload's manifest. A mismatch is retried up to `max_attempts` in total, then the output is reported missing;
  - files the spec does not declare are never copied, and symlinks in the workload's output directory are ignored.
- **Deadline.** Every chunk checks the job deadline first. At the deadline the job is terminated regardless, missing outputs are listed, and partial files are deleted.
- **Checkpoints.** Files under `checkpoints.path` are fetched every `interval_minutes` while the job runs, and once more before normal termination.
- **Manifest.** `artifacts/<job>/manifest.json`, also served by `GET /v1/jobs/{id}/manifest`, lists the inputs, verified outputs and checkpoints (path, sha256, size), the missing outputs, and the model-cache cost share of the estimate. `cgc fetch <job> --dest DIR` downloads the verified files and checks every hash again.
