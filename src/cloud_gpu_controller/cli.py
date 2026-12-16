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
app.add_typer(secrets_app, name="secrets")
app.add_typer(db_app, name="db")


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


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:  # pragma: no cover
        sys.exit(130)
