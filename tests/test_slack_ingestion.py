from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from xentinelops_slack import register_command

INCIDENT_ID = "cdc36544-7762-454c-90cc-c703cf14ae60"


class SlackIngestionTest(unittest.TestCase):
    def setUp(self):
        app = Mock()
        register_command(app, "http://127.0.0.1:18086/")
        app.command.assert_called_once_with("/xentinelops")
        self.handler = app.command.return_value.call_args.args[0]
        self.slack = Mock()
        self.http = self.enterContext(patch("xentinelops_slack.urlopen"))

    def handle(self, text):
        self.handler(self.slack.ack, self.slack.respond, {"text": text})
        self.slack.ack.assert_called_once_with()
        self.assertEqual(self.slack.respond.call_args.kwargs["response_type"], "ephemeral")

    def test_ack_precedes_post_and_reports_incident(self):
        def create(request, timeout):
            self.slack.ack.assert_called_once_with()
            self.slack.respond.assert_called_once_with(
                text="Report received. I’m starting the investigation…", response_type="ephemeral",
            )
            self.assertEqual(request.full_url, "http://127.0.0.1:18086/incidents")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(json.loads(request.data), {"report": "orders devuelve HTTP 502"})
            return BytesIO(json.dumps({"incident_id": INCIDENT_ID, "status": "completed"}).encode())

        self.http.side_effect = create
        self.handle("  orders devuelve HTTP 502  ")
        self.http.assert_called_once()
        self.assertIn(INCIDENT_ID, self.slack.respond.call_args.kwargs["text"])
        self.assertIn("completed", self.slack.respond.call_args.kwargs["text"])
        self.assertIn("is open in XentinelOps", self.slack.respond.call_args.kwargs["text"])
        self.assertEqual(self.slack.respond.call_count, 2)

    def test_status_links_to_existing_closed_ticket(self):
        self.http.return_value = BytesIO(json.dumps({
            "incident_id": INCIDENT_ID, "status": "completed", "closure": {"resolution": "restored"},
        }).encode())

        self.handle(f"status {INCIDENT_ID}")

        request = self.http.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, f"http://127.0.0.1:18086/incidents/{INCIDENT_ID}")
        message = self.slack.respond.call_args.kwargs["text"]
        self.assertIn("is closed in XentinelOps", message)
        self.assertIn(f"/console?incident={INCIDENT_ID}", message)

    def test_blank_report_does_not_call_api(self):
        self.handle("   ")
        self.http.assert_not_called()
        self.assertIn("Usage", self.slack.respond.call_args.kwargs["text"])

    def test_http_error_returns_brief_message(self):
        self.http.side_effect = HTTPError("http://localhost/incidents", 503, "secret detail", {}, None)
        self.handle("inventory falla")
        self.assertEqual(self.slack.respond.call_args.kwargs["text"], "Could not create the incident. Check the incident API.")

    def test_timeout_returns_brief_message(self):
        self.http.side_effect = TimeoutError("internal details")
        self.handle("inventory falla")
        self.assertEqual(self.slack.respond.call_args.kwargs["text"], "Could not confirm the incident. Check the incident API.")

    def test_invalid_response_returns_brief_message(self):
        self.http.return_value = BytesIO(b'{"status":"completed"}')
        self.handle("inventory falla")
        self.assertEqual(self.slack.respond.call_args.kwargs["text"], "Could not confirm the incident. Check the incident API.")
