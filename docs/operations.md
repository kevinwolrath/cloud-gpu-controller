# Operations: supervisor, emergency stop and failure handling

This page covers running the controller safely: where each process runs, what the supervisor does, how to use the emergency stop, and what happens when the provider fails.

## Failure domains

| Component | Runs on | If it dies |
|---|---|---|
| Agent / client (`cgc submit`, HTTP calls) | the agent's machine or laptop | Nothing billable depends on it. Jobs keep their deadlines. |
| Controller (`cgc serve`): API and scheduler | an always-on server host | The supervisor keeps enforcing deadlines and cleaning up. A restarted controller resumes every job from its durable state. |
| Supervisor (`cgc supervisor run`) | the same server host (it shares the SQLite database), as a separate process | The controller still enforces deadlines. A standby supervisor takes over when the lease expires. The provider-side `stop_at` remains as a last line of defence. |
| Provider-side stop (`stop_at` = deadline + teardown grace) | the provider | See "Provider outage" below. |

The agent holds only a bearer token for the controller API. It holds no provider credential, cannot change policy, and cannot set or clear the emergency stop.

## Supervisor

`cgc supervisor run --config admin-config.json` runs supervision rounds every `supervisor.poll_seconds` seconds. It needs **no service token** and never calls the controller API. It reads the controller database and uses the provider with a **restricted** credential:

- **RunPod:** `provider.runpod.supervisor_api_key_file`. Use a separate key, ideally one scoped to manage pods and volumes only. The adapter's `supervisor` role refuses every create before any request is sent. If no supervisor key is configured, the supervisor refuses to start; it never falls back to the controller's key.
- **Simulator:** `role="supervisor"`. Every create is refused.

So nothing the supervisor does can create or duplicate a resource. In each round it:

1. **Enforces stop conditions.** It moves overdue, cancelled or emergency-stopped jobs to TERMINATING, or straight to TERMINATED if nothing was provisioned. This needs no provider call, so it works during an outage.
2. **Tears down and reconciles.** It uses the same code as the controller. Every transition is a conditional `UPDATE … WHERE state = ?`, so the controller and the supervisor can never both apply one step.
3. **Deletes expired persistent storage.** An approved persistent volume is kept only while its approval lasts. After that it is deleted, and its storage is billed until the deletion.
4. **Sweeps for orphans.** An orphan is a resource with this installation's prefix `cgc-<install_id>-` whose job is unknown, or whose job is already reconciled.
   - An unknown job's resource is removed after `orphan_grace_seconds`.
   - A resource of a reconciled job is removed at once, with a critical alert, because its charges are not covered by a reservation.
   - Under an emergency stop there is no grace.
   - Resources of active jobs are left to the job's own lifecycle, which may adopt them after an ambiguous create.
   - Resources without the prefix, or with another installation's prefix, are never touched.
   - Every orphan is recorded in the `orphans` table.

### Lease

There can be several supervisors (for example a standby), but only the holder of the durable `supervisor` lease (`leases` table) acts:

- The holder renews the lease at the start of every round and **re-checks it before every job**. A supervisor that was paused or replaced therefore stops acting immediately ("fencing").
- After a crash the lease expires after `supervisor.lease_seconds`, and a standby takes over.
- Lease times use the host's wall clock.
- The controller writes a `controller` heartbeat each scheduler round. If it goes stale while jobs are active, the supervisor raises a warning alert.

### Install as a service

Example units are in [`deploy/systemd/`](../deploy/systemd/), and each unit file explains how to install it. Keep the config, database, policy and key files readable only by the service user (mode 600 or 700). The controller refuses group- or world-writable policy files.

`cgc supervisor status --config …` shows:

- the emergency stop state;
- the lease and the controller heartbeat;
- active jobs, held reservations and unresolved orphans;
- the count of unacknowledged alerts.

## Emergency stop

An emergency stop blocks all spending immediately. While it is set:

