# Job lifecycle and recovery

```
RESERVED ──▶ PROVISIONING ──▶ RUNNING ──▶ COLLECTING ──▶ TERMINATING ──▶ TERMINATED ──▶ RECONCILED
    │              │              │                           ▲
    └──────────────┴──────────────┴── cancel / deadline / ────┘
         (RESERVED goes straight to TERMINATED: nothing was created)
```

| State | Entered when | What the scheduler does next |
|---|---|---|
| RESERVED | `submit` authorized the job and reserved budget, in one transaction | waits for verified inputs, then records the provisioning intent |
| PROVISIONING | intent committed (owned name `cgc-<install>-<job>-i`) | lists owned resources. It adopts what exists, otherwise records `create_requested_at` and calls create once |
| RUNNING | the owned instance reports `running` | uploads inputs, starts the workload, polls until it exits |
| COLLECTING | the workload exited | downloads declared outputs, verifies their sha256, writes them atomically |
| TERMINATING | finished, failed, cancelled or deadline | terminates every tracked instance and deletes temporary volumes; waits for the provider to confirm |
| TERMINATED | the provider confirms every resource is gone | collects billing statements; holds the reservation until all are final |
| RECONCILED | the final charge is recorded and the reservation settled | — |

## Ambiguous creates

1. The intent (`create_requested_at`, `create_attempts`) is committed **before** the provider call.
2. If the call times out or the process dies, the outcome is unknown. The scheduler
   never retries straight away. It lists resources by the job's owned name.
3. If nothing is visible after the provider's consistency window (`consistency_seconds`),
   the resource is confirmed absent and one more create is allowed. The default is
   `max_create_attempts` = 2.
4. If more than one resource with the job's name exists (for example after a late
   appearance), the extras are terminated, and every one of them is billed to the job.

## Crash recovery

Each transition is an `UPDATE jobs SET state = ? WHERE job_id = ? AND state = ?`. A
crash before commit leaves the old state, and the step is redone. Every provider
operation in a step is idempotent: create is guarded by listing, and terminate, start,
upload and download can be repeated safely. `faults.CRASH_POINTS` lists every injection
point, and `tests/acceptance/test_issue3_lifecycle.py` crashes at each one and recovers
in a fresh process state.

## Simulator

`providers/simulator.py` is a separate, explicit provider with a virtual clock and no
network access. Its state (resources, faults, clock) lives in one SQLite file, so a
supervisor in another process sees the same world. Faults:
`ambiguous_create`, `ambiguous_create_lost`, `ambiguous_create_hidden`,
`duplicate_create`, `create_fail`, `terminate_fail`, `delete_volume_fail`, `outage`,
`billing_unavailable`, `read_fail` and `leave_volume`.
