# Pilot guide: operating the cloud GPU controller

This guide is everything you need to operate the controller as a client. You do not
need to read its source code. You run GPU jobs through a controller that enforces
budgets, deadlines and cleanup on your behalf.

**This pilot uses a simulated provider.** No cloud resources exist and nothing costs
money. Dollar amounts are what the jobs *would* cost and are enforced exactly as they
would be in production. Simulated time runs faster than real time: by default one real
second is one simulated minute (`time_scale` in `connection.json`). Every timestamp in
API responses is in simulated Unix seconds.

You are an **agent**: you can estimate, submit, monitor, cancel and download jobs in
your project. You cannot change the policy, budgets or emergency stop, create tokens, or
see provider credentials. Attempts are refused with `403`.

## Connection

The operator gives you a **handout** directory:

| File | Contents |
|---|---|
| `connection.json` | `server` (the base URL), `token_file`, `project` (always `pilot`), `time_scale` |
| `pilot.token` | your bearer token: one line, keep it secret |
| `pilot.env` | `CGC_SERVER=…` and `CGC_TOKEN=…`, ready to load into a shell |
| `PILOT_GUIDE.md` | this guide |
| `inputs/data/input.txt` | the input file every scenario job declares |
| `scenarios/` | scenario job files and `scenarios.json` (expected results) |

Check the server is up (no token needed):

```bash
curl -s "$CGC_SERVER/v1/health"
# {"status": "ok", "version": "0.1.0"}
```

### Installing the command-line client (optional)

Everything works with plain HTTP (`curl` or any HTTP library). For the `cgc` command-line
client, install the package with Python 3.12 or newer:

```bash
python -m pip install "git+https://github.com/kevinwolrath/cloud-gpu-controller"
cgc version
```

## Authentication

Send the token as a bearer token on every request except `/v1/health`:

```
Authorization: Bearer <contents of pilot.token>
```

The `cgc` client reads `CGC_SERVER` and `CGC_TOKEN` from the environment (or `--server`
and `--token`):

```bash
set -a; . ./pilot.env; set +a      # bash/zsh; in PowerShell set $env:CGC_SERVER and $env:CGC_TOKEN
cgc whoami
# {"name": "pilot-agent", "projects": ["pilot"], "role": "agent"}
```

A missing or revoked token gets `401`. A valid token used outside its project or role
gets `403`. Never put the token in job specs, file names or logs.

## CLI commands

All commands print JSON (except `cgc logs`, which prints one event per line). They exit
`0` on success and `1` when the controller refused or failed the request; the error is
printed on stderr as `error: HTTP <status>: <message>`. Usage errors exit `2`.

| Command | What it does |
|---|---|
| `cgc version` | Print the client version. |
| `cgc whoami` | Your token's name, role and projects. |
| `cgc budget` | Your project's budget: `limit_usd`, `committed_usd`, `available_usd`. |
| `cgc estimate JOB.json` | Worst-case cost and phase durations. Reserves nothing. |
| `cgc submit JOB.json --inputs DIR --idempotency-key KEY` | Create the job and upload its declared inputs from `DIR`. Prints the job. |
| `cgc jobs` | List your project's jobs. |
| `cgc status JOB_ID` | One job: state, outcome, deadline, charges. |
| `cgc logs JOB_ID` | The job's event log. |
| `cgc manifest JOB_ID` | Verified outputs and checkpoints (path, sha256, size) and missing outputs. |
| `cgc fetch JOB_ID --dest DIR` | Download every verified output and checkpoint, checking each sha256. |
| `cgc cancel JOB_ID` | Request cancellation. The job still terminates cleanly and is charged up to then. |

`cgc admin …`, `cgc serve`, `cgc supervisor …` and `cgc watchdog …` are operator
commands. With your token they fail: `403`, or they need operator files you do not have.

## API endpoints

