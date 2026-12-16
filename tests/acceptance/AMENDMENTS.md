# Amendments to frozen acceptance tests

A frozen acceptance file may change only to fix a defect in the *test code* that makes
the test impossible to run. The assertion must stay the same or get stronger. Each row
records the file, the hash before, the hash after and the reason. Review with
`git log -p -- tests/acceptance/`.

| File | Before | After | Reason |
|---|---|---|---|
| tests/acceptance/test_issue4_runpod.py | `ae16ae5cd706` | `b73708ee5d74` | Test-code defect: the helper provider() already passes storage_rates, so provider(..., storage_rates=None) raised TypeError before reaching the adapter. Now builds RunPodProvider directly with storage_rates=None; the assertion (storage_rates() raises PricingError) is unchanged. |
