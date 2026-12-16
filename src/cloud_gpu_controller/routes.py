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


@router.add("GET", "/v1/admin/emergency-stop", "admin")
def get_emergency_stop(app: ControllerApp, request: Request) -> tuple[int, Any]:
    reason = app.provisioning_blocked()
    return status_ok({"active": reason is not None, "reason": reason})


@router.add("POST", "/v1/admin/emergency-stop", "admin")
def post_emergency_stop(app: ControllerApp, request: Request) -> tuple[int, Any]:
    from cloud_gpu_controller.emergency import set_emergency_stop

    body = request.body if isinstance(request.body, dict) else {}
    reason = body.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise HttpError(400, "an emergency stop needs a non-empty 'reason'")
    set_emergency_stop(app.db, reason, actor=request.principal.name if request.principal else "admin")
    app.alert("critical", f"emergency stop set: {reason.strip()}", {"reason": reason.strip()})
    return status_ok({"active": True, "reason": reason.strip()})


@router.add("DELETE", "/v1/admin/emergency-stop", "admin")
def delete_emergency_stop(app: ControllerApp, request: Request) -> tuple[int, Any]:
    from cloud_gpu_controller.emergency import clear_emergency_stop

    clear_emergency_stop(app.db, actor=request.principal.name if request.principal else "admin")
    return status_ok({"active": False, "reason": None})


@router.add("GET", "/v1/admin/alerts", "admin")
def list_alerts(app: ControllerApp, request: Request) -> tuple[int, Any]:
    from cloud_gpu_controller.alerts import AlertSink
    from cloud_gpu_controller.config import resolve

    sink = AlertSink(app.db, resolve(app.base_dir, app.config.alerts.file))
    return status_ok({"alerts": sink.list(unacknowledged_only=request.q("all") is None)})


@router.add("POST", "/v1/admin/tokens", "admin")
def create_token(app: ControllerApp, request: Request) -> tuple[int, Any]:
    body = request.body or {}
    try:
        token = app.tokens.create(str(body["name"]), role=str(body["role"]),
                                  projects=[str(p) for p in body.get("projects", [])])
    except (KeyError, ValueError) as exc:
        raise HttpError(400, f"invalid token request: {exc}") from exc
    return 201, {"name": body["name"], "token": token}


# ----------------------------------------------------------------- jobs (agent routes, project-scoped)
def _job_errors(fn):  # type: ignore[no-untyped-def]
    from cloud_gpu_controller.budget import IdempotencyConflictError, PolicyViolationError
    from cloud_gpu_controller.emergency import EmergencyStopError
    from cloud_gpu_controller.jobs import JobError, JobNotFoundError
    from cloud_gpu_controller.ledger import BudgetExceededError
    from cloud_gpu_controller.paths import UnsafePathError
    from cloud_gpu_controller.providers.base import PricingError, ProviderError

    def wrapper(app: ControllerApp, request: Request) -> tuple[int, Any]:
        try:
            return fn(app, request)
        except JobNotFoundError as exc:
            raise HttpError(404, f"job not found: {exc}") from exc
        except EmergencyStopError as exc:
            raise HttpError(423, str(exc)) from exc
        except UnsafePathError as exc:
            raise HttpError(400, f"unsafe path: {exc}") from exc
        except PolicyViolationError as exc:
            raise HttpError(422, f"policy violation: {exc}") from exc
        except BudgetExceededError as exc:
            raise HttpError(402, f"budget exceeded: {exc}") from exc
        except IdempotencyConflictError as exc:
            raise HttpError(409, str(exc)) from exc
        except PricingError as exc:
            raise HttpError(503, f"pricing unavailable (failing closed): {exc}") from exc
        except JobError as exc:
            raise HttpError(400, str(exc)) from exc
        except ProviderError as exc:
            raise HttpError(503, f"provider unavailable: {exc}") from exc

    wrapper.__name__ = fn.__name__
    return wrapper


def _spec_from(request: Request):  # type: ignore[no-untyped-def]
    from cloud_gpu_controller.schema import JobSpec

    body = request.body if isinstance(request.body, dict) else {}
    if "spec" not in body:
        raise HttpError(400, "body must contain 'spec'")
    spec = JobSpec.model_validate(body["spec"])
    require_project(request, spec.project)
    return spec, body


def _job_for(app: ControllerApp, request: Request):  # type: ignore[no-untyped-def]
    job = app.jobs.get(request.params["job_id"])
    require_project(request, job.project)
    return job


