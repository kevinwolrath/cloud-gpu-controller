# Next task

**Stopped at the agreed boundary. Issues #1 to #6 and #9 are complete. Do not start issue #7.**

Issue #7 (controlled live benchmark and safety gate) spends real money. It may begin only
after the repository owner explicitly approves live spending in writing. Until then, live
mode stays disabled (admin config, policy and `CGC_ALLOW_LIVE` are all off).

Prepared for #7 (issue #9), in [examples/live-benchmark/](examples/live-benchmark/README.md):
US$1.00 ceiling including overhead, US$0.75/hour maximum rate, 30-minute session, one GPU,
zero retries, no persistent storage or model cache, watchdog required, and a minimal
deterministic CUDA matmul with a verifier. Worst-case estimate about US$0.45.

Owner actions needed before #7, in order:
1. Written approval of the spend on issue #7.
2. Controller and supervisor RunPod keys (see docs/providers/runpod.md "Credentials"),
   the channel secret and the watchdog token, placed by the owner, never by an agent.
3. A watchdog host (docs/operations.md "Independent watchdog").
4. Confirmation that auto-pay is off and the account is prepaid (REQ-25).

Issue #8 depends on #7.
