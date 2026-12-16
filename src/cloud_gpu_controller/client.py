"""HTTP client used by agents and the CLI. Holds only a bearer token."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit


class ServiceError(RuntimeError):
    def __init__(self, status: int, payload: Any) -> None:
        super().__init__(f"HTTP {status}: {payload.get('error') if isinstance(payload, dict) else payload}")
        self.status = status
        self.payload = payload


class ServiceClient:
    def __init__(self, base_url: str, token: str | None, *, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout
        host = urlsplit(self.base_url).hostname or ""
        handlers: list[urllib.request.BaseHandler] = []
        if host in ("127.0.0.1", "localhost", "::1"):
            handlers.append(urllib.request.ProxyHandler({}))  # never send loopback traffic to a proxy
        self._opener = urllib.request.build_opener(*handlers)

    def __repr__(self) -> str:
        return f"ServiceClient({self.base_url!r}, token=<redacted>)"

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        raw = isinstance(body, bytes)
        data = body if raw else (None if body is None else json.dumps(body).encode())
        req = urllib.request.Request(self.base_url + path, data=data, method=method)  # noqa: S310
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/octet-stream" if raw else "application/json")
        if self._token:
            req.add_header("Authorization", f"Bearer {self._token}")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(10_000_000)
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read(1_000_000)
            try:
                payload = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                payload = {"error": raw.decode(errors="replace")[:500]}
            return exc.code, payload

    def get_bytes(self, path: str, *, limit: int = 1024 ** 3) -> bytes:
        """GET a raw (octet-stream) response, reading at most ``limit`` bytes."""
        req = urllib.request.Request(self.base_url + path, method="GET")  # noqa: S310
        if self._token:
            req.add_header("Authorization", f"Bearer {self._token}")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                data = resp.read(limit + 1)
        except urllib.error.HTTPError as exc:
            raw = exc.read(1_000_000)
            try:
                payload = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                payload = {"error": raw.decode(errors="replace")[:500]}
            raise ServiceError(exc.code, payload) from None
        if len(data) > limit:
            raise ServiceError(413, {"error": f"response larger than {limit} bytes"})
        return data

    def call(self, method: str, path: str, body: Any = None) -> Any:
        status, payload = self.request(method, path, body)
        if status >= 400:
            raise ServiceError(status, payload)
        return payload
