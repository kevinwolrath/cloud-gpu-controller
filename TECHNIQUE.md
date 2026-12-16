# Technique

How work on this repository is done, so results stay comparable across agents.

## Per issue

1. Read the issue body and all comments. Map every `REQ-xx` to at least one test.
2. Write the acceptance tests in `tests/acceptance/test_issue<N>_*.py`. Mark each with
   `@pytest.mark.req("REQ-xx")`.
3. Freeze them: `python scripts/freeze_acceptance.py tests/acceptance/test_issue<N>_*.py`.
   Commit them as `test(#N): freeze acceptance tests` **before** any implementation.
   The manifest is append-only. `tests/test_frozen_acceptance.py` fails if a frozen
   file changes.
4. Implement in small commits that reference `(#N)`.
5. Run the full gate: `ruff check .`, `cgc secrets scan`, `python -m pytest -rA`.
6. Write evidence to `evidence/issue-<N>/`: the pytest log, a requirement-to-test
   map and a diffstat. Use `python scripts/evidence.py <N>`.
7. Update the handover files and `checkpoints/CURRENT.json`. Push, comment on the
   issue with the evidence, and close it only when every REQ passes.

## Engineering conventions

- Money is integer micro-dollars (`money.py`). Never use floats for money.
- Every multi-process-safe write uses `Database.transaction()` (`BEGIN IMMEDIATE`).
- Schema changes are new numbered migrations in `migrations.py`. Never edit old ones.
- Pure rules (policy, estimate, ledger maths) stay free of I/O, so they can be tested directly.
- Fault injection uses explicit hooks (`faults.py`), never monkeypatching of core code.
- Tests run offline: `tests/conftest.py` blocks every non-loopback connection.
- The supervisor never creates. Its provider has role `supervisor`. Any new provider must refuse creates for that role.
- A process that acts on shared state while holding a lease re-checks the lease before each unit of work (`Supervisor._leader`).
- Cleanup only touches names with this installation's prefix (`cgc-<install_id>-`). Removal is confirmed by reading the resource back, never by trusting the delete response.
- Anything a workload produced is untrusted: scan outputs without following symlinks (`paths.scan_tree`), copy only declared paths, and verify size and sha256 before publishing.
- Every loop that moves data checks the job deadline before each unit of work.
- Container tests must run on Linux CI (`require_docker` fails there instead of skipping).
- Provider fixtures (`tests/fixtures/runpod_cloud.py`) emulate the provider's HTTP API and run the real agent; the adapter, channel and transfer code under test are the production code.
- `401`/`403` are `AuthorizationError`: never retried, always alerted.
- Deadlines and reservations are never extended. Timeouts (startup, transfer) end the job inside the original window.
- Nothing in `src/` may contain workload-specific logic (REQ-44 test); workloads live in `examples/`.
- Code that runs inside a pod (`agent/pod_agent.py`) is standard library only and Python 3.8 compatible.
- Application-level tests (`test_issue10_*`, `test_issue11_*`) drive the installed `cgc` in separate processes over HTTP. Never import the controller to drive a job there.
