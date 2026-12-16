# cloud-gpu-controller

A small controller that runs short, disposable GPU jobs on a cloud provider without
letting an automated agent overspend. Budgets, deadlines and cleanup are enforced by
administrator-owned processes. The agent that submits work is not trusted with any of
them.

**Status:** offline development. Live provisioning is disabled by default. The
built-in simulator runs complete jobs with no network access. See
[CURRENT_STATE.md](CURRENT_STATE.md).

## Install

Requires Python 3.12.

```bash
python -m pip install -e ".[dev]"
cgc --help
```

## Validate a job

```bash
cgc validate examples/job.example.json
```

The job contract is documented in [docs/job-spec.md](docs/job-spec.md). It is strict:
unknown fields, unsafe paths, non-positive limits and unsupported schema versions are
rejected.

## Run a job (simulator)

An administrator starts the controller and the supervisor on the server host:

```bash
cgc admin init --config admin-config.json          # prints an admin token once
cgc admin token-create --config admin-config.json --name agent --project examples
cgc serve --config admin-config.json
cgc supervisor run --config admin-config.json      # separate process; see docs/operations.md
```

The agent uses only its token:

```bash
export CGC_SERVER=http://127.0.0.1:8765 CGC_TOKEN=<agent token>
cgc estimate examples/job.example.json
cgc submit examples/job.example.json --inputs ./job-inputs
cgc status <job_id>
cgc fetch <job_id> --dest ./results                # verified outputs and checkpoints
```

Copy `examples/admin-config.example.json` and `examples/policy.example.json` to start. Keep both out of the repository.

## Develop

```bash
ruff check .
cgc secrets scan
python -m pytest
```

The tests block all outbound network connections. Acceptance tests for each issue live
in `tests/acceptance/` and are frozen by hash in `tests/acceptance/FROZEN.json`.

## Documents

- [Architecture and trust domains](docs/architecture.md)
- [Threat model](docs/threat-model.md)
- [Job lifecycle](docs/lifecycle.md)
- [Job specification, workload environment and artifacts](docs/job-spec.md)
- [Operations: supervisor, watchdog, emergency stop, outages, backup and restore](docs/operations.md)
- [RunPod capability assessment, credentials and workload channel](docs/providers/runpod.md)
- [First live benchmark (prepared, not enabled)](examples/live-benchmark/README.md)
- [Security policy](SECURITY.md)
- [Agent handover](AGENTS.md)

## License

MIT, see [LICENSE](LICENSE).
