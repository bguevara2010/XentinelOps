from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app
from xentinelops_llm import MockProvider


class IncidentChatTest(unittest.TestCase):
    def test_questions_are_grounded_and_write_is_audited(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "incidents.sqlite3"
            config = root / "credentials.json"
            config.write_text(json.dumps({
                "lab-viewer": {"role": "viewer", "token_sha256": sha256(b"test-viewer").hexdigest()},
            }))
            env = {
                "XENTINELOPS_CHECKPOINT_DB": str(db),
                "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(config),
                "XENTINELOPS_EVIDENCE_MODE": "simulated",
                "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
                "XENTINELOPS_CONSOLE_CHAT_PROVIDER": "mock",
                "XENTINELOPS_SLACK_CHANNEL_ID": "",
            }
            with patch.dict("os.environ", env), TestClient(app) as api:
                original = api.post("/incidents", json={"report": "orders devuelve HTTP 502"}).json()
                path = f"/console/incidents/{original['incident_id']}/ask"
                headers = {"Authorization": "Bearer test-viewer"}
                with patch.object(MockProvider, "chat", wraps=MockProvider().chat) as provider:
                    missing = api.post(path, json={"question": "What evidence supports HTTP 502?"})
                    self.assertEqual(missing.status_code, 401)
                    supported = api.post(path, headers=headers, json={"question": "What evidence supports HTTP 502?"})
                    self.assertEqual(supported.status_code, 200, supported.text)
                    self.assertEqual(supported.json()["status"], "answered")
                    self.assertIn("HTTP 502", supported.json()["answer"])
                    self.assertIn("Simulated evidence", supported.json()["sources"][0]["label"])
                    absent = api.post(path, headers=headers, json={"question": "What was CPU usage during HTTP 502?"})
                    self.assertEqual(absent.json()["status"], "insufficient_evidence")
                    self.assertEqual(absent.json()["sources"], [])
                    denied = api.post(path, headers=headers, json={"question": "Escala inventory a 5 réplicas"})
                    self.assertEqual(denied.status_code, 403)
                    provider.assert_called_once()
                detail = api.get(f"/incidents/{original['incident_id']}").json()
                usage = detail.pop("model_usage")
                self.assertEqual(len(usage["calls"]), 1)
                call = usage["calls"][0]
                self.assertTrue(call["simulated"])
                self.assertEqual(call["provider"], "mock")
                self.assertIsNone(usage["measured_total_tokens"])
                self.assertEqual(usage["incomplete_usage_call_ids"], [call["call_id"]])
                self.assertEqual(detail, {key: value for key, value in original.items() if key != "model_usage"})
            with closing(sqlite3.connect(db)) as connection:
                rows = connection.execute("""
                    SELECT action, incident_id, outcome, identity FROM incident_authorization_audit ORDER BY id
                """).fetchall()
            self.assertEqual(rows, [
                ("incident.ask", original["incident_id"], "unauthenticated", None),
                ("incident.ask", original["incident_id"], "allowed", "lab-viewer"),
                ("incident.ask", original["incident_id"], "allowed", "lab-viewer"),
                ("incident.chat.write", original["incident_id"], "forbidden", "lab-viewer"),
            ])
