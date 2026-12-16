from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app


class AlertmanagerTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = Path(directory) / "incidents.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(self.db),
            "XENTINELOPS_EVIDENCE_MODE": "simulated",
            "XENTINELOPS_SLACK_CHANNEL_ID": "",
        }))
        self.payload = json.loads(
            (Path(__file__).parent / "fixtures/alertmanager-inventory-firing.json").read_text()
        )

    def post(self, client):
        response = client.post("/webhooks/alertmanager", json=self.payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["alerts"]

    def reservations(self):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT incident_id FROM alertmanager_occurrences").fetchall()

    def test_repeat_restart_new_occurrence_and_resolved(self):
        with TestClient(app) as api:
            first, = self.post(api)
            self.assertEqual(self.post(api), [first])
            incident = api.get(f"/incidents/{first['incident_id']}").json()
            self.assertEqual(incident["affected_service"], "inventory")
            self.assertTrue(incident["evidence"][0]["simulated"])
        with TestClient(app) as restarted:
            alert, = self.payload["alerts"]
            alert["startsAt"] = "2026-12-15T16:10:00.123456789-06:00"
            self.assertEqual(self.post(restarted), [first])
            alert["startsAt"] = "2026-12-15T22:10:00.123456790Z"
            second, = self.post(restarted)
            self.assertNotEqual(second["incident_id"], first["incident_id"])
            self.payload["alerts"].append({**alert, "status": "resolved", "fingerprint": "new"})
            firing, resolved = self.post(restarted)
            self.assertEqual(firing, second)
            self.assertIsNone(resolved["incident_id"])
        self.assertEqual(len(self.reservations()), 2)

    def test_retry_after_reservation_failure(self):
        with TestClient(app, raise_server_exceptions=False) as api, patch(
            "xentinelops_incidents.start_incident", side_effect=RuntimeError("before checkpoint")
        ):
            response = api.post("/webhooks/alertmanager", json=self.payload)
            self.assertEqual(response.status_code, 500)
            (reserved_id,), = self.reservations()
            self.assertEqual(api.get(f"/incidents/{reserved_id}").status_code, 404)
        with TestClient(app) as restarted:
            result, = self.post(restarted)
            self.assertEqual(result["incident_id"], reserved_id)
            self.assertEqual(restarted.get(f"/incidents/{reserved_id}").json()["status"], "completed")
        self.assertEqual(self.reservations(), [(reserved_id,)])

    def test_concurrent_deliveries(self):
        with TestClient(app) as api, ThreadPoolExecutor(max_workers=4) as workers:
            responses = list(workers.map(lambda _: self.post(api), range(4)))
        self.assertEqual(responses, [responses[0]] * 4)
        self.assertEqual(self.reservations(), [(responses[0][0]["incident_id"],)])

    def test_invalid_batch_is_rejected_before_ingestion(self):
        alert, = self.payload["alerts"]
        self.payload["alerts"].append({**alert, "startsAt": "2026-12-15T22:10:00"})
        with TestClient(app) as api:
            self.assertEqual(api.post("/webhooks/alertmanager", json=self.payload).status_code, 422)
        self.assertEqual(self.reservations(), [])
