# Agent handover

Read this file first. It is the entry point for any AI agent continuing this work
without the original conversation.

1. [CURRENT_STATE.md](CURRENT_STATE.md): what is built and verified, issue by issue.
2. [NEXT_TASK.md](NEXT_TASK.md): the single next thing to do, with a stop boundary.
3. [TECHNIQUE.md](TECHNIQUE.md): how work is done here (frozen tests, evidence, commits).
4. [checkpoints/CURRENT.json](checkpoints/CURRENT.json): the same state, machine-readable.

## Source of truth

The GitHub issues on `kevinwolrath/cloud-gpu-controller` are the specification. Read
each issue's body **and comments**: issue #9 carries REQ-37 to REQ-44, #10 REQ-45 and REQ-46, #11 REQ-47 to REQ-50; issues #2, #5, #6 and #7 carry the mandatory storage
requirements REQ-33 to REQ-36 in a comment.

## Hard rules

- No real cloud provisioning and no paid API calls. Live mode stays disabled.
- Stop before issue #7. Live spending needs explicit approval from the repository owner.
  Issue #9 (its prerequisite) is complete; the #7 configuration is prepared in
  `examples/live-benchmark/` with live mode off.
- Issue #11's pilot is run by an independent agent (Codex). Never act as the pilot, and
  never report stage 2 as passed without that agent's own results.
- Never weaken a frozen acceptance test (`tests/acceptance/FROZEN.json`).
- No stubs or mocks in place of core functionality. The simulator is an explicit,
  separate provider.
- Never commit credentials or personal account configuration.
- Commit directly to `main`.

## Quick start

```bash
python -m pip install -e ".[dev]"
ruff check . && cgc secrets scan && python -m pytest -q
```
