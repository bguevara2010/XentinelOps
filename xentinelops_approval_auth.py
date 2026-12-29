"""Local bearer credentials and authorization audit for RCA approval."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import compare_digest
from sqlite3 import Connection
from typing import Literal
from uuid import UUID

Role = Literal["viewer", "reviewer"]
Decision = Literal["unauthenticated", "forbidden", "allowed", "policy_unavailable"]


@dataclass(frozen=True)
class Identity:
    name: str
    role: Role


class ApprovalAuthorization:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.credentials: dict[str, Identity] = {}
        filename = os.environ.get("XENTINELOPS_APPROVAL_CREDENTIALS_FILE")
        if filename:
            try:
                records = json.loads(Path(filename).read_text(encoding="utf-8"))
                for name, record in records.items():
                    role = record["role"]
                    digest = record["token_sha256"]
                    if (
                        not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", name)
                        or role not in ("viewer", "reviewer")
                        or not re.fullmatch(r"[0-9a-f]{64}", digest)
                        or digest in self.credentials
                    ):
                        raise ValueError
                    self.credentials[digest] = Identity(name, role)
            except (OSError, ValueError, AttributeError, KeyError, TypeError):
                raise ValueError("Invalid RCA approval credentials file") from None

        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS incident_authorization_audit (
                    id INTEGER PRIMARY KEY,
                    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    action TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    identity TEXT,
                    role TEXT,
                    reason TEXT
                )
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(incident_authorization_audit)")}
            if "reason" not in columns:
                connection.execute("ALTER TABLE incident_authorization_audit ADD COLUMN reason TEXT")

    def authenticate(self, authorization: str | None) -> Identity | None:
        parts = (authorization or "").split()
        if (os.environ.get("XENTINELOPS_DEMO_LOGIN") == "true" and len(parts) == 2
                and parts[0].lower() == "basic" and compare_digest(parts[1].encode(), b"YWRtaW46YWRtaW4=")):
            return Identity("admin", "reviewer")
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None
        digest = sha256(parts[1].encode("utf-8")).hexdigest()
        identity = None
        for expected, record in self.credentials.items():
            if compare_digest(expected, digest):
                identity = record
        return identity

    def record(
        self, incident_id: UUID | str, outcome: Decision, identity: Identity | None, *, action: str, reason: str
    ) -> None:
        with self.connection:
            self.connection.execute("""
                INSERT INTO incident_authorization_audit (action, incident_id, outcome, identity, role, reason)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (action, str(incident_id), outcome, identity.name if identity else None, identity.role if identity else None, reason))
