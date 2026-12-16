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
- [Security policy](SECURITY.md)
- [Agent handover](AGENTS.md)

## License

MIT, see [LICENSE](LICENSE).
