# Next task

**Stopped at the agreed boundary: issues #1 to #6 are complete. Do not start issue #7.**

Issue #7 (controlled live benchmark and safety gate) spends real money. It may begin
only after the repository owner explicitly approves live spending in writing. Until
then, live mode stays disabled (admin config, policy and `CGC_ALLOW_LIVE` are all off).

What #7 will need first, once it is approved:
- a data channel for RunPod pods (see "Known limitations" in CURRENT_STATE.md);
- a scoped RunPod key for the supervisor, separate from the controller key;
- confirmation of RunPod billing finality (`billing_settle_seconds`) against real records;
- the owner's spend cap for the benchmark, set in the policy.

Issue #8 depends on #7.