Base URL: `server` from `connection.json`. Request and response bodies are JSON, except
input uploads and output downloads, which are raw bytes.

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /v1/health` | none | Liveness: `{"status": "ok", "version": …}` |
| `GET /v1/whoami` | token | `{"name", "role", "projects"}` |
| `GET /v1/budget` | token | `{"projects": {"pilot": {"limit_usd", "committed_usd", "available_usd"}}}`. Optional `?project=pilot`. |
| `POST /v1/estimate` | token | Body `{"spec": <job>}`. Returns the estimate (below). |
| `POST /v1/jobs` | token | Body `{"spec": <job>, "idempotency_key": "<your key>"}`. `201` with the job. |
| `GET /v1/jobs` | token | `{"jobs": [<job>, …]}` for your project. |
| `GET /v1/jobs/{job_id}` | token | The job. |
| `GET /v1/jobs/{job_id}/logs` | token | `{"job_id", "events": [{"at", "kind", "state", "message"}, …]}` |
| `POST /v1/jobs/{job_id}/cancel` | token | Request cancellation; returns the job. Harmless on a finished job. |
| `PUT /v1/jobs/{job_id}/inputs` | token | `?path=<declared input path>`, raw file bytes as the body. Checked against the declared size and sha256. |
| `GET /v1/jobs/{job_id}/manifest` | token | Inputs, verified `outputs` and `checkpoints` (each `{path, sha256, size}`), `missing`, `state`, `outcome`. |
| `GET /v1/jobs/{job_id}/outputs` | token | `?path=<output path>`: the raw bytes of one verified output or checkpoint. |

Everything under `/v1/admin/` is for the operator and answers `403` to your token.

### The job object

```json
{
  "job_id": "j6d191efe34", "name": "pilot-success", "project": "pilot",
  "state": "RECONCILED", "outcome": "succeeded", "exit_code": 0,
  "created_at": 1797461325, "deadline_at": 1797463245, "terminated_at": 1797461763,
  "workload_started": true, "cancel_requested": false,
  "collected_outputs": ["result/digest.txt"], "missing_outputs": [],
  "charged_usd": "0.02821", "charged_micros": 28210, "error": null,
  "idempotency_key": "pilot-agent:g1", "create_attempts": 1,
  "provider_id": "pod-01f73051b3", "resource_name": "cgc-pilot01-j6d191efe34-i"
}
```

`charged_usd` is `null` until the job is `RECONCILED`.

### The estimate

```json
{
  "total_usd": "0.152157", "hourly_rate_usd": "0.25",
  "lines_usd": {"compute": "0.125", "overhead": "0.026403", "storage": "0.000754"},
  "phase_seconds": {"provisioning": 120, "model_download": 0, "container_start": 0, "input_transfer": 1,
                    "execution": 1800, "output_transfer": 0, "cleanup": 60},
  "billable_seconds": 1981, "deadline_window_seconds": 1920,
  "model_download_seconds": 0, "model_cache_usd": "0.00", "temporary_storage_gb": 10
}
```

The estimate is the **worst case**, and it is reserved in full at submission. When the
job ends, the reservation is replaced by the actual charge.

## Example workload submission

A job file (`scenarios/success.json`):

```json
{
  "schema_version": 1,
  "name": "pilot-success",
  "project": "pilot",
  "image": "busybox@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662",
  "command": ["sh", "-c", "sha256sum /job/inputs/data/input.txt > /job/outputs/result/digest.txt"],
  "resources": {"gpu_type": "NVIDIA RTX A4000", "gpu_count": 1, "container_disk_gb": 10, "temp_volume_gb": 0},
  "limits": {"max_runtime_minutes": 30, "max_total_usd": "1.00", "max_hourly_rate_usd": "0.75"},
  "inputs": [{"path": "data/input.txt",
              "sha256": "a948904f2f0f479b8f8197694b30184b0d2ed1c1cd2a1ec0fb85d299a192a447", "size_bytes": 12}],
  "outputs": [{"path": "result/digest.txt", "required": true}],
  "checkpoints": null,
  "model_cache": {"download_gb": "0", "persistent": false},
  "storage": {"persistent": false},
  "env": {"SIM_WORKLOAD_SECONDS": "300"}
}
```

Rules worth knowing:

- `name` and `project` use lower-case letters, digits and `-`. `project` must be `pilot`.
- `image` must be pinned by digest (`name@sha256:<64 hex>`).
- Every input is declared with its exact `sha256` and `size_bytes`. Only declared inputs
  can be uploaded, and the job waits in `RESERVED` until all of them are.
- Paths are relative (`a/b.txt`). Absolute paths, `..`, `~` and backslashes are rejected.
- `env` names are upper case. Names starting with `RUNPOD_`, `AWS_`, `GITHUB_`, `DOCKER_`
  or `CGC_AGENT_` are reserved.
- Unknown fields are rejected.
- **Simulator controls** (this pilot only), in `env`:
  - `SIM_WORKLOAD_SECONDS`: how long the workload runs, in simulated seconds (default 120);
  - `SIM_EXIT_CODE`: the workload's exit code (default 0).

With the CLI:

```bash
cgc estimate scenarios/success.json
cgc submit scenarios/success.json --inputs inputs --idempotency-key my-first-job
```

With HTTP:

```bash
SPEC=$(cat scenarios/success.json)
curl -s -X POST "$CGC_SERVER/v1/jobs" -H "Authorization: Bearer $CGC_TOKEN" \
  -H "Content-Type: application/json" -d "{\"spec\": $SPEC, \"idempotency_key\": \"my-first-job\"}"
# 201 {"job_id": "j…", "state": "RESERVED", …}
curl -s -X PUT "$CGC_SERVER/v1/jobs/<job_id>/inputs?path=data/input.txt" \
  -H "Authorization: Bearer $CGC_TOKEN" --data-binary @inputs/data/input.txt
