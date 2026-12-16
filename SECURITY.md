# Security policy

## Reporting

Report vulnerabilities privately through GitHub's "Report a vulnerability" (Security
advisories) on this repository. Do not open a public issue for anything that could lead
to unbounded spending, credential exposure or deletion of resources the controller does
not own.

## Design rules that must hold

- **Two trust domains.** The administrator owns the policy, the provider credentials,
  the controller database and the supervisor. Agents (AI or scripts that submit jobs)
  hold only an agent token. An agent token cannot change the policy, read credentials,
  approve storage exceptions, or reach admin endpoints. See
  [docs/architecture.md](docs/architecture.md) and [docs/threat-model.md](docs/threat-model.md).
- **Fail closed on money.** Unknown, missing or stale prices, an unknown GPU type, an
  unreadable balance or an unconfirmed termination all stop the job or keep its budget
  reservation. Nothing is released early.
- **Live mode is off by default.** Billable providers need explicit administrator
  configuration *and* a process-level opt-in. CI never enables it.
- **No persistent cloud storage or model caches by default.** Exceptions need a
  recorded administrator approval.
- **Only owned resources are touched.** Every resource the controller creates carries
  its installation's ownership prefix. Cleanup, orphan sweeps and the emergency stop act
  only on those.
- **No credentials in git.** `cgc secrets scan` runs in CI and in the test suite over
  every tracked file. Credentials live in administrator-owned files outside the
  repository (see `.gitignore`).
