from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app


class RCAAuthorizationTest(unittest.TestCase):
    def test_authorization_audit_and_stable_approval(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "incidents.sqlite3"
            credentials_path = root / "credentials.json"
            tokens = {role: token_urlsafe(32) for role in ("viewer", "reviewer")}
            credentials_path.write_text(json.dumps({
                f"lab-{role}": {"role": role, "token_sha256": sha256(token.encode()).hexdigest()}
                for role, token in tokens.items()
            }))
            with patch.dict("os.environ", {
                "XENTINELOPS_CHECKPOINT_DB": str(db_path),
                "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(credentials_path),
                "XENTINELOPS_EVIDENCE_MODE": "simulated",
                "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
                "XENTINELOPS_SLACK_CHANNEL_ID": "",
            }), patch("xentinelops_incidents.RCA_DIR", root / "rca"), TestClient(app) as api:
                incident_id = api.post("/incidents", json={"report": "orders HTTP 502"}).json()["incident_id"]
                base = f"/incidents/{incident_id}"
                closed = api.post(base + "/close", json={
                    "resolved_at": "2026-12-16T17:00:00Z",
                    "action": "Restored laboratory settings.",
                    "recovery_verification": "HTTP 200 in the laboratory.",
                    "laboratory": True,
                }).json()
                path = base + "/rca/approve"
                document = root / "rca" / f"{incident_id}.md"
                for headers, expected in (
                    ({}, 401),
                    ({"Authorization": "Bearer invalid"}, 401),
                    ({"Authorization": f"Bearer {tokens['viewer']}", "X-Role": "reviewer"}, 403),
                ):
                    self.assertEqual(api.post(path, headers=headers).status_code, expected)
                    self.assertFalse(document.exists())
                    self.assertNotIn("rca_approval", api.get(base).json())

                for role in ("viewer", "reviewer"):
                    detail = api.get("/console" + base, headers={"Authorization": f"Bearer {tokens[role]}"})
                    self.assertEqual(detail.status_code, 200, detail.text)
                    self.assertEqual(detail.json()["role"], role)
                headers = {"Authorization": f"Bearer {tokens['reviewer']}"}
                response = api.post(path, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                approval = response.json()["rca_approval"]
                self.assertEqual(approval["approved_by"], "lab-reviewer")
                self.assertTrue(approval["approved_at"])
                self.assertEqual(approval["draft_sha256"], sha256(closed["rca_markdown"].encode()).hexdigest())
                original = document.read_bytes()
                self.assertIn(approval["draft_sha256"].encode(), original)
                self.assertEqual(api.post(path, headers=headers).json()["rca_approval"], approval)
                self.assertEqual(document.read_bytes(), original)

                # Simulate a stored legacy approval by removing the new fields.
                config = {"configurable": {"thread_id": incident_id}}
                legacy = {k: v for k, v in approval.items() if k not in ("approved_by", "draft_sha256")}
                app.state.graph.update_state(config, {"rca_approval": legacy})
                self.assertEqual(api.get(base).json()["rca_approval"], legacy)
                self.assertEqual(api.post(path, headers=headers).json()["rca_approval"], legacy)
            with closing(sqlite3.connect(db_path)) as db:
                audit = db.execute("""
                    SELECT action, incident_id, outcome, identity, role
                    FROM incident_authorization_audit WHERE action = 'rca.approve' ORDER BY id
                """).fetchall()
            self.assertEqual([row[2:] for row in audit], [
                ("unauthenticated", None, None), ("unauthenticated", None, None),
                ("forbidden", "lab-viewer", "viewer"),
                ("allowed", "lab-reviewer", "reviewer"),
                ("allowed", "lab-reviewer", "reviewer"),
                ("allowed", "lab-reviewer", "reviewer"),
            ])
            self.assertTrue(all(row[:2] == ("rca.approve", incident_id) for row in audit))
            for token in tokens.values():
                self.assertNotIn(token, repr(audit))
                self.assertNotIn(token.encode(), original)
