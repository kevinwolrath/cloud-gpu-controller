# Threat model

Scope: the controller, the supervisor, the agent client, provider adapters and job
workloads. The aim is to make unbounded or unexpected cloud spend and credential
exposure impossible from the agent side, and recoverable from controller failures.

## Assets

1. Money: the provider balance and any linked payment method.
2. Provider credentials, such as a RunPod API key.
3. The policy and the ledger (budgets, reservations, charges).
4. Job inputs, outputs and checkpoints. The local copies are authoritative.
5. Unrelated resources in the same provider account.

## Actors

| Actor | Trust | Capabilities |
|---|---|---|
| Administrator | trusted | everything; owns files and processes |
| Agent (AI/script) | untrusted but authenticated | agent API for its projects |
| Workload container | untrusted | its sandbox only |
| Provider | semi-trusted | may time out, return ambiguous results or have outages |
| Network attacker | untrusted | none beyond TLS-protected provider traffic |

## Threats and mitigations

| # | Threat | Mitigation | Test |
|---|---|---|---|
| T1 | Agent raises its own limits | Policy is admin-owned and loaded from an admin path; no agent endpoint writes it; admin endpoints need an admin token | REQ-09 |
| T2 | Agent reads provider credentials | Credentials are loaded only in controller/supervisor; never serialised; responses are scanned in tests | REQ-09 |
| T3 | Concurrent submissions overspend | Integer ledger, `BEGIN IMMEDIATE` reservation against project and global limits | REQ-05 |
| T4 | Stale or unknown prices | Price age checked against policy; unknown GPU or storage price fails closed | REQ-08 |
| T5 | Retries extend runtime or double-reserve | Idempotency key; retries reuse the original deadline and reservation | REQ-07, REQ-11 |
| T6 | Ambiguous create duplicates instances | Create intent recorded first; deterministic owned name; reconcile by listing; no blind retry | REQ-11, REQ-15 |
| T7 | Controller or client crash leaves instances running | Independent supervisor with a durable lease enforces deadlines; provider-side `stopAt` as backstop | REQ-12, REQ-17, REQ-18 |
| T8 | Cleanup deletes unrelated resources | Ownership prefix check on every destructive call | REQ-19, REQ-36 |
| T9 | Termination fails silently | Retries plus alerts; the reservation is kept until termination is confirmed | REQ-20 |
| T10 | Workload exfiltrates secrets or calls admin API | Clean environment, no network (`--network none`), no tokens mounted | REQ-24 |
| T11 | Malicious artifact paths overwrite host files | Strict relative paths, resolved-path containment, symlink refusal | REQ-02, REQ-22 |
| T12 | Output collection used to stall termination | Collection is bounded by the original deadline | REQ-23 |
| T13 | Idle persistent storage bills forever | Persistent storage/cache disabled by default; volumes reconciled and deleted | REQ-33, REQ-35 |
| T14 | Secrets committed to the public repo | Scanner in CI and tests; `.gitignore` for local state | REQ-04 |
| T16 | Someone on the internet reaches a pod's agent through the public RunPod proxy | Per-pod token HMAC(channel secret, pod name), constant-time check; the secret stays on the controller host; strict paths, no symlinks; the agent exits at the deadline | REQ-37 |
| T17 | The workload or image reads the controller's credentials | The pod gets no provider key or channel secret, only its own pod token; the agent removes its variables and `RUNPOD_API_KEY` from the workload environment | REQ-37 |
| T18 | Corrupted or truncated transfers | Inputs and outputs are verified by sha256 before use; bounded retries; partial files deleted | REQ-38 |
| T19 | The controller host is lost with jobs running | Deadlines registered with an independent watchdog (own host, database and key) before any create; deadlines can only be shortened; agent exit plus `terminateOnExit` | REQ-42 |
| T20 | A key lacks a permission, or is invalid | `401`/`403` are never retried: the job fails and a critical alert names the problem; `cgc admin check-credentials` | REQ-40 |
| T15 | Provider outage during termination | Supervisor keeps retrying, alerts, and keeps the reservation; the provider `stopAt` limits damage | REQ-20; documented in docs/operations.md |

## Residual risks

- Provider-side billing granularity and delays: charges are reconciled only once the
  provider reports them; until then the reservation is held.
- If both the supervisor host and the provider API are unavailable, nothing can
  terminate an instance until one recovers. The provider-side automatic stop (`stopAt`)
  is the last backstop. It only *stops* a pod, and a stopped pod still bills for any
  volume disk, so jobs use container disk only.
- The pod's channel token is in the pod's environment (`CGC_AGENT_TOKEN`, removed from
  the workload's own environment). Anyone who can read the pod's settings in the RunPod
  console can read it. It is valid for that pod only and lets them upload inputs, read
  outputs or stop the pod; it gives no access to the account or other pods.
- RunPod keys cannot be made terminate-only without an organization's custom roles, so the
  supervisor and watchdog keys can usually create too. The code refuses to create in those
  roles, but a stolen key would not.
- An administrator can enable live mode or approve storage exceptions. Those actions
  are audited, not prevented.
