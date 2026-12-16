# Next task

**Issues #1 to #6, #9 and #10 are complete. #11 is prepared, waiting for the independent pilot. Do not start issue #7.**

## Now: stage 2 pilot (issue #11), run by the owner with Codex

The environment is ready but the pilot has not happened. **Do not run the scenarios as
if you were the pilot, and do not report stage 2 as passed**, until Codex has operated the
application itself.

1. The owner starts the environment where Codex can reach it:
   `python scripts/pilot_env.py up --dir <dir>` (loopback by default; `--host` for another machine).
2. Codex receives only `<dir>/handout/` and follows `PILOT_GUIDE.md`.
3. Collect Codex's report per scenario and record it on issue #11. Fix what it finds;
   a guide gap counts as a defect.
4. `python scripts/pilot_env.py down --dir <dir>`.

## Then: issue #7 (live benchmark)

Issue #7 spends real money. It may begin only after the owner explicitly approves live
spending in writing. Until then, live mode stays disabled (admin config, policy and
`CGC_ALLOW_LIVE` are all off). The configuration is prepared in
[examples/live-benchmark/](examples/live-benchmark/README.md). The worst-case estimate is
about US$0.45.

Owner actions needed before #7: written approval; the RunPod keys, channel secret and
watchdog token, placed by the owner; a watchdog host; confirmation that auto-pay is off.

Issue #8 depends on #7.

## Known flaky test

`tests/acceptance/test_issue9_runpod_remote.py::test_req42_restored_controller_finishes_and_settles_the_job`
failed once on the Windows CI runner (run 49927056650, commit 43decfb): the outcome was
`failed` when `succeeded` was expected. It passed when the failed job was re-run, and it passed on Windows for the
previous commit. It passes on Linux every time (6/6 locally). The likely cause is timing on
a slow runner: the test's offline RunPod fixture combines a manual clock with the pod agent's
real-time backstops, so a slow iteration can exhaust the two output-download attempts. This is not confirmed.
If it recurs, investigate the downloader's retry path. Do not edit the frozen test.
