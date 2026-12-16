# Architecture

## Components

| Component | Runs as | Holds | Purpose |
|---|---|---|---|
| Controller service (`cgc serve`) | administrator account, on a machine the agent does not control | controller DB, policy, provider credential | Authenticated HTTP API, budget ledger, job scheduler |
| Supervisor (`cgc supervisor run`) | separate process; deploy on a separate host from the agent's laptop | controller DB, restricted provider credential (list, terminate, delete, billing) | Deadline enforcement, orphan sweep, emergency stop, alerts |
| Agent client (`cgc submit`, `status`, ...) | the agent (AI or script) | an agent bearer token only | Submits jobs, reads status and logs, cancels its own jobs |
| Provider adapters | inside controller/supervisor | none of their own | `simulator` (offline, explicit) and `runpod` (live, disabled by default) |

## Trust domains

**Administrator domain.** It owns `admin-config.json`, the policy file, the controller
database, the provider credential files and the supervisor process. Only the
administrator can:

- change the policy, budgets and rate, runtime and GPU limits;
- approve storage or model-cache exceptions;
- enable live mode, trigger or clear the emergency stop, and mint tokens.

**Agent domain.** It has one agent token, scoped to one or more projects. Through the
service it can estimate, submit, read status and logs, and cancel jobs in its own
projects. It never receives provider credentials: they are loaded only inside the
controller and supervisor processes and are never returned by any endpoint.

**Workload domain.** This is the container a job runs. It gets only its declared inputs
and environment, plus a writable outputs directory. It gets no controller token, no
provider credential and no route to admin endpoints.

## Money

All amounts are integer micro-dollars. Budgets are enforced in one SQLite transaction
(`BEGIN IMMEDIATE`), so two concurrent reservations cannot both pass a limit. A job's
reservation has separate lines for compute, storage and overhead. It is held until
termination *and* final billing are confirmed.

## Job lifecycle

`SUBMITTED → RESERVED → PROVISIONING → RUNNING → COLLECTING → TERMINATING → TERMINATED → RECONCILED`

A job refused before it reserves anything goes to `REJECTED`. Each transition is written
to the database before the next provider call, so a crash at any point resumes from the
stored state. See `src/cloud_gpu_controller/lifecycle.py`.

## Storage policy (REQ-33 to REQ-36)

- Persistent cloud storage and persistent model caches are disabled by default.
- Only job-required inputs are uploaded.
- Required outputs and checkpoints are retrieved and hash-verified before a normal
  termination. On a deadline or failure, the job terminates regardless and reports the
  missing outputs.
- Every job-owned billable resource, volumes included, is reconciled after termination.
  Temporary job-owned storage is deleted. Unrelated resources are never touched.
- Local assets and checkpoints remain authoritative.