def _job_view(job) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    data = job.as_dict()
    data["charged_usd"] = None if job.charged_micros is None else format_usd(job.charged_micros)
    return data


@router.add("POST", "/v1/estimate", "agent")
@_job_errors
def estimate(app: ControllerApp, request: Request) -> tuple[int, Any]:
    spec, _ = _spec_from(request)
    est = app.budget.estimate(spec)
    return status_ok({
        "total_usd": format_usd(est.total_micros), "hourly_rate_usd": format_usd(est.hourly_rate_micros),
        "lines_usd": {k: format_usd(v) for k, v in est.lines().items()},
        "billable_seconds": est.billable_seconds, "model_download_seconds": est.model_download_seconds,
        "temporary_storage_gb": est.temporary_storage_gb, "model_cache_usd": format_usd(est.model_cache_micros),
        "phase_seconds": est.phases(), "deadline_window_seconds": est.window_seconds,
    })


@router.add("POST", "/v1/jobs", "agent")
@_job_errors
def submit_job(app: ControllerApp, request: Request) -> tuple[int, Any]:
    spec, body = _spec_from(request)
    key = body.get("idempotency_key")
    if not isinstance(key, str) or not key:
        raise HttpError(400, "idempotency_key is required")
    job = app.jobs.submit(spec, idempotency_key=f"{request.principal.name}:{key}" if request.principal else key)
    return 201, _job_view(job)


@router.add("GET", "/v1/jobs", "agent")
def list_jobs(app: ControllerApp, request: Request) -> tuple[int, Any]:
    assert request.principal is not None
    return status_ok({"jobs": [_job_view(j) for j in app.jobs.list(list(request.principal.projects))]})


@router.add("GET", "/v1/jobs/{job_id}", "agent")
@_job_errors
def get_job(app: ControllerApp, request: Request) -> tuple[int, Any]:
    return status_ok(_job_view(_job_for(app, request)))


@router.add("GET", "/v1/jobs/{job_id}/logs", "agent")
@_job_errors
def job_logs(app: ControllerApp, request: Request) -> tuple[int, Any]:
    job = _job_for(app, request)
    return status_ok({"job_id": job.job_id, "events": app.jobs.events(job.job_id)})


@router.add("POST", "/v1/jobs/{job_id}/cancel", "agent")
@_job_errors
def cancel_job(app: ControllerApp, request: Request) -> tuple[int, Any]:
    job = _job_for(app, request)
    return status_ok(_job_view(app.jobs.cancel(job.job_id)))


@router.add("PUT", "/v1/jobs/{job_id}/inputs", "agent", raw=True)
@_job_errors
def upload_input(app: ControllerApp, request: Request) -> tuple[int, Any]:
    job = _job_for(app, request)
    path = request.q("path")
    if not path or not isinstance(request.body, bytes):
        raise HttpError(400, "raw body and ?path= are required")
    app.jobs.stage_input(job.job_id, path, request.body)
    return status_ok({"job_id": job.job_id, "staged": path})


@router.add("GET", "/v1/jobs/{job_id}/manifest", "agent")
@_job_errors
def job_manifest(app: ControllerApp, request: Request) -> tuple[int, Any]:
    job = _job_for(app, request)
    return status_ok(app.jobs.manifest(job.job_id))


@router.add("GET", "/v1/jobs/{job_id}/outputs", "agent")
@_job_errors
def job_output(app: ControllerApp, request: Request) -> tuple[int, Any]:
    """Serve one verified output or checkpoint. Only files whose transfer completed with a
    matching hash are served, and their hash is checked again before sending."""
    import hashlib

    from cloud_gpu_controller.schema import validate_relative_path

    job = _job_for(app, request)
    path = request.q("path")
    if not path:
        raise HttpError(400, "?path= is required")
    try:
        validate_relative_path(path)
    except ValueError as exc:
        raise HttpError(400, f"unsafe path: {exc}") from exc
    row = app.db.conn.execute("SELECT expected_sha256, size FROM transfers WHERE job_id = ? AND path = ? "
                              "AND status = 'complete'", (job.job_id, path)).fetchone()
    if row is None:
        raise HttpError(404, "no verified artifact at that path")
    target = app.jobs.output_path(job.job_id, path)
    if not target.is_file() or target.stat().st_size != row["size"]:
        raise HttpError(404, "no verified artifact at that path")
    data = target.read_bytes()
    if hashlib.sha256(data).hexdigest() != row["expected_sha256"]:
        raise HttpError(409, "stored artifact no longer matches its recorded hash")
    return 200, data
