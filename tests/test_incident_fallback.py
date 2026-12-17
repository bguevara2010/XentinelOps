import asyncio
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from mcp import ClientSession

from xentinelops_fallback import DeploymentHealthFallback, call_deployment_health
from xentinelops_incidents import app
from xentinelops_llm import ChatResult, ChatUsage, ProviderError


class IncidentFallbackTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db_path = Path(directory) / "incidents.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(self.db_path),
            "XENTINELOPS_EVIDENCE_MODE": "a2a",
            "XENTINELOPS_ENABLE_FALLBACK": "true",
            "XENTINELOPS_MCP_URL": "http://127.0.0.1:18084/mcp",
            "XENTINELOPS_MCP_TIMEOUT": "4",
            "XENTINELOPS_BEDROCK_MODEL_ID": "test-model",
            "XENTINELOPS_FALLBACK_MAX_OUTPUT_TOKENS": "19",
        }))
        self.a2a = self.enterContext(patch("xentinelops_a2a.urlopen", side_effect=TimeoutError))
        self.mcp = self.enterContext(patch("xentinelops_fallback.call_deployment_health"))
        self.mcp.return_value = SimpleNamespace(isError=False, structuredContent={
            "namespace": "xentinelops-demo",
            "deployment": "inventory",
            "desired_replicas": 1,
            "ready_replicas": 0,
            "available_replicas": 0,
        })
        self.factory = self.enterContext(patch("xentinelops_fallback.BedrockProvider"))
        self.provider = self.factory.return_value
        self.provider.chat.return_value = ChatResult(
            "Inventory has no available replicas.", "test-model", ChatUsage(12, 6),
        )

    def submit(self, **options):
        with TestClient(app) as api:
            response = api.post("/incidents", json={"report": "orders devuelve HTTP 502", **options})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def assert_persisted(self, incident):
        with TestClient(app) as restarted:
            self.assertEqual(restarted.get(f"/incidents/{incident['incident_id']}").json(), incident)

    def reservations(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            return db.execute("SELECT incident_id, provider, model, reason FROM incident_fallback_attempts").fetchall()

    def test_success_reserves_before_call_and_persists_separate_summary(self):
        expected_answer = self.provider.chat.return_value

        def answer(_messages):
            self.assertEqual(len(self.reservations()), 1)
            return expected_answer

        self.provider.chat.side_effect = answer
        incident = self.submit()
        self.mcp.assert_awaited_once_with("http://127.0.0.1:18084/mcp", 4, "xentinelops-demo", "inventory")
        self.assertEqual(self.factory.call_args.kwargs["max_output_tokens"], 19)
        self.provider.chat.assert_called_once()
        self.assertEqual(incident["status"], "completed")
        self.assertEqual(incident["evidence"][0]["reason"], "a2a_timeout")
        self.assertEqual(incident["evidence"][1]["source"], "direct_mcp")
        self.assertEqual(incident["diagnosis"]["finding"], "no_available_replicas")
        self.assertEqual(incident["diagnosis"]["observed"], incident["evidence"][1])
        self.assertEqual(incident["fallback_summary"], {
            "reason": "a2a_timeout",
            "provider": "bedrock",
            "model": "test-model",
            "status": "completed",
            "input_tokens": 12,
            "output_tokens": 6,
            "text": "Inventory has no available replicas.",
            "error": None,
        })
        self.assertEqual(self.reservations(), [(incident["incident_id"], "bedrock", "test-model", "a2a_timeout")])
        self.assert_persisted(incident)

    def test_mcp_failure_and_wrong_target_skip_model(self):
        self.mcp.return_value.isError = True
        incident = self.submit()
        self.assertEqual(incident["status"], "investigation_incomplete")
        self.assertIsNone(incident["diagnosis"])
        self.assertEqual(incident["fallback_summary"]["error"], "mcp_tool_error")
        self.assert_persisted(incident)

        self.mcp.return_value.isError = False
        self.mcp.return_value.structuredContent["deployment"] = "orders"
        invalid = self.submit()
        self.assertEqual(invalid["fallback_summary"]["error"], "invalid_mcp_result")
        self.assertIsNone(invalid["diagnosis"])
        self.assertEqual(len(invalid["evidence"]), 1)
        self.provider.chat.assert_not_called()
        self.assertEqual(self.reservations(), [])

    def test_provider_failure_retains_verified_evidence(self):
        self.provider.chat.side_effect = ProviderError("mock provider unavailable")
        incident = self.submit()
        self.assertEqual(incident["status"], "completed")
        self.assertTrue(incident["evidence"][1]["verified"])
        self.assertEqual(incident["diagnosis"]["observed"]["available_replicas"], 0)
        self.assertEqual(incident["fallback_summary"]["status"], "failed")
        self.assertEqual(incident["fallback_summary"]["error"], "summary_provider_error")
        self.assertIsNone(incident["fallback_summary"]["text"])
        self.assert_persisted(incident)

    def test_reopen_after_summary_result_is_lost_does_not_call_provider_again(self):
        paused = self.submit(pause_before_diagnosis=True)
        self.assertEqual(paused["pending_nodes"], ["finish_fallback"])
        self.assertTrue(paused["evidence"][1]["verified"])
        self.assertEqual(self.reservations(), [])
        path = f"/incidents/{paused['incident_id']}"
        summarize = DeploymentHealthFallback.summarize

        def lose_result(instance, *args):
            summarize(instance, *args)
            raise RuntimeError("simulated worker failure before writing the summary checkpoint")

        with patch.object(DeploymentHealthFallback, "summarize", autospec=True, side_effect=lose_result):
            with TestClient(app, raise_server_exceptions=False) as api:
                self.assertEqual(api.post(path + "/resume").status_code, 500)

        self.provider.chat.assert_called_once()
        self.assertEqual(len(self.reservations()), 1)
        with TestClient(app) as restarted:
            self.assertTrue(restarted.get(path).json()["evidence"][1]["verified"])
            response = restarted.post(path + "/resume")
            self.assertEqual(response.status_code, 200, response.text)
            incident = response.json()
            self.assertEqual(restarted.post(path + "/resume").json(), incident)
        self.assertEqual(incident["fallback_summary"]["status"], "uncertain")
        self.assertEqual(incident["fallback_summary"]["error"], "attempt_already_recorded")
        self.assertEqual(incident["diagnosis"]["finding"], "no_available_replicas")
        self.provider.chat.assert_called_once()
        self.mcp.assert_awaited_once()
        self.assert_persisted(incident)

    def test_fallback_is_opt_in(self):
        with patch.dict("os.environ", {"XENTINELOPS_ENABLE_FALLBACK": "false"}):
            incident = self.submit()
        self.assertEqual(incident["status"], "investigation_incomplete")
        self.assertNotIn("fallback_summary", incident)
        self.factory.assert_not_called()
        self.mcp.assert_not_awaited()

    def test_text_only_does_not_trigger_fallback_even_when_enabled(self):
        def plain_text(request, timeout):
            event = {"id": json.loads(request.data)["id"], "result": {
                "taskId": "task", "status": {"message": {"role": "agent", "parts": [
                    {"kind": "text", "text": "Inventory is fine."},
                ]}},
            }}
            return BytesIO(f"data: {json.dumps(event)}\n\n".encode())

        self.a2a.side_effect = plain_text
        incident = self.submit()
        self.assertEqual(incident["status"], "investigation_incomplete")
        self.assertEqual(incident["evidence"][0]["reason"], "missing_expected_tool_call")
        self.mcp.assert_not_awaited()
        self.provider.chat.assert_not_called()
        self.assertEqual(self.reservations(), [])

    def test_mcp_client_calls_named_tool(self):
        # Exercise the real helper, with only the SDK transport and session replaced.
        with patch("xentinelops_fallback.streamable_http_client") as transport, patch(
            "xentinelops_fallback.ClientSession", autospec=ClientSession
        ) as session_type:
            transport.return_value.__aenter__.return_value = ("read", "write", None)
            session = session_type.return_value.__aenter__.return_value
            result = asyncio.run(call_deployment_health("http://127.0.0.1:18084/mcp", 4, "xentinelops-demo", "inventory"))
            transport.assert_called_once_with("http://127.0.0.1:18084/mcp")
            session_type.assert_called_once_with("read", "write")
            session.initialize.assert_awaited_once()
            session.call_tool.assert_awaited_once_with("get_deployment_health", {
                "namespace": "xentinelops-demo", "deployment": "inventory",
            })
            self.assertIs(result, session.call_tool.return_value)
