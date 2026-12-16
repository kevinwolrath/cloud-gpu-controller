"""Credential check for the controller and supervisor keys (REQ-40).

What RunPod documents (``get-started/credentials.mdx``, ``organizations/org-custom-roles.mdx``,
OpenAPI ``bearerAuth``; read December 2026):

* Self-serve API keys are **All**, **Restricted** (per API, and per Serverless endpoint)
  or **Read Only**. For the REST API a key can either write or not: a key that can
  terminate pods can also create them, and a Read Only key cannot terminate.
* Only enterprise organisations have custom roles with separate Create and Delete
  permissions per resource; an API key acts with its owner's role.
* There is no endpoint that reports a key's permissions. ``401`` means an invalid key,
  ``403`` a valid key without access.

So this check only *reads*: it confirms each key is valid, can list pods and network
volumes and read billing, and that both keys act on the **same account** (a supervisor
key on another account would see none of the controller's resources). Write permission
cannot be verified without a billable write and is reported as unverifiable.
"""

from __future__ import annotations

from typing import Any


def check_credentials(controller: Any, supervisor: Any) -> dict[str, Any]:
    reports = {"controller": controller.verify_credentials(), "supervisor": supervisor.verify_credentials()}
    problems: list[str] = []
    for role, report in reports.items():
        problems.extend(report.problems)
        if report.valid and not (report.can_list_pods and report.can_list_volumes):
            problems.append(f"{role} key cannot list pods and network volumes; the {role} would be blind")
        if role == "controller" and report.valid and not report.can_read_billing:
            problems.append("controller key cannot read billing; charges could never be reconciled")
    c, s = reports["controller"], reports["supervisor"]
    same = c.valid and s.valid and c.account_id is not None and c.account_id == s.account_id
    if c.valid and s.valid and not same:
        problems.append("the controller and supervisor keys act on different accounts; the supervisor "
                        "would not see the controller's resources")
    return {
        "ok": not problems,
        "problems": [p for p in problems if p],
        "same_account": same,
        "write_permission_verifiable": False,
        "note": "RunPod exposes no permission introspection. On self-serve accounts any key that can "
                "terminate can also create; the supervisor's no-create rule is enforced by this "
                "software, not by RunPod.",
        "keys": {role: {"valid": r.valid, "can_list_pods": r.can_list_pods, "can_list_volumes": r.can_list_volumes,
                        "can_read_billing": r.can_read_billing} for role, r in reports.items()},
    }
