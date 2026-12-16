# Evidence for issue #10

- Commit tested: `1eec8ceff717266e96bde9553622f84aa1680dcd`
- Python 3.12.3 on Linux-6.18.44-fc-v2641-x86_64-with-glibc2.39
- pytest: `================== 286 passed, 3 skipped in 162.11s (0:02:42) ==================` (exit 0)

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
| REQ-17 | `tests/acceptance/test_issue5_supervisor.py::test_req17_deadline_enforced_after_client_controller_and_one_supervisor_are_killed` | 1 | PASSED |
| REQ-17 | `tests/acceptance/test_issue5_supervisor.py::test_req17_lease_admits_one_supervisor_and_fences_a_stale_one` | 1 | PASSED |
| REQ-17 | `tests/acceptance/test_issue5_supervisor.py::test_req17_supervisor_needs_no_tokens_and_cannot_create` | 1 | PASSED |
| REQ-17 | `tests/acceptance/test_issue5_supervisor.py::test_req17_supervisor_uses_its_own_restricted_runpod_credential` | 1 | PASSED |
| REQ-17 | `tests/acceptance/test_issue5_supervisor.py::test_req17_operations_docs_cover_supervisor_and_outage_risks` | 1 | PASSED |
| REQ-18 | `tests/acceptance/test_issue5_supervisor.py::test_req18_controller_crash_and_supervisor_sweeps_create_exactly_once` | 1 | PASSED |
| REQ-18 | `tests/acceptance/test_issue5_supervisor.py::test_req18_orphan_of_unknown_job_terminated_once_after_grace` | 1 | PASSED |
| REQ-18 | `tests/acceptance/test_issue5_supervisor.py::test_req18_resource_appearing_after_reconcile_is_terminated_not_recreated` | 1 | PASSED |
| REQ-19 | `tests/acceptance/test_issue5_supervisor.py::test_req19_admin_emergency_stop_blocks_provisioning_and_terminates_only_managed` | 1 | PASSED |
| REQ-19 | `tests/acceptance/test_issue5_supervisor.py::test_req19_local_emergency_stop_works_without_the_controller` | 1 | PASSED |
| REQ-19 | `tests/acceptance/test_issue5_supervisor.py::test_req19_emergency_stop_prevents_a_pending_create` | 1 | PASSED |
| REQ-20 | `tests/acceptance/test_issue5_supervisor.py::test_req20_unconfirmed_termination_alerts_and_holds_reservation` | 2 | PASSED |
| REQ-20 | `tests/acceptance/test_issue5_supervisor.py::test_req20_volume_left_behind_by_provider_alerts_and_holds_reservation` | 1 | PASSED |
| REQ-21 | `tests/acceptance/test_issue6_artifacts.py::test_req21_offline_container_job_returns_expected_artifact_hash` | 0 | NOT RUN |
| REQ-21 | `tests/acceptance/test_issue6_artifacts.py::test_req21_runtime_refuses_unpinned_images_without_docker` | 1 | PASSED |
| REQ-21 | `tests/acceptance/test_issue6_artifacts.py::test_req21_absent_image_is_never_pulled` | 0 | NOT RUN |
| REQ-21 | `tests/acceptance/test_issue6_artifacts.py::test_req21_manifest_and_fetch_verify_hashes_through_api_and_cli` | 1 | PASSED |
| REQ-22 | `tests/acceptance/test_issue6_artifacts.py::test_req22_interrupted_transfer_resumes_without_rereading` | 1 | PASSED |
| REQ-22 | `tests/acceptance/test_issue6_artifacts.py::test_req22_transfer_resumes_after_controller_restart` | 1 | PASSED |
| REQ-22 | `tests/acceptance/test_issue6_artifacts.py::test_req22_corrupt_transfer_is_retried_then_fails_safely` | 1 | PASSED |
| REQ-22 | `tests/acceptance/test_issue6_artifacts.py::test_req22_oversized_output_is_refused_without_reading` | 1 | PASSED |
| REQ-22 | `tests/acceptance/test_issue6_artifacts.py::test_req22_symlinked_outputs_never_escape` | 2 | PASSED |
| REQ-22 | `tests/acceptance/test_issue6_artifacts.py::test_req22_path_traversal_rejected_everywhere` | 1 | PASSED |
| REQ-22 | `tests/acceptance/test_issue6_artifacts.py::test_req22_provider_without_file_channel_is_refused_before_spending` | 1 | PASSED |
| REQ-23 | `tests/acceptance/test_issue6_artifacts.py::test_req23_collection_cannot_extend_the_deadline` | 1 | PASSED |
| REQ-23 | `tests/acceptance/test_issue6_artifacts.py::test_req23_checkpoints_retrieved_while_running_survive_the_deadline` | 1 | PASSED |
| REQ-24 | `tests/acceptance/test_issue6_artifacts.py::test_req24_container_is_isolated_by_construction` | 1 | PASSED |
| REQ-24 | `tests/acceptance/test_issue6_artifacts.py::test_req24_workload_cannot_reach_secrets_or_admin_endpoints` | 0 | NOT RUN |
| REQ-33 | `tests/acceptance/test_issue2_budget.py::test_req33_persistent_storage_and_cache_disabled_by_default` | 2 | PASSED |
| REQ-33 | `tests/acceptance/test_issue2_budget.py::test_req33_admin_approval_enables_exception_until_expiry` | 1 | PASSED |
| REQ-33 | `tests/acceptance/test_issue5_supervisor.py::test_req33_approved_persistent_volume_is_deleted_when_approval_expires` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue2_budget.py::test_req34_estimate_includes_model_download_and_temporary_storage` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue2_budget.py::test_req34_download_must_fit_temporary_storage` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue5_supervisor.py::test_req34_transfer_failure_at_deadline_terminates_and_reports_missing_outputs` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue6_artifacts.py::test_req23_checkpoints_retrieved_while_running_survive_the_deadline` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue6_artifacts.py::test_req34_only_declared_inputs_are_uploaded_and_hash_checked` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue6_artifacts.py::test_req34_outputs_and_checkpoints_retrieved_before_normal_termination` | 1 | PASSED |
| REQ-34 | `tests/acceptance/test_issue6_artifacts.py::test_req34_model_cache_cost_is_accounted` | 1 | PASSED |
| REQ-35 | `tests/acceptance/test_issue2_budget.py::test_req35_unresolved_charges_keep_reservation` | 1 | PASSED |
| REQ-35 | `tests/acceptance/test_issue5_supervisor.py::test_req20_volume_left_behind_by_provider_alerts_and_holds_reservation` | 1 | PASSED |
| REQ-35 | `tests/acceptance/test_issue5_supervisor.py::test_req35_successful_cleanup_deletes_temporary_volume_bills_it_and_repeats_safely` | 1 | PASSED |
| REQ-35 | `tests/acceptance/test_issue5_supervisor.py::test_req35_orphan_volume_is_deleted_and_unrelated_volumes_are_kept` | 1 | PASSED |
| REQ-35 | `tests/acceptance/test_issue5_supervisor.py::test_req33_approved_persistent_volume_is_deleted_when_approval_expires` | 1 | PASSED |
| REQ-36 | `tests/acceptance/test_issue5_supervisor.py::test_req18_orphan_of_unknown_job_terminated_once_after_grace` | 1 | PASSED |
| REQ-36 | `tests/acceptance/test_issue5_supervisor.py::test_req35_successful_cleanup_deletes_temporary_volume_bills_it_and_repeats_safely` | 1 | PASSED |
| REQ-36 | `tests/acceptance/test_issue5_supervisor.py::test_req34_transfer_failure_at_deadline_terminates_and_reports_missing_outputs` | 1 | PASSED |
| REQ-36 | `tests/acceptance/test_issue5_supervisor.py::test_req35_orphan_volume_is_deleted_and_unrelated_volumes_are_kept` | 1 | PASSED |
| REQ-37 | `tests/acceptance/test_issue9_runpod_remote.py::test_req37_remote_execution_with_checksum_verified_round_trip` | 1 | PASSED |
| REQ-38 | `tests/acceptance/test_issue9_runpod_remote.py::test_req37_remote_execution_with_checksum_verified_round_trip` | 1 | PASSED |
| REQ-38 | `tests/acceptance/test_issue9_runpod_remote.py::test_req38_corrupted_upload_is_rejected_by_checksum_and_retried` | 1 | PASSED |
| REQ-38 | `tests/acceptance/test_issue9_runpod_remote.py::test_req38_input_that_never_verifies_fails_the_job_without_running_it` | 1 | PASSED |
| REQ-38 | `tests/acceptance/test_issue9_runpod_remote.py::test_req38_interrupted_transfers_resume_without_rereading` | 1 | PASSED |
| REQ-38 | `tests/acceptance/test_issue9_runpod_remote.py::test_req38_checkpoints_survive_a_deadline_and_resume_a_new_job` | 1 | PASSED |
| REQ-39 | `tests/acceptance/test_issue9_runpod_remote.py::test_req39_failed_workload_still_removes_every_billable_resource` | 1 | PASSED |
| REQ-39 | `tests/acceptance/test_issue9_runpod_remote.py::test_req39_pod_terminates_itself_when_never_started` | 1 | PASSED |
| REQ-39 | `tests/acceptance/test_issue9_runpod_remote.py::test_req39_agent_enforces_the_deadline_without_the_controller` | 1 | PASSED |
| REQ-39 | `tests/acceptance/test_issue9_runpod_remote.py::test_issue7_benchmark_configuration_is_prepared_but_not_live` | 1 | PASSED |
| REQ-40 | `tests/acceptance/test_issue9_runpod_remote.py::test_req40_invalid_controller_key_is_refused_without_leaking_it` | 1 | PASSED |
| REQ-40 | `tests/acceptance/test_issue9_runpod_remote.py::test_req40_unauthorised_create_fails_fast_with_an_alert` | 1 | PASSED |
| REQ-40 | `tests/acceptance/test_issue9_runpod_remote.py::test_req40_supervisor_key_without_write_permission_raises_a_critical_alert` | 1 | PASSED |
| REQ-40 | `tests/acceptance/test_issue9_runpod_remote.py::test_req40_credential_check_probes_read_only_and_compares_accounts` | 1 | PASSED |
| REQ-40 | `tests/acceptance/test_issue9_runpod_remote.py::test_req40_agent_refuses_requests_without_the_pods_token` | 1 | PASSED |
| REQ-41 | `tests/acceptance/test_issue9_runpod_remote.py::test_req41_startup_timeout_fails_job_without_extending_reservation` | 1 | PASSED |
| REQ-41 | `tests/acceptance/test_issue9_runpod_remote.py::test_req41_job_level_timeout_is_shorter_and_bounded_by_the_deadline` | 1 | PASSED |
| REQ-41 | `tests/acceptance/test_issue9_runpod_remote.py::test_req41_unreachable_agent_counts_against_the_startup_timeout` | 1 | PASSED |
| REQ-42 | `tests/acceptance/test_issue9_runpod_remote.py::test_req42_watchdog_terminates_after_controller_host_is_lost` | 1 | PASSED |
| REQ-42 | `tests/acceptance/test_issue9_runpod_remote.py::test_req42_restored_controller_finishes_and_settles_the_job` | 1 | PASSED |
| REQ-42 | `tests/acceptance/test_issue9_runpod_remote.py::test_req42_unreachable_watchdog_blocks_provisioning` | 1 | PASSED |
| REQ-42 | `tests/acceptance/test_issue9_runpod_remote.py::test_req42_watchdog_api_is_authenticated_and_never_extends_a_deadline` | 1 | PASSED |
| REQ-42 | `tests/acceptance/test_issue9_runpod_remote.py::test_req42_watchdog_reconciles_orphans_and_preserves_unrelated` | 1 | PASSED |
| REQ-42 | `tests/acceptance/test_issue9_runpod_remote.py::test_req42_independent_deployment_is_documented` | 1 | PASSED |
| REQ-43 | `tests/acceptance/test_issue9_runpod_remote.py::test_req43_estimate_covers_every_phase` | 1 | PASSED |
| REQ-43 | `tests/acceptance/test_issue9_runpod_remote.py::test_req43_workload_exceeding_the_authorised_budget_is_rejected` | 1 | PASSED |
| REQ-43 | `tests/acceptance/test_issue9_runpod_remote.py::test_issue7_benchmark_estimate_fits_the_one_dollar_ceiling` | 1 | PASSED |
| REQ-43 | `tests/acceptance/test_issue9_runpod_remote.py::test_issue7_one_concurrent_gpu_is_enforced` | 1 | PASSED |
| REQ-44 | `tests/acceptance/test_issue9_runpod_remote.py::test_req44_comfyui_workflow_runs_through_the_generic_runner` | 1 | PASSED |
| REQ-44 | `tests/acceptance/test_issue9_runpod_remote.py::test_req44_cuda_benchmark_output_is_deterministically_verifiable` | 1 | PASSED |
| REQ-44 | `tests/acceptance/test_issue9_runpod_remote.py::test_req44_controller_has_no_workload_specific_logic` | 1 | PASSED |
| REQ-45 | `tests/acceptance/test_issue10_app_smoke.py::test_req45_installed_entry_point_launches_and_reports_health` | 1 | PASSED |
| REQ-45 | `tests/acceptance/test_issue10_app_smoke.py::test_req45_sigterm_stops_the_service_cleanly_and_it_restarts` | 1 | PASSED |
| REQ-45 | `tests/acceptance/test_issue10_app_smoke.py::test_req45_operator_smoke_script_passes` | 1 | PASSED |
| REQ-46 | `tests/acceptance/test_issue10_app_smoke.py::test_req46_deterministic_job_round_trip_through_cli_and_api` | 1 | PASSED |
| REQ-46 | `tests/acceptance/test_issue10_app_smoke.py::test_req46_cancellation_stops_billing_and_cleans_up` | 1 | PASSED |
| REQ-46 | `tests/acceptance/test_issue10_app_smoke.py::test_req46_emergency_stop_through_the_running_service` | 1 | PASSED |
| REQ-46 | `tests/acceptance/test_issue10_app_smoke.py::test_req46_killed_controller_process_recovers_the_job` | 1 | PASSED |
| REQ-47 | `tests/acceptance/test_issue11_pilot.py::test_req47_pilot_environment_is_running_and_reachable` | 1 | PASSED |
| REQ-47 | `tests/acceptance/test_issue11_pilot.py::test_req47_installed_cli_works_with_the_handout_alone` | 1 | PASSED |
| REQ-48 | `tests/acceptance/test_issue11_pilot.py::test_req48_pilot_token_has_no_administrative_access` | 1 | PASSED |
| REQ-48 | `tests/acceptance/test_issue11_pilot.py::test_req48_handout_holds_no_admin_or_provider_secret` | 1 | PASSED |
| REQ-48 | `tests/acceptance/test_issue11_pilot.py::test_req48_admin_cli_commands_refuse_the_pilot_token` | 1 | PASSED |
| REQ-48 | `tests/acceptance/test_issue11_pilot.py::test_req48_operator_can_revoke_the_pilot_token` | 1 | PASSED |
| REQ-49 | `tests/acceptance/test_issue11_pilot.py::test_req49_guide_is_complete_and_standalone` | 1 | PASSED |
| REQ-50 | `tests/acceptance/test_issue11_pilot.py::test_req50_every_scenario_is_documented` | 1 | PASSED |
| REQ-50 | `tests/acceptance/test_issue11_pilot.py::test_req50_scenarios_produce_their_documented_results` | 1 | PASSED |

Diffstat from `587855e`: see [diffstat.txt](diffstat.txt).

## Notes (issue #10)

- Every REQ-45/REQ-46 test drives the installed `cgc` entry point as separate OS processes
  (`cgc serve`, `cgc supervisor run`, one-shot CLI commands) and HTTP to loopback. The
  simulator's state file is read only as an independent view of the cloud, to prove cleanup.
- [smoke-install-report.json](smoke-install-report.json): `scripts/smoke_app.py --install`.
  A fresh virtual environment was created, this checkout was pip-installed into it, and all
  12 checks passed against the installed `cgc`: setup, startup, submission, execution,
  status, artifact retrieval, budget reconciliation, resource cleanup, cancellation,
  emergency stop, restart recovery and shutdown.
- Defects found and fixed:
  1. The simulator clock never moved inside a running application, so jobs never finished
     (`provider.simulator.time_scale`).
  2. A retried `cgc submit` with the same idempotency key failed once provisioning had
     started (re-staging an identical input is now a no-op).
- Charges differ by fractions of a cent between runs because simulated time follows the
  wall clock. Artifacts and outcomes are deterministic.
- Simulated provider only: no cloud contact, live mode off, no expenditure.
