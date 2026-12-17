# Operations: supervisor, watchdog, emergency stop and failure handling

This page covers running the controller safely: where each process runs, what the supervisor does, how to use the emergency stop, and what happens when the provider fails.

## Failure domains

| Component | Runs on | If it dies |
|---|---|---|
| Agent / client (`cgc submit`, HTTP calls) | the agent's machine or laptop | Nothing billable depends on it. Jobs keep their deadlines. |
| Controller (`cgc serve`): API and scheduler | an always-on server host | The supervisor keeps enforcing deadlines and cleaning up. A restarted controller resumes every job from its durable state. |
| Supervisor (`cgc supervisor run`) | the same server host (it shares the SQLite database), as a separate process | The controller still enforces deadlines. A standby supervisor takes over when the lease expires. The provider-side `stop_at` remains as a last line of defence. |
| Watchdog (`cgc watchdog run`) | a **separate host**, with its own database and its own provider key | The controller and the supervisor still enforce deadlines. If `watchdog.required`, nothing new is provisioned until it is back. |
| Pod agent (RunPod) | inside each pod | It exits at the deadline, or at the startup timeout if no workload started. `terminateOnExit` then terminates the pod. |
| Provider-side stop (`stop_at` = deadline + teardown grace) | the provider | See "Provider outage" below. |

The agent holds only a bearer token for the controller API. It holds no provider credential, cannot change policy, and cannot set or clear the emergency stop.

## Supervisor

`cgc supervisor run --config admin-config.json` runs supervision rounds every `supervisor.poll_seconds` seconds. It needs **no service token** and never calls the controller API. It reads the controller database and uses the provider with a **restricted** credential:

