# Current state

Updated at the end of every issue. See [checkpoints/CURRENT.json](checkpoints/CURRENT.json).

| Issue | Title | Status | Evidence |
|---|---|---|---|
| #1 | Foundation: repository, architecture and job contract | **done** | [evidence/issue-1](evidence/issue-1/README.md) |
| #2 | Budget ledger and policy enforcement | **done** | [evidence/issue-2](evidence/issue-2/README.md) |
| #3 | Offline simulator and durable job lifecycle | **done** | [evidence/issue-3](evidence/issue-3/README.md) |
| #4 | RunPod adapter and capability assessment | in progress | — |
| #5 | Independent supervisor and emergency stop | not started | — |
| #6 | Container workloads, artifacts and checkpoints | not started | — |
| #7 | Controlled live benchmark and safety gate | **blocked: needs owner approval** | — |
| #8 | Project integration, dashboard and public release | not started | — |

## What exists

- `schema.py` (job contract v1), `policy.py`, `config.py` (admin config), `money.py`.
- `ledger.py`, `pricing.py`, `estimate.py`, `budget.py`: fail-closed budgeting with idempotent authorization.
- `service.py`, `routes.py`, `client.py`, `tokens.py`: an authenticated HTTP boundary with admin and agent roles.
- `jobs.py`, `scheduler.py`, `lifecycle.py`, `faults.py`: the durable lifecycle, see [docs/lifecycle.md](docs/lifecycle.md).
- `providers/simulator.py`: the explicit offline provider. `providers/factory.py`: provider selection and live-mode gate.
- CLI `cgc`: validate, secrets scan, estimate, submit, status, logs, cancel, budget, serve, admin ...
