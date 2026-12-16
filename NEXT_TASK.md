# Next task

Implement issue #4 (RunPod adapter and capability assessment). Freeze its acceptance
tests first in `tests/acceptance/test_issue4_runpod.py`.

- Target the RunPod REST API v2 (`https://api.runpod.io/v2`, OpenAPI in the `runpod/docs` repo).
- No paid calls: tests use recorded fixture responses through an injected transport.

**Stop boundary:** do not start issue #7. It needs explicit owner approval for live spending.
