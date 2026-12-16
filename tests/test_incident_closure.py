from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app


class IncidentClosureTest(unittest.TestCase):
    def test_close_is_persisted_and_idempotent(self):
        payload = {
            "resolved_at": "2026-12-16T17:00:00Z",
            "action": "Disabled the controlled inventory fault.",
            "recovery_verification": "Orders returned HTTP 200.",
            "laboratory": True,
        }
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(Path(tmp) / "incidents.sqlite3"),
            "XENTINELOPS_EVIDENCE_MODE": "simulated",
            "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
            "XENTINELOPS_SLACK_CHANNEL_ID": "",
        }):
            with TestClient(app) as api:
                opened = api.post("/incidents", json={"report": "orders returns HTTP 502"}).json()
                path = f"/incidents/{opened['incident_id']}"
                response = api.post(path + "/close", json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                closed = response.json()
                self.assertEqual(closed["status"], opened["status"])
                self.assertEqual(closed["diagnosis"], opened["diagnosis"])
                self.assertEqual(closed["closure"]["cause_status"], "unverified")
                self.assertIn("Laboratory incident **Yes**", closed["rca_markdown"])
                self.assertIn("Contains simulated evidence **Yes**", closed["rca_markdown"])
                self.assertIn("Orders returned HTTP 200", closed["rca_markdown"])
            with TestClient(app) as restarted:
                self.assertEqual(restarted.get(path).json(), closed)
                equivalent = {**payload, "resolved_at": "2026-12-16T11:00:00-06:00"}
                self.assertEqual(restarted.post(path + "/close", json=equivalent).json(), closed)
                changed = {**payload, "confirmed_cause": "Unexpected upstream HTTP 500"}
                self.assertEqual(restarted.post(path + "/close", json=changed).status_code, 409)

    def test_pending_incident_cannot_close(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(Path(tmp) / "incidents.sqlite3"),
            "XENTINELOPS_EVIDENCE_MODE": "simulated",
            "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
            "XENTINELOPS_SLACK_CHANNEL_ID": "",
        }), TestClient(app) as api:
            opened = api.post("/incidents", json={
                "report": "inventory failed", "pause_before_diagnosis": True,
            }).json()
            path = f"/incidents/{opened['incident_id']}"
            payload = {
                "resolved_at": "2026-12-16T17:00:00Z",
                "action": "Restored the original readiness probe.",
                "recovery_verification": "Inventory reached 1/1.",
                "laboratory": True,
                "confirmed_cause": "The controlled readiness probe failed.",
            }
            self.assertEqual(api.post(path + "/close", json=payload).status_code, 409)
            self.assertEqual(api.post(path + "/resume").status_code, 200)
            response = api.post(path + "/close", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["closure"]["cause_status"], "confirmed")
            self.assertIn(payload["confirmed_cause"], response.json()["rca_markdown"])