- new submissions are refused with HTTP 423;
- no job is provisioned, and the scheduler re-checks the stop right before it sends any create;
- every job holding resources is terminated with outcome `emergency_stop`;
- every managed orphan is terminated;
- resources this installation does not own are untouched;
- approved persistent volumes are kept so their data survives (see the table below).

How to set and clear it:

| Where | Set | Clear |
|---|---|---|
| Admin API | `POST /v1/admin/emergency-stop {"reason": "…"}` | `DELETE /v1/admin/emergency-stop` |
| Admin CLI | `cgc admin emergency-stop --reason "…"` | `cgc admin emergency-clear` |
| Supervisor host, with the controller down | `cgc supervisor emergency-stop --config … --reason "…"` | `cgc supervisor emergency-clear --config …` |

Each change is written to the audit log and raises a critical alert. Agent tokens get HTTP 403. Jobs that were stopped still reconcile their final charges. Their reservations stay held until the provider's billing is final.

| Resource under emergency stop | Action |
|---|---|
| Instance of an active job | terminated |
| Temporary volume of an active job | deleted |
| Approved persistent volume (approval still valid) | **kept** (data preserved; reported by `status`) |
| Managed orphan (any age) | terminated or deleted |
| Unmanaged or other-installation resource | never touched |

## Termination failure and alerts

If the provider refuses a termination or does not confirm it, the controller and the supervisor retry every round. This covers simulator faults `terminate_fail` and `outage`, and `leave_volume`, where a delete is acknowledged but the volume stays. In that case:

- after `scheduler.termination_alert_after` (controller) or `supervisor.termination_retry_limit` (supervisor) failed rounds, a **critical alert** is written to the `alerts` table and to the JSON-lines file `alerts.file`;
- the job stays in TERMINATING, and **its reservation stays held**, counted against the project and global budgets, until the provider confirms every resource is gone and its billing is final.

Forward `alerts.jsonl` to a pager or mail with your log shipper. `cgc admin alerts` lists unacknowledged alerts.

## Provider outage: risks and mitigations

| Risk | What happens | Mitigation |
|---|---|---|
| Provider API unreachable while jobs run | Deadlines still move jobs to TERMINATING (no provider call needed), but nothing can be terminated. The supervisor alerts after `termination_retry_limit` failed listings or terminations. | The provider-side `stop_at` (deadline + teardown grace) stops compute on the provider itself where supported. Reservations stay held. Retries continue until the API is back. |
| Outage longer than the teardown grace | Compute may run until `stop_at`. Disk and volumes keep billing until deleted. | The reservation covers the estimate. The administrator watches critical alerts and can terminate from the provider console. Reconciliation picks up the real charges afterwards. |
| API accepts a request but loses the response (ambiguous create) | Not retried. The controller reconciles by listing owned names. It recreates only after the consistency window, with the resource confirmed absent, and at most `max_create_attempts` times. | A resource that appears later is removed before settlement or by the orphan sweep (critical alert). |
| Billing endpoint unavailable | The job stays TERMINATED with its reservation held. | Settles automatically once final billing is readable. |
| Provider deletes are acknowledged but not applied | Removal is verified by reading the resource back. Unconfirmed removal counts as a failure. | Alert and held reservation, as above. |
| Supervisor host down | The controller enforces deadlines itself. The provider `stop_at` remains. | Run a standby supervisor. Monitor the lease in `cgc supervisor status`. |
| Controller and supervisor both down | Only the provider-side `stop_at` limits compute. Storage keeps billing. | Restart either process. Both resume from the durable state. |
| Controller database lost | Jobs are unknown. Managed resources become orphans. | A supervisor started on a fresh database removes them after the grace period. Back up the database. |

Live mode stays off by default (see [runpod.md](providers/runpod.md)). None of these paths has run against a live provider yet. Issue #7 covers live validation and needs explicit owner approval.
