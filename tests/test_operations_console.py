"""Operator console entry points enforce policy and expose verified read-only data."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app


class OperationsConsoleTest(unittest.TestCase):
    def test_overview_and_live_scopes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            credentials = root / "credentials.json"
            credentials.write_text(json.dumps({
                "lab-viewer": {"role": "viewer", "token_sha256": sha256(b"viewer").hexdigest()},
            }))
            env = {
                "XENTINELOPS_CHECKPOINT_DB": str(root / "incidents.sqlite3"),
                "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(credentials),
                "XENTINELOPS_EVIDENCE_MODE": "simulated",
                "XENTINELOPS_CONSOLE_PROMETHEUS_URL": "http://fixture",
                "XENTINELOPS_SLACK_CHANNEL_ID": "",
            }
            headers = {"Authorization": "Bearer viewer"}
            with patch.dict("os.environ", env), TestClient(app) as api:
                with patch.object(app.state.incident_policy, "decide", side_effect=self._decision):
                    self.assertEqual(api.get("/console/operations").status_code, 401)
                    self.assertEqual(api.get("/console/operations", headers=headers).json()["incidents"], [])
                    incident = api.post("/incidents", json={"report": "orders returns HTTP 502"}).json()
                    overview = api.get("/console/operations", headers=headers).json()
                    self.assertEqual(overview["identity"], "lab-viewer")
                    self.assertEqual(overview["incidents"][0]["id"], incident["incident_id"])

                    body = {"scope": "cluster", "service": "inventory", "question": "Check live status"}
                    self.assertIn("disabled", api.post("/console/operations/ask", headers=headers, json=body).json()["answer"])
                    with patch("xentinelops_incidents.deployment_status", return_value={"answer": "1 available"}) as health:
                        self.assertEqual(api.post("/console/operations/ask", headers=headers, json=body).json()["answer"], "1 available")
                        denied = api.post("/console/operations/ask", headers=headers, json={**body, "question": "Escala inventory a dos réplicas"})
                        self.assertEqual(denied.status_code, 403)
                        health.assert_called_once_with(None, "inventory")
                    with patch("xentinelops_incidents.application_status", return_value={"answer": "p95 10 ms"}) as metrics:
                        result = api.post("/console/operations/ask", headers=headers, json={**body, "scope": "application"})
                        self.assertEqual(result.json()["answer"], "p95 10 ms")
                        self.assertIn("observed_at", result.json())
                        metrics.assert_called_once_with("http://fixture", "inventory")

    @staticmethod
    def _decision(identity, action, incident_id, **context):
        if action == "incident.chat.write":
            return False, "chat_is_read_only"
        return action == "operations.read", "operations_read_role"
