import json
import os
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app


class IncidentA2ATest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(Path(directory) / "incidents.sqlite3"),
            "XENTINELOPS_EVIDENCE_MODE": "a2a",
            "XENTINELOPS_ENABLE_FALLBACK": "false",
            "XENTINELOPS_A2A_TIMEOUT": "2.5",
            "XENTINELOPS_A2A_URL": "http://127.0.0.1:18083/test",
        }))

    def submit_with_events(self, parts):
        def mock_stream(request, timeout):
            self.assertEqual(timeout, 2.5)
            self.assertEqual(request.full_url, "http://127.0.0.1:18083/test")
            payload = json.loads(request.data)
            self.assertEqual(payload["method"], "message/stream")
            self.assertIn("inventory en xentinelops-demo", payload["params"]["message"]["parts"][0]["text"])
            event = {"id": payload["id"], "result": {
                "taskId": "task", "status": {"message": {"role": "agent", "parts": parts}},
            }}
            return BytesIO(f"data: {json.dumps(event)}\n\n".encode())

        with TestClient(app) as api, patch("xentinelops_a2a.urlopen", side_effect=mock_stream), patch(
            "xentinelops_incidents.MockProvider"
        ) as mock:
            response = api.post("/incidents", json={"report": "orders devuelve HTTP 502"})
            mock.assert_not_called()
        self.assertEqual(response.status_code, 201, response.text)
        incident = response.json()
        self.assertEqual(incident["affected_service"], "orders")
        self.assertEqual(incident["pending_nodes"], [])
        with TestClient(app) as restarted_api:
            self.assertEqual(restarted_api.get(f"/incidents/{incident['incident_id']}").json(), incident)
        return incident

    def test_text_without_tool_call(self):
        incident = self.submit_with_events([{"kind": "text", "text": "Inventory supposedly has 42 replicas."}])
        self.assertEqual(incident["status"], "investigation_incomplete")
        self.assertIsNone(incident["diagnosis"])
        self.assertEqual(incident["evidence"][0], {
            "simulated": False,
            "verified": False,
            "source": "kagent_a2a",
            "namespace": "xentinelops-demo",
            "deployment": "inventory",
            "reason": "missing_expected_tool_call",
        })

    def test_response_must_match_call_id(self):
        target = {"namespace": "xentinelops-demo", "deployment": "inventory"}
        call = {"kind": "data", "metadata": {"adk_type": "function_call"},
                "data": {"name": "get_deployment_health", "id": "call-1", "args": target}}
        reply = {"kind": "data", "metadata": {"adk_type": "function_response"}, "data": {
            "name": "get_deployment_health",
            "id": "call-2",
            "response": {"output": {**target, "desired_replicas": 1,
                                    "ready_replicas": 1, "available_replicas": 1}},
        }}
        self.assertEqual(self.submit_with_events([call, reply])["evidence"][0]["reason"], "missing_tool_result")
        reply["data"]["id"] = "call-1"
        reply["data"]["response"]["output"]["ready_replicas"] = True
        self.assertEqual(self.submit_with_events([call, reply])["evidence"][0]["reason"], "invalid_tool_result")
        for available, finding in ((1, "desired_availability_met"), (0, "no_available_replicas")):
            with self.subTest(available=available):
                reply["data"]["response"]["output"].update(
                    ready_replicas=available, available_replicas=available
                )
                incident = self.submit_with_events([call, reply])
                evidence = incident["evidence"][0]
                diagnosis = incident["diagnosis"]
                self.assertEqual(incident["status"], "completed")
                self.assertTrue(evidence["verified"])
                self.assertEqual(diagnosis["invocation_id"], "call-1")
                self.assertEqual(diagnosis["observed"], evidence)
                self.assertEqual(diagnosis["observed"]["desired_replicas"], 1)
                self.assertEqual(diagnosis["observed"]["available_replicas"], available)
                self.assertEqual(diagnosis["finding"], finding)
                self.assertEqual(diagnosis["cause_status"], "unverified")
                self.assertTrue(diagnosis["unchecked"])

    def test_timeout_is_unverified(self):
        with TestClient(app) as api, patch("xentinelops_a2a.urlopen", side_effect=TimeoutError):
            incident = api.post("/incidents", json={"report": "inventory is slow"}).json()
        self.assertEqual(incident["status"], "investigation_incomplete")
        self.assertEqual(incident["evidence"][0]["reason"], "a2a_timeout")
        self.assertIsNone(incident["diagnosis"])

    def test_needs_context_skips_a2a(self):
        with TestClient(app) as api, patch("xentinelops_a2a.urlopen") as transport:
            incident = api.post("/incidents", json={"report": "Something failed"}).json()
            transport.assert_not_called()
        self.assertEqual(incident["status"], "needs_context")
        self.assertEqual(incident["evidence"], [])

    def test_simulated_default_still_diagnoses(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(Path(directory) / "simulated.sqlite3"),
        }):
            os.environ.pop("XENTINELOPS_EVIDENCE_MODE", None)
            with TestClient(app) as client, patch("xentinelops_a2a.urlopen") as transport:
                incident = client.post("/incidents", json={"report": "orders devuelve HTTP 502"}).json()
                transport.assert_not_called()
            with TestClient(app) as restarted_api:
                self.assertEqual(restarted_api.get(f"/incidents/{incident['incident_id']}").json(), incident)
        self.assertEqual(incident["status"], "completed")
        self.assertTrue(incident["evidence"][0]["simulated"])
        self.assertEqual(incident["diagnosis"]["model"], "mock")
