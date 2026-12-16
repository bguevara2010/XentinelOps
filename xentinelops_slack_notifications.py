"""Persist Slack notification attempts for Alertmanager incidents."""

import re
from sqlite3 import Connection

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from xentinelops_alertmanager import Alert


class SlackNotifications:
    def __init__(self, connection: Connection, channel_id: str, token: str) -> None:
        self.connection = connection
        self.channel_id = channel_id
        self.client = WebClient(token=token, timeout=10, retry_handlers=[])
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS incident_slack_deliveries (
                    incident_id TEXT PRIMARY KEY,
                    channel_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message_ts TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def notify(self, alert: Alert, incident: dict) -> None:
        incident_id = incident["incident_id"]
        with self.connection:
            inserted = self.connection.execute("""
                INSERT INTO incident_slack_deliveries (incident_id, channel_id, status, error)
                VALUES (?, ?, 'uncertain', 'attempt_started')
                ON CONFLICT(incident_id) DO NOTHING
            """, (incident_id, self.channel_id)).rowcount
        if not inserted:
            return

        name = alert.labels.get("alertname") or "Alertmanager alert"
        service = alert.labels.get("service") or incident["affected_service"]
        evidence = incident["evidence"]
        simulated = "yes" if any(item["simulated"] for item in evidence) else "no"
        if not evidence:
            simulated = "unavailable"
        message = (
            f"Alert: {name[:256]}\n"
            f"Service: {service[:128]}\n"
            f"Incident ID: {incident_id}\n"
            f"Status: {incident['status']}\n"
            f"Simulated evidence: {simulated}"
        )

        status, message_ts, error = "uncertain", None, "invalid_slack_response"
        try:
            response = self.client.chat_postMessage(channel=self.channel_id, text=message, mrkdwn=False)
            if response.get("ok") is True and isinstance(response.get("ts"), str) and response["ts"]:
                status, message_ts, error = "confirmed", response["ts"], None
        except SlackApiError as exc:
            code = exc.response.get("error")
            error = code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,80}", code) else "slack_api_error"
            if exc.response.get("ok") is False and exc.response.status_code < 500 and error not in {
                "internal_error", "fatal_error", "request_timeout", "service_unavailable",
            }:
                status = "failed"
        except Exception as exc:
            error = type(exc).__name__

        with self.connection:
            self.connection.execute("""
                UPDATE incident_slack_deliveries
                SET status = ?, message_ts = ?, error = ?, updated_at = CURRENT_TIMESTAMP
                WHERE incident_id = ?
            """, (status, message_ts, error, incident_id))
