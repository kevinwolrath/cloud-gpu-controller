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

## Credentials

- API keys are sent as `Authorization: Bearer`. A key can be scoped when it is created,
  and the API answers `403` when a key lacks a scope.
- The controller and the supervisor use **separate keys**
  (`api_key_file`, `supervisor_api_key_file`). The adapter in the `supervisor` role
  refuses to create. Give the supervisor key the narrowest scopes RunPod offers that
  still allow listing, terminating, deleting volumes and reading billing.
- Key files must not be group- or world-writable, and are read only by administrator
  processes.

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
| File transfer and workload start | **Not provided by the pod API** | `supports_workload_channel = False`: jobs are refused at submission, before anything is reserved or created. If a job ever reaches RUNNING without a channel, the scheduler fails it after 10 minutes instead of running to the deadline. A data channel for pods (for example a per-job transfer agent behind RunPod's HTTP proxy) is a prerequisite for #7. |
| Rate limits | Per-user `minute`/`hour`/`day` windows, `429` with `Retry-After` | Reads retry with capped backoff. Creates are never retried. |

## Live mode

`providers/factory.py` refuses to build the RunPod provider unless **all** of these hold:

1. `provider.runpod.live_enabled: true` in the administrator config;
2. `live_mode_enabled: true` in the policy;
3. `CGC_ALLOW_LIVE=1` in the process environment.

The real transport also checks (3) on every request. CI sets none of them.
