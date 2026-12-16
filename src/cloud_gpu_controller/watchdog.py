"""Independent watchdog: deadline enforcement that survives the loss of the controller host.

The shared-database supervisor (``supervisor.py``) must run next to the controller's
SQLite file. The watchdog does not: it runs on **another host**, with **its own
database**, its **own provider key** (role ``supervisor``: never creates) and its own
emergency stop. It knows about jobs only through what the controller told it in advance:

* Before any create, the controller registers ``(job_id, deadline_at)`` over an
  authenticated HTTP API (``POST /v1/watchdog/jobs``). The watchdog stores it durably
  before answering. With ``watchdog.required`` the controller provisions nothing unless
  that succeeded, so every billable resource has a deadline held outside the controller.
* A deadline can be shortened but never extended.
* After teardown the controller releases the job; anything still present
  ``release_grace_seconds`` later is removed.

Every round, holding the ``watchdog`` lease in its own database, it lists the provider's
resources and, for those carrying this installation's prefix (and only those):

* registered and past ``deadline_at + teardown_grace_seconds`` (or released and past the
  release grace, or under the watchdog's emergency stop): terminate or delete;
* not registered at all: an orphan, removed after ``orphan_grace_seconds`` (immediately
  under the emergency stop).

Billing reconciliation stays with the controller: after a controller-host failure the
restored controller settles from provider billing (see docs/operations.md).
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cloud_gpu_controller.alerts import AlertSink
from cloud_gpu_controller.config import ControllerConfig, load_config, resolve
from cloud_gpu_controller.credentials import ProviderCredential
from cloud_gpu_controller.db import Database, open_database
from cloud_gpu_controller.emergency import emergency_stop_reason
from cloud_gpu_controller.leases import LeaseStore
from cloud_gpu_controller.policy import PolicyStore
from cloud_gpu_controller.providers.base import (
    AuthorizationError,
    Provider,
    ProviderError,
    ProviderResource,
    ResourceKind,
    ResourceStatus,
)
from cloud_gpu_controller.supervisor import job_id_from_name

LEASE = "watchdog"
JOB_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HEARTBEAT_KEY = "watchdog_controller_heartbeat"
HEARTBEAT_STALE_SECONDS = 300


class WatchdogError(RuntimeError):
    """A watchdog request failed or was refused."""


class WatchdogConflictError(WatchdogError):
    """The request would extend a registered deadline."""


# ----------------------------------------------------------------- registrations
class WatchdogStore:
    def __init__(self, db: Database, clock: Callable[[], int]) -> None:
        self.db = db
        self.clock = clock

    def register(self, job_id: str, deadline_at: int, retain_volumes: bool = False) -> dict[str, Any]:
        if not JOB_ID.match(job_id) or not isinstance(deadline_at, int) or deadline_at <= 0:
            raise WatchdogError("invalid registration")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM watchdog_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                conn.execute("INSERT INTO watchdog_jobs(job_id, deadline_at, registered_at, retain_volumes) "
                             "VALUES (?, ?, ?, ?)", (job_id, deadline_at, self.clock(), int(retain_volumes)))
            elif deadline_at > row["deadline_at"]:
                raise WatchdogConflictError(f"job {job_id}: a registered deadline can be shortened, never extended")
            elif deadline_at < row["deadline_at"]:
                conn.execute("UPDATE watchdog_jobs SET deadline_at = ? WHERE job_id = ?", (deadline_at, job_id))
        found = self.get(job_id)
        assert found is not None
        return found

    def release(self, job_id: str) -> bool:
        with self.db.transaction() as conn:
            cur = conn.execute("UPDATE watchdog_jobs SET released_at = COALESCE(released_at, ?) WHERE job_id = ?",
                               (self.clock(), job_id))
        return cur.rowcount == 1

    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self.db.conn.execute("SELECT * FROM watchdog_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return None if row is None else dict(row)

    def active(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.conn.execute("SELECT * FROM watchdog_jobs WHERE released_at IS NULL")]

    def heartbeat(self, holder: str) -> None:
        value = json.dumps({"holder": holder[:200], "at": self.clock()})
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                         "value = excluded.value", (HEARTBEAT_KEY, value))

    def last_heartbeat(self) -> dict[str, Any] | None:
        row = self.db.conn.execute("SELECT value FROM settings WHERE key = ?", (HEARTBEAT_KEY,)).fetchone()
        return None if row is None else json.loads(row[0])


# ----------------------------------------------------------------- enforcement
@dataclass
class WatchdogReport:
    holder: str
    at: int
    emergency_stop: str | None
    terminated: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


class Watchdog:
    def __init__(self, *, db: Database, store: WatchdogStore, provider: Provider, install_id: str,
                 clock: Callable[[], int], alert: Callable[[str, str, dict[str, Any]], None], leases: LeaseStore,
                 holder: str, lease_seconds: float, orphan_grace_seconds: int, teardown_grace_seconds: int,
                 release_grace_seconds: int, retry_limit: int) -> None:
        self.db = db
        self.store = store
        self.provider = provider
        self.install_id = install_id
        self.clock = clock
        self.alert = alert
        self.leases = leases
        self.holder = holder
        self.lease_seconds = lease_seconds
        self.orphan_grace = orphan_grace_seconds
        self.teardown_grace = teardown_grace_seconds
        self.release_grace = release_grace_seconds
        self.retry_limit = retry_limit
        self._listing_failures = 0

    def run_once(self) -> WatchdogReport | None:
        if not self.leases.acquire(LEASE, self.holder, self.lease_seconds):
            return None
        now = self.clock()
        report = WatchdogReport(self.holder, now, emergency_stop_reason(self.db))
        try:
            listing = self.provider.list_resources()
        except ProviderError as exc:
            self._listing_failures += 1
            report.errors.append(f"listing: {type(exc).__name__}: {exc}")
            if self._listing_failures == self.retry_limit or isinstance(exc, AuthorizationError):
                self.alert("critical", "watchdog cannot list provider resources; enforcement is degraded",
                           {"failures": self._listing_failures, "error": str(exc)})
            return report
        self._listing_failures = 0
        for res in listing:
            if res.status == ResourceStatus.TERMINATED:
                continue
            if not self.leases.acquire(LEASE, self.holder, self.lease_seconds):
                return report  # fenced: another watchdog took over
            job_id = job_id_from_name(res.name, self.install_id)
            if job_id is None:
                continue  # not ours: never touched
            reason = self._due(res, job_id, now, report.emergency_stop)
            if reason is None:
                report.pending.append(res.provider_id)
                continue
            self._terminate(res, job_id, reason, report)
        self._check_controller(now)
        return report

    def _due(self, res: ProviderResource, job_id: str, now: int, stop: str | None) -> str | None:
        reg = self.store.get(job_id)
        if reg is None:
            first_seen = self._record(res, None, "unregistered resource (orphan)", now)
            if stop is None and now - first_seen < self.orphan_grace:
                return None
            return "emergency stop" if stop else "unregistered resource (orphan)"
        if res.kind == ResourceKind.VOLUME and reg["retain_volumes"] and stop is None:
            return None  # approved persistent storage; its approval is enforced by the controller
        if stop is not None:
            return f"emergency stop: {stop}"
        if now >= reg["deadline_at"] + self.teardown_grace:
            return "past its deadline and the controller did not remove it"
        if reg["released_at"] is not None and now >= reg["released_at"] + self.release_grace:
            return "still present after the controller released the job"
        return None

    def _record(self, res: ProviderResource, job_id: str | None, reason: str, now: int) -> int:
        with self.db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO orphans(provider_id, kind, name, job_id, reason, first_seen_at) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (res.provider_id, res.kind.value, res.name, job_id, reason, now))
            return int(conn.execute("SELECT first_seen_at FROM orphans WHERE provider_id = ?",
                                    (res.provider_id,)).fetchone()[0])

    def _terminate(self, res: ProviderResource, job_id: str, reason: str, report: WatchdogReport) -> None:
        now = self.clock()
        self._record(res, job_id, reason, now)
        detail = {"provider_id": res.provider_id, "name": res.name, "kind": res.kind.value, "job_id": job_id,
                  "reason": reason}
        row = self.db.conn.execute("SELECT alerted, attempts FROM orphans WHERE provider_id = ?",
                                   (res.provider_id,)).fetchone()
        if not row["alerted"]:
            self.alert("warning", f"watchdog removing {res.provider_id} of job {job_id}: {reason}", detail)
            with self.db.transaction() as conn:
                conn.execute("UPDATE orphans SET alerted = 1 WHERE provider_id = ?", (res.provider_id,))
        error = "provider did not confirm removal"
        current: ProviderResource | None = res
        try:
            if res.kind == ResourceKind.INSTANCE:
                self.provider.terminate_instance(res.provider_id)
            else:
                self.provider.delete_volume(res.provider_id)
            current = self.provider.get_resource(res.provider_id)
        except AuthorizationError as exc:
            error = str(exc)
            if row["alerted"] != 2:
                self.alert("critical", f"watchdog credential lacks permission to remove {res.provider_id}; "
                           "the resource keeps billing until removed by hand", {**detail, "error": error})
                with self.db.transaction() as conn:
                    conn.execute("UPDATE orphans SET alerted = 2 WHERE provider_id = ?", (res.provider_id,))
        except ProviderError as exc:
            error = str(exc)
        if current is None or current.status == ResourceStatus.TERMINATED:
            with self.db.transaction() as conn:
                conn.execute("UPDATE orphans SET terminated_at = ?, gone_at = ? WHERE provider_id = ?",
                             (now, now, res.provider_id))
            report.terminated.append(res.provider_id)
            return
        with self.db.transaction() as conn:
            conn.execute("UPDATE orphans SET attempts = attempts + 1 WHERE provider_id = ?", (res.provider_id,))
        report.errors.append(f"{res.provider_id}: {error}")
        if int(row["attempts"]) + 1 == self.retry_limit:
            self.alert("critical", f"watchdog could not remove {res.provider_id} after {self.retry_limit} attempts",
                       {**detail, "error": error})

    def _check_controller(self, now: int) -> None:
        live = [r for r in self.store.active() if r["deadline_at"] > now]
        beat = self.store.last_heartbeat()
        if not live or beat is None or now - int(beat["at"]) < HEARTBEAT_STALE_SECONDS:
            return
        key = f"controller_silent:{beat['at']}"
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM settings WHERE key = 'watchdog_silent_alerted' AND value = ?",
                            (key,)).fetchone():
                return
            conn.execute("INSERT INTO settings(key, value) VALUES ('watchdog_silent_alerted', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key,))
        self.alert("warning", "controller heartbeat lost; the watchdog keeps enforcing registered deadlines",
                   {"last_heartbeat": beat["at"], "active_jobs": len(live)})


# ----------------------------------------------------------------- HTTP API
class WatchdogServer:
    """Authenticated HTTP API for the controller. Bind it to a private address and put TLS
    in front of it (see docs/operations.md); the client refuses plain HTTP off-host."""

    def __init__(self, app: WatchdogApp, host: str, port: int) -> None:
        self.app = app
        token = app.token()
        store = app.store

        class Handler(BaseHTTPRequestHandler):
            server_version = "cgc-watchdog"
            sys_version = ""

            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _reply(self, status: int, payload: Any) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self, method: str) -> None:
                header = self.headers.get("Authorization", "")
                given = header[7:] if header.startswith("Bearer ") else ""
                if not hmac.compare_digest(given.encode(), token.encode()):
                    self._reply(401, {"error": "unauthorised"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if length > 65536:
                        raise WatchdogError("request too large")
                    body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                    path = urlsplit(self.path).path
                    m = re.fullmatch(r"/v1/watchdog/jobs/([^/]+)/release", path)
                    if method == "POST" and path == "/v1/watchdog/jobs":
                        reg = store.register(str(body.get("job_id", "")), body.get("deadline_at"),
                                             bool(body.get("retain_volumes", False)))
                        self._reply(200, {"registered": True, "deadline_at": reg["deadline_at"]})
                    elif method == "POST" and m:
                        self._reply(200 if store.release(m.group(1)) else 404, {"released": True})
                    elif method == "POST" and path == "/v1/watchdog/heartbeat":
                        store.heartbeat(str(body.get("holder", "")))
                        self._reply(200, {"ok": True})
                    elif method == "GET" and path == "/v1/watchdog/status":
                        self._reply(200, app.status())
                    else:
                        self._reply(404, {"error": "not found"})
                except WatchdogConflictError as exc:
                    self._reply(409, {"error": str(exc)})
                except (WatchdogError, ValueError, TypeError) as exc:
                    self._reply(400, {"error": str(exc)[:200]})

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        self.host, self.port = host, int(self.httpd.server_address[1])
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="cgc-watchdog-api", daemon=True)

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    def start(self) -> WatchdogServer:
        self._thread.start()
        return self

    def shutdown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class WatchdogClient:
    """Used by the controller. Plain HTTP is accepted only to a loopback address."""

    def __init__(self, url: str, token: str, *, timeout: float = 10.0) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise WatchdogError(f"invalid watchdog URL {url!r}")
        if parts.scheme == "http" and not _loopback(parts.hostname):
            raise WatchdogError("the watchdog must be reached over HTTPS unless it is on this host")
        if len(token) < 32:
            raise WatchdogError("the watchdog token must be at least 32 characters")
        self.url = url.rstrip("/")
        self._token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy

    def __repr__(self) -> str:
        return f"WatchdogClient(url={self.url!r}, token=<redacted>)"

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,  # noqa: S310 - scheme checked
                                     headers={"Authorization": f"Bearer {self._token}",
                                              "Content-Type": "application/json"})
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return json.loads(resp.read(65536) or b"{}")
        except urllib.error.HTTPError as exc:
            detail = exc.read(2000).decode(errors="replace")
            if exc.code == 409:
                raise WatchdogConflictError(detail) from None
            raise WatchdogError(f"watchdog {method} {path} failed with {exc.code}: {detail[:200]}") from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise WatchdogError(f"watchdog unreachable: {type(exc).__name__}") from None

    def register(self, job_id: str, deadline_at: int, *, retain_volumes: bool = False) -> dict[str, Any]:
        return self._call("POST", "/v1/watchdog/jobs", {"job_id": job_id, "deadline_at": int(deadline_at),
                                                        "retain_volumes": retain_volumes})

    def release(self, job_id: str) -> dict[str, Any]:
        return self._call("POST", f"/v1/watchdog/jobs/{job_id}/release", {})

    def heartbeat(self, holder: str) -> dict[str, Any]:
        return self._call("POST", "/v1/watchdog/heartbeat", {"holder": holder})

    def status(self) -> dict[str, Any]:
        return self._call("GET", "/v1/watchdog/status")


# ----------------------------------------------------------------- application
class WatchdogApp:
    """Wires a watchdog from an administrator config on the watchdog host."""

    def __init__(self, config: ControllerConfig, base_dir: Path, *, holder: str | None = None,
                 wall_clock: Callable[[], float] | None = None) -> None:
        self.config = config
        self.base_dir = base_dir
        self.db = open_database(resolve(base_dir, config.database))
        self.policy_store = PolicyStore(resolve(base_dir, config.policy))
        self.leases = LeaseStore(self.db, wall_clock)
        self.holder = holder or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.store = WatchdogStore(self.db, self.now)
        self._provider: Provider | None = None
        self._watchdog: Watchdog | None = None

    @classmethod
    def from_config_file(cls, path: str | Path, **kw: Any) -> WatchdogApp:
        config, base = load_config(path)
        return cls(config, base, **kw)

    def __repr__(self) -> str:
        return f"WatchdogApp(install_id={self.config.install_id!r}, holder={self.holder!r})"

    def token(self) -> str:
        return ProviderCredential(resolve(self.base_dir, self.config.watchdog.token_file or "watchdog.token")).reveal()

    @property
    def provider(self) -> Provider:
        if self._provider is None:
            from cloud_gpu_controller.providers.factory import build_provider

            self._provider = build_provider(self.config, self.base_dir, self.policy_store, role="supervisor")
        return self._provider

    def use_provider(self, provider: Provider) -> None:
        self._provider = provider
        self._watchdog = None

    def now(self) -> int:
        clock = getattr(self._provider, "clock", None)
        return int(clock.now()) if clock is not None else int(time.time())

    def alert(self, severity: str, message: str, detail: dict[str, Any]) -> None:
        AlertSink(self.db, resolve(self.base_dir, self.config.alerts.file)).emit(
            severity, message, {**detail, "source": "watchdog"}, at=self.now())

    def alerts(self, unacknowledged_only: bool = False) -> list[dict[str, Any]]:
        return AlertSink(self.db, resolve(self.base_dir, self.config.alerts.file)).list(
            unacknowledged_only=unacknowledged_only)

    @property
    def watchdog(self) -> Watchdog:
        if self._watchdog is None:
            c = self.config
            self._watchdog = Watchdog(
                db=self.db, store=self.store, provider=self.provider, install_id=c.install_id, clock=self.now,
                alert=self.alert, leases=self.leases, holder=self.holder, lease_seconds=c.supervisor.lease_seconds,
                orphan_grace_seconds=c.supervisor.orphan_grace_seconds,
                teardown_grace_seconds=c.scheduler.teardown_grace_seconds,
                release_grace_seconds=c.watchdog.release_grace_seconds,
                retry_limit=c.supervisor.termination_retry_limit,
            )
        return self._watchdog

    def register(self, job_id: str, deadline_at: int, retain_volumes: bool = False) -> dict[str, Any]:
        return self.store.register(job_id, deadline_at, retain_volumes)

    def registration(self, job_id: str) -> dict[str, Any] | None:
        return self.store.get(job_id)

    def run_once(self) -> WatchdogReport | None:
        return self.watchdog.run_once()

    def serve(self, host: str | None = None, port: int | None = None) -> WatchdogServer:
        wd = self.config.watchdog
        return WatchdogServer(self, host or wd.listen_host, wd.listen_port if port is None else port).start()

    def run_forever(self, stop: threading.Event | None = None,
                    on_error: Callable[[BaseException], None] | None = None) -> None:
        stop = stop or threading.Event()
        server = self.serve()
        try:
            while not stop.is_set():
                try:
                    self.run_once()
                except Exception as exc:  # noqa: BLE001 - the watchdog must keep running
                    if on_error is not None:
                        on_error(exc)
                stop.wait(self.config.supervisor.poll_seconds)
        finally:
            server.shutdown()
            self.leases.release(LEASE, self.holder)

    def status(self) -> dict[str, Any]:
        lease = self.leases.get(LEASE)
        return {
            "emergency_stop": emergency_stop_reason(self.db),
            "lease": lease and {k: lease[k] for k in ("holder", "expires_at", "heartbeat_at")},
            "registered_jobs": self.store.active(),
            "controller_heartbeat": self.store.last_heartbeat(),
            "unresolved": [dict(r) for r in self.db.conn.execute("SELECT * FROM orphans WHERE gone_at IS NULL")],
        }