- **RunPod:** `provider.runpod.supervisor_api_key_file`. Use a separate key. RunPod cannot make a key terminate-only (see [runpod.md](providers/runpod.md#credentials-req-40)); a Read Only key cannot terminate, so it does not work. The adapter's `supervisor` role refuses every create before any request is sent. If no supervisor key is configured, the supervisor refuses to start; it never falls back to the controller's key.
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


## Independent watchdog

The supervisor shares the controller's host and database, so it cannot help when that host
is lost. The watchdog (REQ-42) can: it runs on **another host**, with **its own database**
and **its own provider key**, and knows about jobs only through what the controller told it
**before** creating anything.

- **Registration before spending.** Before each create, the controller registers
  `(job_id, deadline_at)` with the watchdog (`POST /v1/watchdog/jobs`). With
  `watchdog.required: true`, a job whose registration fails is not provisioned. It is
  retried, and never created unprotected. A registered deadline can be **shortened but
  never extended**: an attempt is refused with `409`.
- **Enforcement.** Each round (`supervisor.poll_seconds`), the watchdog lists the
  installation's resources (`cgc-<install_id>-…`) with its own key and removes:
  - a registered job's resources at `deadline + scheduler.teardown_grace_seconds`;
  - a resource no job registered, after `supervisor.orphan_grace_seconds`;
  - a released job's resources still present `watchdog.release_grace_seconds` after release;
  - everything of this installation, at once, under the watchdog's own emergency stop.
  Resources of other installations, or without the prefix, are never touched. Permission
  failures (`401`/`403`) raise a critical alert once and are not retried in a tight loop.
- **Controller heartbeat.** The controller posts a heartbeat each round. If it goes silent
  while jobs are registered, the watchdog raises an alert; enforcement does not depend on it.
- **Release.** After a job is TERMINATED and reconciled, the controller releases it.
- **Lease.** Several watchdogs may share one watchdog database; only the holder of the
  `watchdog` lease acts.

### Set up

On the watchdog host, use an administrator config with the **same `install_id`** as the
controller, a `database` of its own, `provider.runpod.supervisor_api_key_file`, and:

```json
"watchdog": {"token_file": "secrets/watchdog.token", "listen_host": "127.0.0.1", "listen_port": 8766}
```

On the controller host, add the URL and the same token:

```json
"watchdog": {"url": "http://127.0.0.1:8766", "token_file": "secrets/watchdog.token", "required": true}
```

- Create the token once with `cgc admin gen-secret secrets/watchdog.token` and copy it to
  both hosts (mode 600). Requests carry it as a bearer token, compared in constant time.
- The client accepts plain `http` only to a loopback address. Between hosts, use an SSH
  tunnel (`ssh -N -L 8766:127.0.0.1:8766 watchdog-host`) or a TLS reverse proxy and an
  `https` URL. Never expose the watchdog port directly.
- Install [`deploy/systemd/cgc-watchdog.service`](../deploy/systemd/cgc-watchdog.service).
- `cgc watchdog status --config …` shows the lease, the registered jobs, the controller
  heartbeat and unresolved resources. `cgc watchdog emergency-stop --reason …` removes every
  resource of the installation at the next round, even while the controller host is down.

## Controller host failure

If the controller host is lost (with its database, supervisor and keys):

1. **Spending is still bounded.** The watchdog terminates every registered job at its
   deadline plus the teardown grace, and removes unregistered resources after the orphan
   grace. On RunPod, each pod's agent also exits at the deadline, and `terminateOnExit`
   terminates the pod. `stopAt` is the last line of defence.
2. **Stop new work if needed.** `cgc watchdog emergency-stop --reason "controller host lost"`
   removes everything at once, giving up the running jobs.
3. **Restore** the controller on a new host (below) and start it. It resumes every job from
   the restored state. A job still running is collected, terminated and settled as usual; a
   job the watchdog already removed is reconciled from the provider's billing records.
4. Rotate the controller's provider key and service tokens if the old host may be compromised.

## Backup and Restore

- `cgc admin backup --config admin-config.json /backups/controller-$(date +%F-%H%M).db`
  writes a consistent copy of the live database (SQLite online backup, mode 600). It is safe
  while the controller runs. [`deploy/systemd/cgc-backup.service`](../deploy/systemd/cgc-backup.service)
  and `cgc-backup.timer` take one every 15 minutes. Copy backups off the host.
- **Restore:** on the new host, install the same version, copy the administrator directory
  (config, policy, keys, channel secret, watchdog token) and put the backup in place as the
  `database` file. Remove any stale `-wal`/`-shm` files next to it, then start
  `cgc serve` and `cgc supervisor run`.
- Artifacts downloaded before the backup are not in it. Outputs still on a live pod are
  downloaded again after the restore; outputs of a pod already gone are lost.
- What happened since the backup: jobs submitted after it are unknown to the restored
  controller. Their resources are orphans, which the supervisor and the watchdog remove.
  Their reservations are lost with them, so check the provider's billing for that window.

## Pilot environment for an external agent

`scripts/pilot_env.py` runs a complete, self-contained controller on the simulated provider
for an independent agent to operate ([PILOT_GUIDE.md](../PILOT_GUIDE.md)):

```bash
python scripts/pilot_env.py up --dir ~/cgc-pilot          # loopback, port 8770, 60x simulated time
python scripts/pilot_env.py status --dir ~/cgc-pilot
python scripts/pilot_env.py down --dir ~/cgc-pilot        # revoke the pilot token, stop both processes
```

- `operator/` holds the admin config, policy, database, logs and the administrator token.
  Keep it private.
- `handout/` is everything the agent receives: `connection.json`, `pilot.token`,
  `pilot.env`, the guide, an input file and the scenario jobs.
- The pilot token has the `agent` role and only project `pilot`. Every `/v1/admin/` route
  answers it with `403`. `pilot_env.py revoke` disables it at once.
- `--host 0.0.0.0` exposes the controller to other machines **over plain HTTP**. Use it only
  on a trusted network, or put a TLS proxy or an SSH tunnel in front.
- If `up` fails, it prints the reason with the last lines of the controller or supervisor
  log (a busy port is reported before anything starts). Start again with a new `--dir`.
  `--start-timeout` (default 90 s) allows for slow first starts, such as on Windows with
  antivirus scanning. On Windows the processes leave the caller's job object when the job
  allows it, so a sandbox that ends its job after each command does not stop them.
- The pilot policy (`pilot/policy.json`): project budget $3.00, global $5.00, one GPU at a
  time, live mode off. Scenario files are in `pilot/scenarios/`.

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
