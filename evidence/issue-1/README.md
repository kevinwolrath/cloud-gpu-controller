# Evidence for issue #1

- Commit tested: `70eb366ca0c3792a9417661a6f54a3067ab85d8e`
- Python 3.12.3 on Linux-6.18.44-fc-v2641-x86_64-with-glibc2.39
- pytest: `============================== 51 passed in 1.16s ==============================` (exit 0)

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

Diffstat from `c07b2a3`: see [diffstat.txt](diffstat.txt).

## CI (Windows and Linux)

GitHub Actions run 49764289638 on commit `70eb366`: `test (ubuntu-latest, 3.12)` and
`test (windows-latest, 3.12)` both passed. They covered the clean install into a fresh
venv, `cgc --help`, Ruff, the secret scan and pytest:
https://github.com/kevinwolrath/cloud-gpu-controller/actions/runs/49764289638

The first run (49764071775, commit `7a5cfc7`) failed on Windows in
`test_req01_console_script_installed_and_runs`. CI installed into the system
interpreter, where `cgc.exe` lands in `Scripts\` rather than next to `python.exe`. The
frozen test was not changed. CI now installs into a fresh venv, which is the
documented clean-install path.
