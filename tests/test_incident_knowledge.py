from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app
from xentinelops_rag import KnowledgeLookupError


class IncidentKnowledgeTest(unittest.TestCase):
    def test_empty_and_failed_lookup_preserve_simulated_diagnosis(self):
        for status, failure in (("failed", KnowledgeLookupError("timeout")), ("no_results", None)):
            with self.subTest(status=status), TemporaryDirectory() as tmp, patch.dict("os.environ", {
                "XENTINELOPS_CHECKPOINT_DB": str(Path(tmp) / "incidents.sqlite3"),
                "XENTINELOPS_EVIDENCE_MODE": "simulated",
                "XENTINELOPS_ENABLE_KNOWLEDGE": "true",
                "XENTINELOPS_SLACK_CHANNEL_ID": "",
            }), patch("xentinelops_rag.lookup", return_value=[], side_effect=failure) as lookup:
                with TestClient(app) as api:
                    response = api.post("/incidents", json={"report": "orders devuelve HTTP 502 al consultar inventory"})
                    self.assertEqual(response.status_code, 201)
                    incident = response.json()
                    self.assertEqual(incident["knowledge_context"], {"status": status, "fragments": []})
                    self.assertEqual(incident["status"], "completed")
                    self.assertEqual(incident["diagnosis"]["model"], "mock")
                    self.assertTrue(incident["evidence"][0]["simulated"])
                    self.assertEqual(api.get(f"/incidents/{incident['incident_id']}").json(), incident)
                lookup.assert_called_once_with(
                    "orders devuelve HTTP 502 al consultar inventory\nAffected service: orders"
                )
