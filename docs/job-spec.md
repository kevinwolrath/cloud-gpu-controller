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
