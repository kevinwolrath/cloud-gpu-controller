# Current state

Updated at the end of every issue. See [checkpoints/CURRENT.json](checkpoints/CURRENT.json).

| Issue | Title | Status | Evidence |
|---|---|---|---|
| #1 | Foundation: repository, architecture and job contract | **done** | [evidence/issue-1](evidence/issue-1/README.md) |
| #2 | Budget ledger and policy enforcement | **done** | [evidence/issue-2](evidence/issue-2/README.md) |
| #3 | Offline simulator and durable job lifecycle | **done** | [evidence/issue-3](evidence/issue-3/README.md) |
| #4 | RunPod adapter and capability assessment | **done** | [evidence/issue-4](evidence/issue-4/README.md) |
| #5 | Independent supervisor and emergency stop | **done** | [evidence/issue-5](evidence/issue-5/README.md) |
| #6 | Container workloads, artifacts and checkpoints | **done** | [evidence/issue-6](evidence/issue-6/README.md) |
| #7 | Controlled live benchmark and safety gate | **blocked: needs owner approval** | — |
| #8 | Project integration, dashboard and public release | not started | — |

## What exists

- `schema.py` (job contract v1), `policy.py`, `config.py` (admin config), `money.py`.
- `ledger.py`, `pricing.py`, `estimate.py`, `budget.py`: fail-closed budgeting with idempotent authorization.
- `service.py`, `routes.py`, `client.py`, `tokens.py`: an authenticated HTTP boundary with admin and agent roles.
- `jobs.py`, `scheduler.py`, `lifecycle.py`, `faults.py`: the durable lifecycle, see [docs/lifecycle.md](docs/lifecycle.md).
- `providers/runpod.py`: the RunPod v2 adapter, see [docs/providers/runpod.md](docs/providers/runpod.md).
- `providers/simulator.py`: the explicit offline provider. `providers/factory.py`: provider selection and live-mode gate.
- `supervisor.py`, `leases.py`, `emergency.py`: the independent supervisor (restricted credential, durable lease, orphan sweep) and the emergency stop. See [docs/operations.md](docs/operations.md).
- `runtime.py` (isolated Docker runtime), `transfer.py` (resumable, bounded, hash-verified transfers), job manifests and checkpoints. See [docs/job-spec.md](docs/job-spec.md).
- CLI `cgc`: validate, secrets scan, estimate, submit, status, logs, cancel, budget, fetch, serve, admin ... (including emergency-stop, emergency-clear and alerts), supervisor run/status/emergency-stop/emergency-clear

Frozen-test amendments (test-code defects only, assertions unchanged) are logged in [tests/acceptance/AMENDMENTS.md](tests/acceptance/AMENDMENTS.md).

## Known limitations (input for #7)

- RunPod pods have no file API, so jobs are refused at submission on RunPod (`supports_workload_channel = False`). Live runs need a data channel design first, for example a per-job transfer agent behind RunPod's HTTP proxy.
- The supervisor shares the controller's SQLite database, so it runs on the same server host as a separate process.
- Nothing has been exercised against a live provider.
