"""Authenticated HTTP service boundary.

Routes are declared with the minimum role they need. ``agent`` routes accept any
authenticated principal and check project scope in the handler. ``admin`` routes refuse
agent tokens with 403. Responses are JSON. No route ever returns a credential.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from pydantic import ValidationError

from cloud_gpu_controller.tokens import Principal

if TYPE_CHECKING:
    from cloud_gpu_controller.app import ControllerApp

MAX_BODY_BYTES = 1_048_576


class HttpError(Exception):
    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.payload = {"error": message, **extra}


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    body: Any
    principal: Principal | None
    params: dict[str, str]

    def q(self, name: str) -> str | None:
        values = self.query.get(name)
        return values[0] if values else None


Handler = Callable[["ControllerApp", Request], tuple[int, Any]]


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    role: str  # "public" | "agent" | "admin"
    handler: Handler
    raw: bool = False


class Router:
    def __init__(self) -> None:
        self.routes: list[Route] = []

    def add(self, method: str, path: str, role: str, *, raw: bool = False) -> Callable[[Handler], Handler]:
        regex = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[A-Za-z0-9_.-]+)", path) + "$")

        def decorator(fn: Handler) -> Handler:
            self.routes.append(Route(method, regex, role, fn, raw))
            return fn

        return decorator

    def match(self, method: str, path: str) -> tuple[Route, dict[str, str]]:
        allowed = False
        for route in self.routes:
            m = route.pattern.match(path)
            if m:
                if route.method == method:
                    return route, m.groupdict()
                allowed = True
        if allowed:
            raise HttpError(405, "method not allowed")
        raise HttpError(404, "not found")


router = Router()


def _handler_class(app: ControllerApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "cgc"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # access logs would include paths only; keep test output clean

        def _send(self, status: int, payload: Any) -> None:
            raw = isinstance(payload, bytes)
            data = payload if raw else json.dumps(payload, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream" if raw else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _dispatch(self, method: str) -> None:
            try:
                parts = urlsplit(self.path)
                route, params = router.match(method, parts.path)
                principal = None
                if route.role != "public":
                    auth = self.headers.get("Authorization", "")
                    token = auth[7:] if auth.startswith("Bearer ") else None
                    principal = app.tokens.authenticate(token)
                    if principal is None:
                        raise HttpError(401, "authentication required")
                    if route.role == "admin" and not principal.is_admin:
                        raise HttpError(403, "administrator role required")
                body = None
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY_BYTES:
                    raise HttpError(413, "request body too large")
                if length and route.raw:
                    body = self.rfile.read(length)
                elif length:
                    try:
                        body = json.loads(self.rfile.read(length))
                    except json.JSONDecodeError as exc:
                        raise HttpError(400, "invalid JSON body") from exc
                request = Request(method, parts.path, parse_qs(parts.query), body, principal, params)
                status, payload = route.handler(app, request)
                self._send(status, payload)
            except HttpError as exc:
                self._send(exc.status, exc.payload)
            except ValidationError as exc:
                self._send(422, {"error": "validation failed",
                                 "details": json.loads(exc.json(include_url=False, include_input=False))})
            except Exception as exc:  # noqa: BLE001 - never leak internals
                app.log_exception(exc)
                self._send(500, {"error": "internal error", "type": type(exc).__name__})

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._dispatch("PUT")

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch("DELETE")

    return Handler


class RunningServer:
    def __init__(self, app: ControllerApp, host: str, port: int) -> None:
        self.httpd = ThreadingHTTPServer((host, port), _handler_class(app))
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="cgc-http", daemon=True)

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> RunningServer:
        self.thread.start()
        return self

    def shutdown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(10)


def require_project(request: Request, project: str) -> None:
    assert request.principal is not None
    if not request.principal.can_access(project):
        raise HttpError(403, f"token is not scoped to project {project!r}")


def status_ok(payload: Any) -> tuple[int, Any]:
    return int(HTTPStatus.OK), payload