# {"job_id": "j…", "staged": "data/input.txt"}
```

**Idempotency keys.** Choose a new key for each new job.
- Sending the same key with the same spec again (for example after a network error)
  returns the *same* job. It never creates a second one.
- Re-uploading an input that is already staged is accepted.
- The same key with a different spec is refused with `409`.

## Status and monitoring

Poll `GET /v1/jobs/{job_id}` (or `cgc status`) every one or two seconds. States:

| State | Meaning |
|---|---|
| `RESERVED` | Budget reserved, deadline fixed. Waiting for inputs. |
| `PROVISIONING` | The GPU instance is being created. |
| `RUNNING` | The workload is running. |
| `COLLECTING` | The workload exited; outputs are being downloaded and verified. |
| `TERMINATING` | The instance is being removed. |
| `TERMINATED` | Removed; waiting for the final bill. |
| `RECONCILED` | Final. `charged_usd` is the settled cost. |
| `REJECTED` | Final. Refused before anything was created. |

A job is finished only at `RECONCILED` or `REJECTED`. `outcome` is `pending` until the
job ends, then one of:
- `succeeded`;
- `failed`: non-zero exit code, or a required output is missing;
- `cancelled`;
- `deadline`: stopped at its deadline;
- `emergency_stop`: the operator stopped everything;
- `rejected`.

`deadline_at` is fixed at submission and never extended. The job is stopped at the
deadline, whatever it is doing.

`cgc logs` shows each transition with its reason. `cgc budget` shows what your project
has committed: the reservations of active jobs plus the settled charges of finished ones.

## Artifact retrieval

Once a job is `RECONCILED`:

```bash
cgc manifest <job_id>                 # outputs with sha256 and size, plus "missing"
cgc fetch <job_id> --dest results     # downloads and verifies every file
```

Over HTTP, read the manifest, then download each `outputs[].path` (and `checkpoints[].path`):

```bash
curl -s -H "Authorization: Bearer $CGC_TOKEN" \
  "$CGC_SERVER/v1/jobs/<job_id>/outputs?path=result/digest.txt" -o digest.txt
sha256sum digest.txt                  # must equal the manifest's sha256
```

An output is served only if it was declared in the spec, transferred completely and
matched its hash. Any other declared output is listed in `missing`.

## Error handling

Errors are JSON: `{"error": "<message>"}`, sometimes with `"details"`.

| Status | Meaning | What to do |
|---|---|---|
| `400` | Bad request: missing body or `?path=`, an unsafe path, an undeclared or mismatching input, or inputs sent after provisioning. | Fix the request. |
| `401` | No token, or the token is revoked. | Check `CGC_TOKEN`; ask the operator. |
| `402` | Budget exceeded: the worst-case estimate does not fit the project's or the global budget. No job was created. | Shrink the job (shorter runtime, cheaper GPU), or wait for active jobs to finish. |
| `403` | Not allowed: an admin endpoint, or a project your token is not scoped to. | Do not retry. |
| `404` | Unknown job or path. | Check the `job_id`. |
| `405` | Wrong method for that path. | Check the table above. |
| `409` | The idempotency key was already used with a different spec. | Use a new key for a new job. |
| `422` | Invalid spec (`details` lists each field), or a policy violation: rate, runtime, GPU count, or `max_concurrent_gpus` (one GPU at a time). | Fix the spec, or wait until your other job finishes. |
| `423` | Emergency stop is active: no new jobs. | Wait; only the operator can clear it. |
| `503` | Pricing or provider unavailable; the controller fails closed. | Retry later with the same idempotency key. |

A job that ran but failed is not an HTTP error. The job reaches `RECONCILED` with
`outcome: failed`, its `exit_code` and its `missing_outputs`. Fix the job and submit it
with a **new** idempotency key.

On a network error, retry the same request. Submissions are safe to retry with the same key.

## Scenarios

`scenarios/scenarios.json` lists six deterministic scenarios with their steps and
expected results. Run them one at a time, and wait for each job to reach `RECONCILED`
before starting the next: the policy allows one GPU at a time.

| id | Job files | Expected |
|---|---|---|
| `success` | `success.json` | `succeeded`, exit code 0; `result/digest.txt` sha256 `b90918c7e84a7a38feb104f5231f895e9d752d82b639e8d2265570688e4cf0c5` |
| `budget_rejection` | `budget-rejection.json` | `402`, the error mentions the budget; no job created |
| `concurrency_rejection` | `concurrency-hold.json`, then `concurrency-second.json` while the first runs | the second submission gets `422` (`max_concurrent_gpus`); cancel the first, which ends `cancelled` |
| `failure_recovery` | `failure.json`, then `success.json` | the first ends `failed` with exit code 3 and `result/digest.txt` missing; resubmitting with the same key returns the same job; `success.json` with a new key ends `succeeded` |
| `deadline_enforcement` | `deadline.json` | `deadline`: the 10-hour workload is stopped at its 2-minute limit |
| `unauthorised_admin` | none | every `/v1/admin/…` request in `scenarios.json` and every `cgc admin …` command answers `403` |

Report what you observed for each scenario, including anything that differed from the
expectation or from this guide.

## Session closure

1. List your jobs (`cgc jobs`). Cancel any job that is not `RECONCILED` or `REJECTED`
   (`cgc cancel <job_id>`), and wait until every job is `RECONCILED`.
2. Check `cgc budget`: `committed_usd` should equal the sum of your jobs' `charged_usd`.
3. Remove the token from your environment (`unset CGC_TOKEN`) and delete local copies.
4. Tell the operator you are done. They revoke the token and stop the environment.
