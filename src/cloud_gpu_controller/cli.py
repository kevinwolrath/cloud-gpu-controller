"""Command-line interface (`cgc`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from cloud_gpu_controller import __version__

app = typer.Typer(no_args_is_help=True, add_completion=False,
                  help="Budget-enforcing controller for disposable cloud GPU jobs.")
secrets_app = typer.Typer(no_args_is_help=True, help="Secret scanning.")
db_app = typer.Typer(no_args_is_help=True, help="Controller database maintenance (administrator).")
admin_app = typer.Typer(no_args_is_help=True, help="Administrator commands.")
supervisor_app = typer.Typer(no_args_is_help=True,
                             help="Supervisor: deadline enforcement and cleanup, independent of the controller.")
app.add_typer(secrets_app, name="secrets")
app.add_typer(db_app, name="db")
app.add_typer(admin_app, name="admin")
app.add_typer(supervisor_app, name="supervisor")
watchdog_app = typer.Typer(no_args_is_help=True,
                           help="Independent watchdog: runs on a separate host with its own database and key.")
app.add_typer(watchdog_app, name="watchdog")

ServerOpt = Annotated[str, typer.Option("--server", envvar="CGC_SERVER", help="Controller service URL.")]
TokenOpt = Annotated[str, typer.Option("--token", envvar="CGC_TOKEN", help="Bearer token.", show_default=False)]
ConfigOpt = Annotated[Path, typer.Option("--config", envvar="CGC_ADMIN_CONFIG", exists=True, dir_okay=False,
                                         help="Administrator config file (admin-config.json).")]


def _client(server: str, token: str):  # type: ignore[no-untyped-def]
    from cloud_gpu_controller.client import ServiceClient

    return ServiceClient(server, token)


def _call(server: str, token: str, method: str, path: str, body: object = None) -> object:
    from cloud_gpu_controller.client import ServiceError

    try:
        return _client(server, token).call(method, path, body)
    except ServiceError as exc:
        typer.echo(f"error: {exc}", err=True)
        if isinstance(exc.payload, dict) and exc.payload.get("details"):
            typer.echo(json.dumps(exc.payload["details"], indent=2), err=True)
        raise typer.Exit(code=1) from None
    except OSError as exc:
        typer.echo(f"error: cannot reach controller at {server}: {exc}", err=True)
        raise typer.Exit(code=1) from None


def _echo_json(data: object) -> None:
    typer.echo(json.dumps(data, indent=2, sort_keys=True, default=str))


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


@app.command()
def validate(path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)]) -> None:
    """Validate a job specification file (JSON)."""
    from cloud_gpu_controller.schema import load_job_spec

    try:
        spec = load_job_spec(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        typer.echo(f"invalid job spec: {path}", err=True)
        for err in exc.errors():
            loc = ".".join(str(p) for p in err["loc"])
            typer.echo(f"  {loc}: {err['msg']}", err=True)
        raise typer.Exit(code=2) from None
    typer.echo(f"valid: {spec.name} (project {spec.project}, schema v{spec.schema_version})")


@secrets_app.command("scan")
def secrets_scan(
    paths: Annotated[list[Path] | None, typer.Argument(help="Files to scan; default: the repository.")] = None,
) -> None:
    """Scan files (or the whole repository) for credentials. Exit 1 if any are found."""
    from cloud_gpu_controller.secretscan import scan_path, scan_repository

    findings = []
    if paths:
        for path in paths:
            if path.is_dir():
                findings.extend(scan_repository(path))
            else:
                findings.extend(scan_path(path))
    else:
        findings = scan_repository(Path.cwd())
    for finding in findings:
        typer.echo(str(finding))
    if findings:
        typer.echo(f"{len(findings)} potential secret(s) found", err=True)
        raise typer.Exit(code=1)
    typer.echo("no secrets found")


@db_app.command("migrate")
def db_migrate(path: Annotated[Path, typer.Argument(help="SQLite database path.")]) -> None:
    """Create or upgrade a controller database."""
    from cloud_gpu_controller.db import Database

    version_now = Database(path).migrate()
    typer.echo(f"schema version {version_now}")


@app.command()
def budget(server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "",
           project: Annotated[str | None, typer.Option(help="Limit to one project.")] = None) -> None:
    """Show budget limits and committed spend for your projects."""
    path = "/v1/budget" + (f"?project={project}" if project else "")
    _echo_json(_call(server, token, "GET", path))


def _load_spec(path: Path) -> dict:
    from cloud_gpu_controller.schema import load_job_spec

    try:
        return load_job_spec(path.read_text(encoding="utf-8")).model_dump(mode="json")
    except ValidationError as exc:
        typer.echo(f"invalid job spec: {exc}", err=True)
        raise typer.Exit(code=2) from None


@app.command()
def estimate(path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
             server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """Estimate the worst-case cost of a job (no reservation is made)."""
    _echo_json(_call(server, token, "POST", "/v1/estimate", {"spec": _load_spec(path)}))


@app.command()
def submit(
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    idempotency_key: Annotated[str | None, typer.Option(help="Reuse to make retries safe. Default: hash of "
                                                             "the spec and its inputs.")] = None,
    inputs: Annotated[Path | None, typer.Option(help="Directory holding the declared input files.")] = None,
    server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "",
) -> None:
    """Submit a job. Retrying with the same idempotency key never creates a second job."""
    import hashlib
    from urllib.parse import quote

    spec = _load_spec(path)
    key = idempotency_key or hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    job = _call(server, token, "POST", "/v1/jobs", {"spec": spec, "idempotency_key": key})
    assert isinstance(job, dict)
    for item in spec.get("inputs", []):
        if inputs is None:
            typer.echo("error: the job declares inputs; pass --inputs DIR", err=True)
            raise typer.Exit(code=2)
        data = (inputs / item["path"]).read_bytes()
        _call(server, token, "PUT", f"/v1/jobs/{job['job_id']}/inputs?path={quote(item['path'])}", data)
    _echo_json(job)


@app.command()
def whoami(server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """Show the token's name, role and project scope."""
    _echo_json(_call(server, token, "GET", "/v1/whoami"))


