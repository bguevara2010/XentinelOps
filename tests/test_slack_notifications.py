from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from slack_sdk.errors import SlackApiError
from slack_sdk.web import SlackResponse

from xentinelops_incidents import app


class SlackNotificationTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = Path(directory) / "incidents.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(self.db),
            "XENTINELOPS_EVIDENCE_MODE": "simulated",
            "XENTINELOPS_SLACK_CHANNEL_ID": "C012TEST",
            "SLACK_BOT_TOKEN": "test-token",
        }))
        self.client = self.enterContext(patch("xentinelops_slack_notifications.WebClient"))
        self.post_message = self.client.return_value.chat_postMessage
        self.payload = json.loads(
            (Path(__file__).parent / "fixtures/alertmanager-inventory-firing.json").read_text()
        )

    def saved_delivery(self, incident_id):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("""
                SELECT status, message_ts, error FROM incident_slack_deliveries WHERE incident_id = ?
            """, (incident_id,)).fetchone()

    def deliver(self):
        with TestClient(app) as api:
            result = api.post("/webhooks/alertmanager", json=self.payload)
            self.assertEqual(result.status_code, 200, result.text)
            incident_id = result.json()["alerts"][0]["incident_id"]
            incident = api.get(f"/incidents/{incident_id}").json()
            self.assertEqual(incident["status"], "completed")
            return incident_id

    def test_confirmed_publication_is_deduplicated_after_restart(self):
        self.post_message.return_value = {"ok": True, "ts": "123.456"}
        incident_id = self.deliver()
        self.assertEqual(self.saved_delivery(incident_id), ("confirmed", "123.456", None))
        self.assertEqual(self.deliver(), incident_id)
        self.post_message.assert_called_once()
        for field in ("InventoryHighErrorRate", "inventory", incident_id, "completed", "Simulated evidence: yes"):
            self.assertIn(field, self.post_message.call_args.kwargs["text"])
        self.assertEqual(self.post_message.call_args.kwargs["channel"], "C012TEST")
        self.assertEqual(self.client.call_args.kwargs["retry_handlers"], [])

    def test_slack_rejection_preserves_incident(self):
        rejection = SlackResponse(
            client=None, http_verb="POST", api_url="https://slack.com/api/chat.postMessage",
            req_args={}, data={"ok": False, "error": "not_in_channel"}, headers={}, status_code=200,
        )
        self.post_message.side_effect = SlackApiError("rejected", rejection)
        incident_id = self.deliver()
        self.assertEqual(self.saved_delivery(incident_id), ("failed", None, "not_in_channel"))

    def test_uncertain_delivery_is_not_retried_after_restart(self):
        self.post_message.side_effect = TimeoutError("response lost")
        incident_id = self.deliver()
        self.assertEqual(self.saved_delivery(incident_id), ("uncertain", None, "TimeoutError"))
        self.assertEqual(self.deliver(), incident_id)
        self.post_message.assert_called_once()
