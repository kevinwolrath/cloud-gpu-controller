# Evidence for issue #4

- Commit tested: `0430699a7aa4a3ba11feaf8ce1dc76bba8417ad8`
- Python 3.12.3 on Linux-6.18.44-fc-v2641-x86_64-with-glibc2.39
- pytest: `============================= 170 passed in 14.59s =============================` (exit 0)

| Requirement | Test | Cases | Result |
|---|---|---|---|
| REQ-01 | `tests/acceptance/test_issue1_foundation.py::test_req01_cli_help_runs_as_module` | 1 | PASSED |
| REQ-01 | `tests/acceptance/test_issue1_foundation.py::test_req01_console_script_installed_and_runs` | 1 | PASSED |
| REQ-01 | `tests/acceptance/test_issue1_foundation.py::test_req01_ci_covers_windows_and_linux_clean_install` | 1 | PASSED |
| REQ-02 | `tests/acceptance/test_issue1_foundation.py::test_req02_valid_example_round_trips` | 1 | PASSED |
| REQ-02 | `tests/acceptance/test_issue1_foundation.py::test_req02_unknown_fields_rejected` | 4 | PASSED |
| REQ-02 | `tests/acceptance/test_issue1_foundation.py::test_req02_invalid_paths_rejected` | 15 | PASSED |
| REQ-02 | `tests/acceptance/test_issue1_foundation.py::test_req02_nonpositive_limits_rejected` | 8 | PASSED |
| REQ-02 | `tests/acceptance/test_issue1_foundation.py::test_req02_unsupported_versions_rejected` | 6 | PASSED |
| REQ-02 | `tests/acceptance/test_issue1_foundation.py::test_req02_cli_validate_accepts_and_rejects` | 1 | PASSED |
| REQ-03 | `tests/acceptance/test_issue1_foundation.py::test_req03_handover_files_exist_and_links_resolve` | 1 | PASSED |
| REQ-03 | `tests/acceptance/test_issue1_foundation.py::test_req03_checkpoint_is_machine_readable` | 1 | PASSED |
| REQ-03 | `tests/acceptance/test_issue1_foundation.py::test_req03_tests_run_offline` | 1 | PASSED |
| REQ-03 | `tests/acceptance/test_issue1_foundation.py::test_req03_ci_workflow_is_offline_and_unprivileged` | 1 | PASSED |
| REQ-04 | `tests/acceptance/test_issue1_foundation.py::test_req04_scanner_rejects_realistic_credentials` | 5 | PASSED |
| REQ-04 | `tests/acceptance/test_issue1_foundation.py::test_req04_scanner_accepts_placeholders` | 1 | PASSED |
| REQ-04 | `tests/acceptance/test_issue1_foundation.py::test_req04_cli_scan_fails_on_secret_and_passes_clean` | 1 | PASSED |
| REQ-04 | `tests/acceptance/test_issue1_foundation.py::test_req04_repository_contains_no_secrets` | 1 | PASSED |
| REQ-05 | `tests/acceptance/test_issue2_budget.py::test_req05_concurrent_reservations_in_separate_processes` | 5 | PASSED |
| REQ-05 | `tests/acceptance/test_issue2_budget.py::test_req05_many_threads_never_exceed_limit` | 1 | PASSED |
| REQ-05 | `tests/acceptance/test_issue2_budget.py::test_req05_project_and_global_limits_are_cumulative` | 1 | PASSED |
| REQ-06 | `tests/acceptance/test_issue2_budget.py::test_req06_rate_above_policy_rejected` | 1 | PASSED |
| REQ-06 | `tests/acceptance/test_issue2_budget.py::test_req06_runtime_above_policy_rejected` | 1 | PASSED |
| REQ-06 | `tests/acceptance/test_issue2_budget.py::test_req06_more_than_one_gpu_rejected` | 1 | PASSED |
| REQ-06 | `tests/acceptance/test_issue2_budget.py::test_req06_within_policy_is_accepted_and_reserved` | 1 | PASSED |
| REQ-06 | `tests/acceptance/test_issue2_budget.py::test_req06_job_cap_and_project_budget_enforced` | 1 | PASSED |
| REQ-07 | `tests/acceptance/test_issue2_budget.py::test_req07_retry_shares_deadline_and_reservation` | 1 | PASSED |
| REQ-07 | `tests/acceptance/test_issue2_budget.py::test_req07_same_key_different_spec_is_refused` | 1 | PASSED |
| REQ-07 | `tests/acceptance/test_issue2_budget.py::test_req07_restart_preserves_ledger` | 1 | PASSED |
| REQ-07 | `tests/acceptance/test_issue2_budget.py::test_req07_reservation_released_only_after_final_charges` | 1 | PASSED |
| REQ-08 | `tests/acceptance/test_issue2_budget.py::test_req08_stale_gpu_price_fails_closed` | 1 | PASSED |
| REQ-08 | `tests/acceptance/test_issue2_budget.py::test_req08_stale_storage_rates_fail_closed` | 1 | PASSED |
| REQ-08 | `tests/acceptance/test_issue2_budget.py::test_req08_unknown_costs_fail_closed` | 4 | PASSED |
| REQ-09 | `tests/acceptance/test_issue2_budget.py::test_req09_agent_cannot_alter_policy_or_approve_exceptions` | 1 | PASSED |
| REQ-09 | `tests/acceptance/test_issue2_budget.py::test_req09_no_response_exposes_provider_credentials` | 1 | PASSED |
| REQ-09 | `tests/acceptance/test_issue2_budget.py::test_req09_agent_cli_needs_no_credentials_and_is_refused_admin` | 1 | PASSED |
| REQ-09 | `tests/acceptance/test_issue2_budget.py::test_req09_policy_and_credential_files_must_be_admin_only` | 1 | PASSED |
| REQ-09 | `tests/acceptance/test_issue2_budget.py::test_req09_policy_rejects_unknown_fields_and_nonpositive_limits` | 1 | PASSED |
| REQ-10 | `tests/acceptance/test_issue3_lifecycle.py::test_req10_deterministic_simulated_job_reaches_reconciled` | 1 | PASSED |
| REQ-10 | `tests/acceptance/test_issue3_lifecycle.py::test_req10_simulator_cannot_access_network` | 1 | PASSED |
| REQ-10 | `tests/acceptance/test_issue3_lifecycle.py::test_req10_cli_estimate_submit_status_logs_cancel` | 1 | PASSED |
| REQ-11 | `tests/acceptance/test_issue3_lifecycle.py::test_req11_duplicate_submission_creates_one_job_and_one_instance` | 1 | PASSED |
| REQ-11 | `tests/acceptance/test_issue3_lifecycle.py::test_req11_ambiguous_create_that_succeeded_is_adopted` | 1 | PASSED |
| REQ-11 | `tests/acceptance/test_issue3_lifecycle.py::test_req11_ambiguous_create_that_failed_is_retried_only_after_confirmed_absence` | 1 | PASSED |
| REQ-11 | `tests/acceptance/test_issue3_lifecycle.py::test_req11_late_visible_resource_is_not_duplicated` | 1 | PASSED |
| REQ-11 | `tests/acceptance/test_issue3_lifecycle.py::test_req11_provider_side_duplicate_is_terminated_and_billed` | 1 | PASSED |
| REQ-12 | `tests/acceptance/test_issue3_lifecycle.py::test_req12_crash_points_cover_every_transition` | 1 | PASSED |
| REQ-12 | `tests/acceptance/test_issue3_lifecycle.py::test_req12_injected_crash_recovers` | 13 | PASSED |
| REQ-13 | `tests/acceptance/test_issue3_lifecycle.py::test_req13_reservation_held_until_billing_confirmed` | 1 | PASSED |
| REQ-13 | `tests/acceptance/test_issue3_lifecycle.py::test_req13_unconfirmed_termination_keeps_reservation` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_discovery_and_pricing_from_catalog` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_pricing_flows_into_fail_closed_price_book` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_balance_and_billing_mode` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_creation_sends_bounded_owned_request` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_creation_refuses_unowned_name` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_listing_paginates_and_maps_status` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_listing_is_bounded` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_termination_is_idempotent_and_owner_checked` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_reconciliation_sums_billing_and_waits_until_final` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_volume_billing` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_missing_fields_fail_closed` | 11 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_unknown_status_fails_closed` | 1 | PASSED |
| REQ-14 | `tests/acceptance/test_issue4_runpod.py::test_req14_logs_and_errors_are_redacted` | 1 | PASSED |
| REQ-15 | `tests/acceptance/test_issue4_runpod.py::test_req15_ambiguous_create_is_never_retried` | 9 | PASSED |
| REQ-15 | `tests/acceptance/test_issue4_runpod.py::test_req15_known_create_rejections_are_not_ambiguous_and_not_retried` | 6 | PASSED |
| REQ-15 | `tests/acceptance/test_issue4_runpod.py::test_req15_queued_create_is_cancelled_not_left_pending` | 1 | PASSED |
| REQ-15 | `tests/acceptance/test_issue4_runpod.py::test_req15_reads_retry_with_bounded_backoff` | 1 | PASSED |
| REQ-15 | `tests/acceptance/test_issue4_runpod.py::test_req15_controller_reconciles_ambiguous_runpod_create_by_listing` | 1 | PASSED |
| REQ-16 | `tests/acceptance/test_issue4_runpod.py::test_req16_examples_ship_with_live_mode_disabled` | 1 | PASSED |
| REQ-16 | `tests/acceptance/test_issue4_runpod.py::test_req16_live_provisioning_refused_unless_every_gate_is_open` | 7 | PASSED |
| REQ-16 | `tests/acceptance/test_issue4_runpod.py::test_req16_all_gates_open_builds_without_any_request` | 1 | PASSED |
| REQ-16 | `tests/acceptance/test_issue4_runpod.py::test_req16_real_transport_refuses_without_live_opt_in` | 1 | PASSED |
| REQ-33 | `tests/acceptance/test_issue2_budget.py::test_req33_persistent_storage_and_cache_disabled_by_default` | 2 | PASSED |
| REQ-33 | `tests/acceptance/test_issue2_budget.py::test_req33_admin_approval_enables_exception_until_expiry` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue2_budget.py::test_req34_estimate_includes_model_download_and_temporary_storage` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue2_budget.py::test_req34_download_must_fit_temporary_storage` | 1 | PASSED |
| REQ-35 | `tests/acceptance/test_issue2_budget.py::test_req35_unresolved_charges_keep_reservation` | 1 | PASSED |

Diffstat from `534fe17`: see [diffstat.txt](diffstat.txt).