@app.command()
def jobs(server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """List the jobs of the projects this token may use."""
    _echo_json(_call(server, token, "GET", "/v1/jobs"))


@app.command()
def manifest(job_id: Annotated[str, typer.Argument()], server: ServerOpt = "http://127.0.0.1:8765",
             token: TokenOpt = "") -> None:
    """Show a job's artifact manifest: verified outputs and checkpoints with sha256, and missing outputs."""
    _echo_json(_call(server, token, "GET", f"/v1/jobs/{job_id}/manifest"))


@app.command()
def status(job_id: Annotated[str, typer.Argument()], server: ServerOpt = "http://127.0.0.1:8765",
           token: TokenOpt = "") -> None:
    """Show a job's state, outcome, deadline and charges."""
    _echo_json(_call(server, token, "GET", f"/v1/jobs/{job_id}"))


@app.command()
def logs(job_id: Annotated[str, typer.Argument()], server: ServerOpt = "http://127.0.0.1:8765",
         token: TokenOpt = "") -> None:
    """Show a job's event log."""
    payload = _call(server, token, "GET", f"/v1/jobs/{job_id}/logs")
    assert isinstance(payload, dict)
    for event in payload["events"]:
        state = event.get("state") or ""
        typer.echo(f"{event['at']}  {event['kind']:<10} {state:<12} {event.get('message', '')}")


@app.command()
def fetch(job_id: Annotated[str, typer.Argument()],
          dest: Annotated[Path, typer.Option("--dest", help="Directory to write outputs and checkpoints into.")],
          server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """Download a job's verified outputs and checkpoints, checking every sha256."""
    import hashlib
    from urllib.parse import quote

    from cloud_gpu_controller.client import ServiceError
    from cloud_gpu_controller.paths import UnsafePathError, atomic_write, safe_join

    manifest = _call(server, token, "GET", f"/v1/jobs/{job_id}/manifest")
    assert isinstance(manifest, dict)
    client = _client(server, token)
    written = []
    for entry in [*manifest.get("outputs", []), *manifest.get("checkpoints", [])]:
        try:
            target = safe_join(dest, entry["path"])
            data = client.get_bytes(f"/v1/jobs/{job_id}/outputs?path={quote(entry['path'])}")
        except (UnsafePathError, ServiceError) as exc:
            typer.echo(f"error: {entry.get('path')}: {exc}", err=True)
            raise typer.Exit(1) from exc
        if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
            typer.echo(f"error: {entry['path']}: hash mismatch; not written", err=True)
            raise typer.Exit(1)
        atomic_write(target, data)
        written.append(entry["path"])
    _echo_json({"job_id": job_id, "written": written, "missing": manifest.get("missing", []),
                "dest": str(dest)})


@app.command()
def cancel(job_id: Annotated[str, typer.Argument()], server: ServerOpt = "http://127.0.0.1:8765",
           token: TokenOpt = "") -> None:
    """Request cancellation. The job still terminates and reconciles its charges."""
    _echo_json(_call(server, token, "POST", f"/v1/jobs/{job_id}/cancel"))


@app.command()
def serve(config: ConfigOpt) -> None:
    """Run the controller service (administrator)."""
    import signal
    import threading

    from cloud_gpu_controller.app import ControllerApp

    controller = ControllerApp.from_config_file(config)
    server = controller.serve()
    stop = threading.Event()
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    typer.echo(f"controller listening on {server.url}")
    try:
        controller.run_forever(stop)
    finally:
        server.shutdown()
        controller.db.close()
    typer.echo("controller stopped")


@admin_app.command("init")
def admin_init(config: ConfigOpt, name: Annotated[str, typer.Option(help="Admin token name.")] = "admin") -> None:
    """Create the database and print a new administrator token (shown once)."""
    from cloud_gpu_controller.app import ControllerApp

    controller = ControllerApp.from_config_file(config)
    controller.policy_store.load()  # validates policy and file permissions
    token = controller.tokens.create(name, role="admin", projects=["*"])
    typer.echo(token)


@admin_app.command("token-create")
def admin_token_create(
    config: ConfigOpt,
    name: Annotated[str, typer.Option()],
    role: Annotated[str, typer.Option()] = "agent",
    project: Annotated[list[str] | None, typer.Option(help="Project scope (repeatable).")] = None,
) -> None:
    """Mint a token directly in the controller database (administrator file access)."""
    from cloud_gpu_controller.app import ControllerApp

    controller = ControllerApp.from_config_file(config)
    typer.echo(controller.tokens.create(name, role=role, projects=list(project or [])))


@admin_app.command("token-revoke")
def admin_token_revoke(config: ConfigOpt, name: Annotated[str, typer.Option()]) -> None:
    """Revoke a token by name in the controller database. It stops working at once."""
    from cloud_gpu_controller.app import ControllerApp

    controller = ControllerApp.from_config_file(config)
    controller.tokens.revoke(name)
    typer.echo(f"token {name!r} revoked")


@admin_app.command("policy-set")
def admin_policy_set(path: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
                     server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """Replace the policy through the service (needs an administrator token)."""
    body = json.loads(path.read_text(encoding="utf-8"))
    _echo_json(_call(server, token, "PUT", "/v1/admin/policy", body))


@admin_app.command("policy-show")
def admin_policy_show(server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """Show the active policy (administrator)."""
    _echo_json(_call(server, token, "GET", "/v1/admin/policy"))


@admin_app.command("approve")
def admin_approve(
    project: Annotated[str, typer.Option()],
    kind: Annotated[str, typer.Option(help="persistent_storage | persistent_model_cache")],
    expires_at: Annotated[int, typer.Option(help="Expiry, epoch seconds.")],
    server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "",
) -> None:
    """Approve a storage exception for a project until a deadline (administrator)."""
    _echo_json(_call(server, token, "POST", "/v1/admin/approvals",
                     {"project": project, "kind": kind, "expires_at": expires_at}))


@admin_app.command("emergency-stop")
def admin_emergency_stop(reason: Annotated[str, typer.Option(help="Why provisioning is being stopped.")],
                         server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """Block provisioning and terminate every managed resource (administrator)."""
    _echo_json(_call(server, token, "POST", "/v1/admin/emergency-stop", {"reason": reason}))


@admin_app.command("emergency-clear")
def admin_emergency_clear(server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """Lift the emergency stop (administrator)."""
    _echo_json(_call(server, token, "DELETE", "/v1/admin/emergency-stop"))


@admin_app.command("alerts")
def admin_alerts(server: ServerOpt = "http://127.0.0.1:8765", token: TokenOpt = "") -> None:
    """List unacknowledged alerts (administrator)."""
    _echo_json(_call(server, token, "GET", "/v1/admin/alerts"))


@admin_app.command("backup")
def admin_backup(config: ConfigOpt,
                 dest: Annotated[Path, typer.Argument(dir_okay=False, help="Backup file to write (mode 600).")],
                 ) -> None:
    """Write a consistent online copy of the controller database (SQLite backup API)."""
    from cloud_gpu_controller.config import load_config, resolve
    from cloud_gpu_controller.db import backup_database, open_database

    cfg, base = load_config(config)
    db = open_database(resolve(base, cfg.database))
    try:
        backup_database(db, dest)
    finally:
        db.close()
    typer.echo(f"backup written to {dest}")


@admin_app.command("check-credentials")
def admin_check_credentials(config: ConfigOpt) -> None:
    """Check the controller and supervisor provider keys with read-only calls (REQ-40).

    Write and terminate permissions cannot be verified without creating a resource; the
    report says so. Exit status 1 when a problem was found."""
    from cloud_gpu_controller.config import load_config, resolve
    from cloud_gpu_controller.credcheck import check_credentials
    from cloud_gpu_controller.policy import PolicyStore
    from cloud_gpu_controller.providers.factory import build_provider

    cfg, base = load_config(config)
    store = PolicyStore(resolve(base, cfg.policy))
    try:
        controller = build_provider(cfg, base, store, role="controller")
        supervisor = build_provider(cfg, base, store, role="supervisor")
    except Exception as exc:  # noqa: BLE001 - report configuration problems plainly
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    if not hasattr(controller, "verify_credentials"):
        typer.echo(f"provider {cfg.provider.kind!r} has no credentials to check")
        return
    report = check_credentials(controller, supervisor)
    _echo_json(report)
    if not report["ok"]:
        raise typer.Exit(1)


@admin_app.command("gen-secret")
def admin_gen_secret(path: Annotated[Path, typer.Argument(dir_okay=False, help="File to create (mode 600).")],
                     force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file.")] = False
                     ) -> None:
    """Create a random secret file: the workload channel secret or the watchdog token."""
    import os
    import secrets

    if path.exists() and not force:
        typer.echo(f"error: {path} exists (use --force to replace it)", err=True)
        raise typer.Exit(2)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(secrets.token_hex(32))
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - Windows
        pass
    typer.echo(f"secret written to {path}")


# ----------------------------------------------------------------- supervisor (runs on the server host)
def _supervisor(config: Path):  # type: ignore[no-untyped-def]
    from cloud_gpu_controller.supervisor import SupervisorApp

    return SupervisorApp.from_config_file(config)


@supervisor_app.command("run")
def supervisor_run(config: ConfigOpt,
                   once: Annotated[bool, typer.Option("--once", help="Run one round and exit.")] = False) -> None:
    """Run the supervisor. Uses the restricted provider credential; needs no service token."""
    import signal
    import threading
    import traceback

    from cloud_gpu_controller.supervisor import dumps

    sup = _supervisor(config)
    if once:
        report = sup.run_once()
        if report is None:
            typer.echo(f"another supervisor holds the lease ({sup.lease_holder()}); nothing done")
        else:
            typer.echo(dumps(report.as_dict()))
        return
    stop = threading.Event()
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    typer.echo(f"supervisor {sup.holder} running (poll {sup.config.supervisor.poll_seconds}s)")
    sup.run_forever(stop, on_error=lambda exc: traceback.print_exception(type(exc), exc, exc.__traceback__,
                                                                        file=sys.stderr))


@supervisor_app.command("status")
def supervisor_status(config: ConfigOpt) -> None:
    """Show emergency stop, leases, active jobs, held reservations and unresolved orphans."""
    from cloud_gpu_controller.supervisor import dumps

    typer.echo(dumps(_supervisor(config).status()))


@supervisor_app.command("emergency-stop")
def supervisor_emergency_stop(config: ConfigOpt, reason: Annotated[str, typer.Option()]) -> None:
    """Set the emergency stop locally (works while the controller service is down)."""
    from cloud_gpu_controller.emergency import set_emergency_stop

    sup = _supervisor(config)
    try:
        set_emergency_stop(sup.db, reason, actor="supervisor-cli")
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc
    sup.alert("critical", f"emergency stop set on the supervisor host: {reason.strip()}", {"reason": reason.strip()})
    typer.echo(f"emergency stop active: {reason.strip()}")


@supervisor_app.command("emergency-clear")
def supervisor_emergency_clear(config: ConfigOpt) -> None:
    """Lift the emergency stop locally."""
    from cloud_gpu_controller.emergency import clear_emergency_stop

    clear_emergency_stop(_supervisor(config).db, actor="supervisor-cli")
    typer.echo("emergency stop cleared")


# ----------------------------------------------------------------- watchdog (runs on its own host)
def _watchdog(config: Path):  # type: ignore[no-untyped-def]
    from cloud_gpu_controller.watchdog import WatchdogApp

    return WatchdogApp.from_config_file(config)


@watchdog_app.command("run")
def watchdog_run(config: ConfigOpt,
                 once: Annotated[bool, typer.Option("--once", help="Run one enforcement round and exit.")] = False
                 ) -> None:
    """Serve registrations and enforce registered deadlines with the watchdog's own key."""
    import signal
    import threading
    import traceback

    from cloud_gpu_controller.supervisor import dumps

    wd = _watchdog(config)
    if once:
        report = wd.run_once()
        typer.echo("another watchdog holds the lease; nothing done" if report is None else dumps(report.as_dict()))
        return
    stop = threading.Event()
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    typer.echo(f"watchdog {wd.holder} listening on {wd.config.watchdog.listen_host}:{wd.config.watchdog.listen_port}")
    wd.run_forever(stop, on_error=lambda exc: traceback.print_exception(type(exc), exc, exc.__traceback__,
                                                                       file=sys.stderr))


@watchdog_app.command("status")
def watchdog_status(config: ConfigOpt) -> None:
    """Show the emergency stop, lease, registered jobs, controller heartbeat and unresolved resources."""
    from cloud_gpu_controller.supervisor import dumps

    typer.echo(dumps(_watchdog(config).status()))


@watchdog_app.command("emergency-stop")
def watchdog_emergency_stop(config: ConfigOpt, reason: Annotated[str, typer.Option()]) -> None:
    """Terminate every resource of this installation at the next round, registered or not."""
    from cloud_gpu_controller.emergency import set_emergency_stop

    wd = _watchdog(config)
    try:
        set_emergency_stop(wd.db, reason, actor="watchdog-cli")
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc
    wd.alert("critical", f"emergency stop set on the watchdog host: {reason.strip()}", {"reason": reason.strip()})
    typer.echo(f"emergency stop active: {reason.strip()}")


@watchdog_app.command("emergency-clear")
def watchdog_emergency_clear(config: ConfigOpt) -> None:
    """Lift the watchdog's emergency stop."""
    from cloud_gpu_controller.emergency import clear_emergency_stop

    clear_emergency_stop(_watchdog(config).db, actor="watchdog-cli")
    typer.echo("emergency stop cleared")


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:  # pragma: no cover
        sys.exit(130)
