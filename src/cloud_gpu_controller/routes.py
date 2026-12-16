"""Route handlers for the controller service."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cloud_gpu_controller import __version__
from cloud_gpu_controller.money import format_usd
from cloud_gpu_controller.policy import Policy
from cloud_gpu_controller.service import HttpError, Request, require_project, router, status_ok

if TYPE_CHECKING:
    from cloud_gpu_controller.app import ControllerApp


@router.add("GET", "/v1/health", "public")
def health(app: ControllerApp, request: Request) -> tuple[int, Any]:
    return status_ok({"status": "ok", "version": __version__})


@router.add("GET", "/v1/whoami", "agent")
def whoami(app: ControllerApp, request: Request) -> tuple[int, Any]:
    p = request.principal
    assert p is not None
    return status_ok({"name": p.name, "role": p.role, "projects": list(p.projects)})


@router.add("GET", "/v1/budget", "agent")
def budget(app: ControllerApp, request: Request) -> tuple[int, Any]:
    p = request.principal
    assert p is not None
    policy = app.policy_store.load()
    wanted = request.q("project")
    if wanted is not None:
        require_project(request, wanted)
        projects = [wanted]
    else:
        projects = sorted(policy.budgets.projects) if "*" in p.projects else list(p.projects)
    out: dict[str, Any] = {"projects": {}}
    for project in projects:
        limit = policy.project_budget_micros(project)
        exposure = app.budget.ledger.exposure(project)
        out["projects"][project] = {
            "limit_usd": None if limit is None else format_usd(limit),
            "committed_usd": format_usd(exposure),
            "available_usd": None if limit is None else format_usd(max(limit - exposure, 0)),
        }
    if p.is_admin:
        out["global"] = {"limit_usd": format_usd(policy.global_budget_micros),
                         "committed_usd": format_usd(app.budget.ledger.exposure())}
    return status_ok(out)


# ----------------------------------------------------------------- administrator routes
@router.add("GET", "/v1/admin/policy", "admin")
def get_policy(app: ControllerApp, request: Request) -> tuple[int, Any]:
    return status_ok(app.policy_store.load().model_dump(mode="json"))


@router.add("PUT", "/v1/admin/policy", "admin")
def put_policy(app: ControllerApp, request: Request) -> tuple[int, Any]:
    policy = Policy.model_validate(request.body)
    app.policy_store.save(policy)
    app.audit(request.principal, "policy_update", {"live_mode_enabled": policy.live_mode_enabled})
    return status_ok(policy.model_dump(mode="json"))


@router.add("GET", "/v1/admin/config", "admin")
def get_config(app: ControllerApp, request: Request) -> tuple[int, Any]:
    return status_ok(app.redacted_config())


@router.add("GET", "/v1/admin/credentials", "admin")
def get_credentials(app: ControllerApp, request: Request) -> tuple[int, Any]:
    return status_ok({"runpod": {"configured": app.runpod_credential.configured, "value": "<never returned>"}})


@router.add("GET", "/v1/admin/approvals", "admin")
def list_approvals(app: ControllerApp, request: Request) -> tuple[int, Any]:
    return status_ok({"approvals": app.budget.approvals()})


@router.add("POST", "/v1/admin/approvals", "admin")
def create_approval(app: ControllerApp, request: Request) -> tuple[int, Any]:
    body = request.body or {}
    try:
        approval_id = app.budget.approve_exception(
            project=str(body["project"]), kind=str(body["kind"]),
            approved_by=request.principal.name if request.principal else "admin",
            expires_at=int(body["expires_at"]),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise HttpError(400, f"invalid approval: {exc}") from exc
    return 201, {"id": approval_id}


@router.add("POST", "/v1/admin/tokens", "admin")
def create_token(app: ControllerApp, request: Request) -> tuple[int, Any]:
    body = request.body or {}
    try:
        token = app.tokens.create(str(body["name"]), role=str(body["role"]),
                                  projects=[str(p) for p in body.get("projects", [])])
    except (KeyError, ValueError) as exc:
        raise HttpError(400, f"invalid token request: {exc}") from exc
    return 201, {"name": body["name"], "token": token}
