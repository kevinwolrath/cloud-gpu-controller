# RunPod capability assessment

Sources: the official REST API v2 OpenAPI document and the docs in
[`runpod/docs`](https://github.com/runpod/docs): `api-reference-v2/openapi.json`,
`api-reference-v2/rate-limits.mdx`, `pods/pricing.mdx`, `storage/network-volumes.mdx`
and `accounts-billing/billing.mdx`. They were read for this assessment in December 2026.
No request was sent to RunPod.

## API used

| Need | Endpoint | Notes |
|---|---|---|
| GPU discovery and prices | `GET /v2/catalog/gpus?product=POD` | `price.secure` / `price.community` are USD per GPU-hour; `maxCount` per cloud. A zero or missing price means no offer, so estimates fail closed. |
| Balance and billing mode | `GET /v2/billing/balance` | `balanceAmount` (USD) and `billingMode` (`PREPAID` / `POSTPAID`). |
| Create | `POST /v2/pods` | `201` Pod, or `202` QueuedPod. We never send `queue`, and a `202` is cancelled via `DELETE /v2/queued-pods/{id}`. |
| List | `GET /v2/pods`, `GET /v2/network-volumes` | Cursor pagination (`pagination.nextCursor`/`hasNextPage`), bounded to `max_pages`. |
| Inspect | `GET /v2/pods/{id}`, `GET /v2/network-volumes/{id}` | A `404` means gone. |
| Terminate | `DELETE /v2/pods/{id}`, `DELETE /v2/network-volumes/{id}` | Idempotent. The owner name is checked before every call. |
| Charges | `GET /v2/billing/pods?podId=`, `GET /v2/billing/network-volumes?networkVolumeId=` | Hourly buckets; `totalAmount` per record. |

## Prepaid behaviour (from the billing docs)

- On a **prepaid** account, new pods and workers are refused once the balance runs out.
  When the balance reaches $0, all running pods are stopped automatically. Pods without
  a network volume are terminated, and pods with one are stopped with their data kept.
- **Auto-pay** reloads the balance from a saved card when it falls below a threshold,
  at most once per hour. **The API does not expose whether auto-pay is on**, so the
  administrator must confirm it is off. Issue #7 (REQ-25) requires that confirmation.
- **Postpaid** accounts are invoiced, so a low balance does not stop them. The adapter
  reports `billingMode`, and the live gate in #7 must refuse `POSTPAID` unless the
  administrator explicitly accepts it.

## Storage charges

| Storage | Rate | Notes |
|---|---|---|
| Container disk | $0.10/GB/month, per second while running | Erased when the pod stops. This is the only disk jobs use by default. |
| Volume disk | $0.10/GB/month running, **$0.20/GB/month stopped** | Survives stop. **Not used.** A stopped pod with a volume disk keeps billing. |
| Network volume | $0.07/GB/month (<1 TB), $0.05 beyond, billed hourly | Independent of pods. Used only for `temp_volume_gb > 0` jobs, created per job and deleted at termination. |

Storage prices are **not** in the API. The administrator puts them in
`storage_rates_file` with an `as_of` date (see
[examples/runpod-storage-rates.example.json](../../examples/runpod-storage-rates.example.json)).
Rates older than `pricing.max_storage_rate_age_seconds` make estimates fail closed.

## Credentials (REQ-40)

Verified against `runpod/docs` (commit `44e94b8`, read 2026-12-15): `get-started/api-keys.mdx`,
`get-started/manage-accounts.mdx`, `api-reference-v2/openapi.json` and `pods/references/environment-variables.mdx`.
No request was sent to RunPod.

What RunPod actually offers:

| Kind of key | What it can do | Fit |
|---|---|---|
| **All** | Everything the owner can do: create, terminate, billing. | The only self-serve option for the controller. |
| **Restricted** | Per API (REST, GraphQL) and per Serverless endpoint: none, read or read/write. | Cannot narrow *which actions* a key may take on pods. There is **no terminate-only key**. |
| **Read Only** | Reads only. | Lists and billing work. Terminate fails with `403`, so it **cannot** be the supervisor key. |
| Enterprise custom roles | Per-resource Create/Delete permissions for organization members. A key acts with its owner's role. | The only way to stop the supervisor's key from creating. Needs an organization with custom roles. |

- There is **no endpoint that reports a key's permissions**. `GET /v2/account` returns only
  `{id, email}`. `cgc admin check-credentials` checks what can be checked with free
  read-only calls: both keys valid (`401` otherwise), both can list pods and network volumes,
  the controller can read billing, both belong to the same account. It **cannot** verify
  create or terminate permission without creating a resource, and says so
  (`write_permission_verifiable: false`). Like every RunPod call, it only runs with the
  three live gates open.
- `401` means the key is invalid or revoked; `403` means a valid key that lacks permission.
  Both raise `AuthorizationError`. They are **never retried**: the job fails at once and a
  critical alert says "lacks permission" (create) or names the resource the controller or
  watchdog could not terminate.
- The controller and the supervisor (and the watchdog) use **separate keys**
  (`api_key_file`, `supervisor_api_key_file`). Because RunPod cannot make a key
  terminate-only, the adapter itself refuses to create in the `supervisor` role. With an
  organization, give the supervisor's owner a custom role without Create. Rotate the
  supervisor key if the supervisor host is compromised.
- Each pod also receives a pod-scoped `RUNPOD_API_KEY`. Its rights are not documented, so the
  controller does not rely on it, and the pod agent removes it from the workload's environment.
- Key files must not be group- or world-writable, and are read only by administrator processes.

## Lifecycle controls

- `stopAt` on create makes RunPod **stop** the pod at a time we choose. We set it to the
  job deadline plus a grace period, as a provider-side backstop. It stops, but does not
  terminate, so a volume disk would keep billing. That is why jobs never use a volume disk.
- `DELETE /v2/pods/{id}` terminates permanently. Terminated pods leave the listing.

## Unsupported or limited capabilities

| Capability | Status | Consequence |
|---|---|---|
| Idempotency keys on create | **Not supported** | Ambiguity is resolved by listing the deterministic owned name, never by retrying. |
| Tags at create time | Not supported (tags attach after create) | Ownership comes from the pod **name** prefix `cgc-<install_id>-`. Tags are not used. |
| Reading auto-pay state | Not supported | Needs administrator confirmation (#7). |
| Storage prices | Not in the API | Administrator-maintained file with staleness check. |
| Billing finality | No explicit "final" flag | A statement is treated as final only once the pod is gone *and* `billing_settle_seconds` (default 3600) have passed since termination. No records at all is never treated as a zero cost. |
| File transfer and workload start | Not in the pod API | Provided by the controller's own pod agent behind RunPod's HTTP proxy (below). Without `channel_secret_file`, RunPod jobs are refused at submission. |
| Rate limits | Per-user `minute`/`hour`/`day` windows, `429` with `Retry-After` | Reads retry with capped backoff. Creates are never retried. |

## Workload channel (REQ-37, REQ-38)

RunPod has no API for copying files into a pod or starting a command in it. The controller ships
its own small agent (`agent/pod_agent.py`, standard library only, Python 3.8 or later) in
the create request and talks to it through RunPod's HTTP proxy.

- **Create body.** `entrypoint: [agent_python, "-c", BOOTSTRAP]`, `cmd: []`, `ports: ["8000/http"]`,
  `restarts: {policy: NEVER, terminateOnExit: true}` and `stopAt`. The agent travels
  compressed in env `CGC_AGENT_CODE` with its SHA-256 in `CGC_AGENT_SHA256`. The bootstrap
  refuses to start if the hash does not match. The whole body stays under RunPod's
  102 400-byte limit. The image must contain `agent_python` (`python3` by default).
- **Proxy.** `https://<podId>-8000.proxy.runpod.net`. HTTPS only, publicly reachable,
  Cloudflare cuts requests at 100 seconds (`524`), so requests time out at 90 seconds and
  transfers move in chunks (`transfer.chunk_bytes`).
- **Authentication.** Every request carries `Bearer HMAC-SHA256(channel secret, pod name)`.
  The secret never leaves the controller host; a token is good for one pod only. The agent
  compares tokens in constant time.
- **Inputs.** `PUT /v1/inputs?path=&offset=` appends a chunk at the offset the agent holds,
  so an interrupted upload resumes where it stopped. `POST /v1/inputs/commit` checks size and
  SHA-256 before publishing the file. A mismatch deletes the partial file (`422`). It is
  re-uploaded at most `transfer.max_attempts` times, then the job fails without running.
- **Start and status.** `POST /v1/start` runs the job's command (cwd `/job/work`, inputs in
  `/job/inputs`, outputs in `/job/outputs`). `GET /v1/status` reports the exit code and a
  manifest of outputs with sizes and SHA-256.
- **Outputs and checkpoints.** `GET /v1/outputs?path=&offset=&length=` reads one chunk at a time, so an interrupted download resumes at the bytes already held.
  Every file is checked against the manifest's SHA-256 before it is kept. Checkpoints are
  retrieved the same way while the job runs.
- **Lifetime.** The agent exits at the job deadline, at `start_by` if no workload has
  started (the startup timeout), or on `POST /v1/shutdown` once outputs are collected.
  `terminateOnExit` makes RunPod **terminate** the pod when the agent exits. That is a third
  backstop besides the controller and the watchdog, and it does not depend on the controller host.

## Live mode

`providers/factory.py` refuses to build the RunPod provider unless **all** of these hold:

1. `provider.runpod.live_enabled: true` in the administrator config;
2. `live_mode_enabled: true` in the policy;
3. `CGC_ALLOW_LIVE=1` in the process environment.

The real transport also checks (3) on every request. CI sets none of them.
