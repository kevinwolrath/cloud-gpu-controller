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
