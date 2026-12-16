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
| #9 | RunPod remote execution and artifact transfer (prerequisite for #7) | **done** | [evidence/issue-9](evidence/issue-9/README.md) |
| #10 | Stage 1: standalone application smoke test | **done** | [evidence/issue-10](evidence/issue-10/README.md) |
| #11 | Stage 2: prepare independent AI pilot testing | **environment prepared; the pilot itself has not run** | [evidence/issue-11](evidence/issue-11/README.md) |
| #7 | Controlled live benchmark and safety gate | **prepared; blocked: needs owner approval of live spend** | [examples/live-benchmark](examples/live-benchmark/README.md) |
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
- `agent/pod_agent.py` (stdlib agent inside each RunPod pod) and `providers/runpod_channel.py` (its client over RunPod's HTTP proxy): uploads, start, status, downloads, shutdown. See [docs/providers/runpod.md](docs/providers/runpod.md#workload-channel-req-37-req-38).
- `watchdog.py`: the independent watchdog (own host, database and key; deadlines registered before create, only shortened). `credcheck.py`: read-only credential check. `db.backup_database`. See [docs/operations.md](docs/operations.md).
- `scripts/smoke_app.py`: the application smoke test (separate processes, public CLI and API only; `--install` uses a fresh venv). The simulator clock runs on its own with `provider.simulator.time_scale`.
- `scripts/pilot_env.py`, `pilot/` and [PILOT_GUIDE.md](PILOT_GUIDE.md): the pilot environment for an external agent (restricted token, handout, six scenarios).
- CLI `cgc`: validate, secrets scan, estimate, submit, jobs, status, logs, manifest, whoami, cancel, budget, fetch, serve, admin ... (including emergency-stop, emergency-clear and alerts), supervisor run/status/emergency-stop/emergency-clear, watchdog run/status/emergency-stop/emergency-clear, admin backup/check-credentials/gen-secret/token-revoke

Frozen-test amendments (test-code defects only, assertions unchanged) are logged in [tests/acceptance/AMENDMENTS.md](tests/acceptance/AMENDMENTS.md).

## Known limitations (input for #7)

- Nothing has been exercised against a live provider. The RunPod adapter, agent, proxy
  behaviour and billing were built from the official documentation and tested against the
  offline fixture `tests/fixtures/runpod_cloud.py`.
- RunPod cannot make a key terminate-only (self-serve keys are All, Restricted per API, or
  Read Only). The supervisor and watchdog refuse to create in code; an organization custom
  role is the only provider-side restriction.
- No endpoint reports a key's permissions, so create and terminate rights are only proven
  by the first live run. `cgc admin check-credentials` checks what read-only calls can.
- The image must contain Python 3.8 or newer for the pod agent.
- The supervisor shares the controller's database; the watchdog is the cross-host safeguard.
