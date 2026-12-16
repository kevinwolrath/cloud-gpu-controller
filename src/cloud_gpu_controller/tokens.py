"""Bearer tokens for the service boundary. Only hashes are stored."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass

from cloud_gpu_controller.db import Database

ROLES = ("admin", "agent")


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    projects: tuple[str, ...]

    def can_access(self, project: str) -> bool:
        return "*" in self.projects or project in self.projects

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, name: str, *, role: str, projects: list[str]) -> str:
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        if role == "agent" and "*" in projects:
            raise ValueError("agent tokens must name their projects explicitly")
        token = "cgct_" + secrets.token_urlsafe(32)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO principals(name, role, projects, token_hash) VALUES (?, ?, ?, ?)",
                (name, role, json.dumps(sorted(projects)), _hash(token)),
            )
            conn.execute("INSERT INTO audit_log(actor, action, detail) VALUES ('admin', 'token_create', ?)",
                         (json.dumps({"name": name, "role": role, "projects": projects}),))
        return token

    def revoke(self, name: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE principals SET revoked = 1 WHERE name = ?", (name,))

    def authenticate(self, token: str | None) -> Principal | None:
        if not token:
            return None
        digest = _hash(token)
        row = self.db.conn.execute(
            "SELECT name, role, projects, token_hash FROM principals WHERE token_hash = ? AND revoked = 0", (digest,)
        ).fetchone()
        if row is None or not hmac.compare_digest(row["token_hash"], digest):
            return None
        return Principal(row["name"], row["role"], tuple(json.loads(row["projects"])))
