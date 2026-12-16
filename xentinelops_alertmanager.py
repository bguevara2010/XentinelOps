"""Validate Alertmanager alerts and reserve stable incident IDs in SQLite."""

from datetime import datetime, timezone
import re
from sqlite3 import Connection
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator

AlertStatus = Literal["firing", "resolved"]
RFC3339 = re.compile(
    r"(?P<seconds>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]{1,9}))?(?P<offset>Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def normalize_timestamp(value: str) -> str:
    match = RFC3339.fullmatch(value)
    if not match:
        raise ValueError("startsAt must be an RFC 3339 timestamp with a timezone")
    try:
        seconds = datetime.fromisoformat(match["seconds"] + match["offset"]).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("startsAt contains an invalid date or time") from exc
    fraction = (match["fraction"] or "").ljust(9, "0")
    return f"{seconds.replace(tzinfo=None).isoformat()}.{fraction}Z"


class Alert(BaseModel):
    status: AlertStatus
    fingerprint: Annotated[str, Field(min_length=1)]
    startsAt: str
    labels: dict[str, str]
    annotations: dict[str, str] = Field(default_factory=dict)

    @field_validator("fingerprint")
    @classmethod
    def validate_fingerprint(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("fingerprint must not be blank")
        return value

    @field_validator("startsAt")
    @classmethod
    def normalize_start(cls, value: str) -> str:
        return normalize_timestamp(value)

    def incident_report(self) -> str:
        name = self.labels.get("alertname") or "Alertmanager alert"
        service = self.labels.get("service") or self.labels.get("job")
        prefix = f"{service[:128]}: " if service else ""
        detail = self.annotations.get("summary")
        return f"{prefix}{name}"[:2000] if not detail else f"{prefix}{name} — {detail}"[:2000]


class WebhookPayload(BaseModel):
    status: AlertStatus
    alerts: list[Alert]


class AlertResult(BaseModel):
    fingerprint: str
    startsAt: str
    status: AlertStatus
    incident_id: UUID | None


class WebhookResult(BaseModel):
    alerts: list[AlertResult]


class AlertOccurrences:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS alertmanager_occurrences (
                    fingerprint TEXT NOT NULL,
                    starts_at TEXT NOT NULL,
                    incident_id TEXT NOT NULL UNIQUE,
                    report TEXT NOT NULL,
                    PRIMARY KEY (fingerprint, starts_at)
                )
            """)

    def reserve(self, alert: Alert) -> tuple[UUID, str]:
        key = (alert.fingerprint, alert.startsAt)
        with self.connection:
            self.connection.execute("""
                INSERT INTO alertmanager_occurrences (fingerprint, starts_at, incident_id, report)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(fingerprint, starts_at) DO NOTHING
            """, (*key, str(uuid4()), alert.incident_report()))
            incident_id, report = self.connection.execute("""
                SELECT incident_id, report FROM alertmanager_occurrences
                WHERE fingerprint = ? AND starts_at = ?
            """, key).fetchone()
        return UUID(incident_id), report
