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


class OPAUnavailableTest(unittest.TestCase):
    def test_protected_routes_fail_closed_and_record_reason(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "incidents.sqlite3"
            credentials = root / "auth.json"
            credentials.write_text(json.dumps({
                "reviewer": {"role": "reviewer", "token_sha256": sha256(b"local-test").hexdigest()},
            }))
            env = {
                "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(credentials),
                "XENTINELOPS_CHECKPOINT_DB": str(db),
                "XENTINELOPS_EVIDENCE_MODE": "simulated",
                "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
                "XENTINELOPS_CONSOLE_CHAT_PROVIDER": "mock",
                "XENTINELOPS_SLACK_CHANNEL_ID": "",
                "XENTINELOPS_OPA_URL": "http://127.0.0.1:18181",
            }
            with patch.dict("os.environ", env), patch("xentinelops_incidents.RCA_DIR", root / "rca"), TestClient(app) as api:
                opened = api.post("/incidents", json={"report": "orders HTTP 502"}).json()
                path = f"/incidents/{opened['incident_id']}"
                closed = api.post(path + "/close", json={
                    "resolved_at": "2026-12-16T17:00:00Z",
                    "action": "Restored inventory.",
                    "recovery_verification": "HTTP 200.",
                    "laboratory": True,
                }).json()
                headers = {"Authorization": "Bearer local-test"}
                with patch("xentinelops_opa.urlopen", side_effect=TimeoutError) as transport, patch(
                    "xentinelops_incidents.answer_question"
                ) as answer:
                    responses = [
                        api.get("/console" + path, headers=headers),
                        api.post("/console" + path + "/ask", headers=headers, json={"question": "What happened?"}),
                        api.post(path + "/rca/approve", headers=headers),
                    ]
                    self.assertEqual([r.status_code for r in responses], [503, 503, 503])
                    answer.assert_not_called()
                    self.assertEqual(transport.call_count, 3)
                    payload = json.loads(transport.call_args.args[0].data)["input"]
                    self.assertEqual(payload, {"identity": "reviewer", "role": "reviewer",
                                              "incident_id": opened["incident_id"], "action": "rca.approve"})
                self.assertEqual(api.get(path).json(), closed)
                self.assertFalse((root / "rca").exists())
            with closing(sqlite3.connect(db)) as connection:
                rows = connection.execute("""
                    SELECT action, outcome, reason, identity FROM incident_authorization_audit ORDER BY id
                """).fetchall()
            self.assertEqual(rows, [
                (action, "policy_unavailable", "opa_unavailable", "reviewer")
                for action in ("incident.read", "incident.ask", "rca.approve")
            ])
