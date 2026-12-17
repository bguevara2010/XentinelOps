from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app
from xentinelops_llm import ChatResult, ChatUsage, ProviderError


class IncidentModelUsageTest(unittest.TestCase):
    def test_ollama_usage_is_persisted_without_repeating_inference_on_get(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            credentials = root / "credentials.json"
            credentials.write_text(json.dumps({
                "lab-viewer": {"role": "viewer", "token_sha256": sha256(b"test-viewer").hexdigest()},
            }))
            environment = {
                "XENTINELOPS_CHECKPOINT_DB": str(root / "incidents.sqlite3"),
                "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(credentials),
                "XENTINELOPS_EVIDENCE_MODE": "simulated",
                "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
                "XENTINELOPS_CONSOLE_CHAT_PROVIDER": "ollama",
                "XENTINELOPS_CONSOLE_CHAT_MODEL": "test-ollama",
                "XENTINELOPS_INCIDENT_OUTPUT_TOKEN_BUDGET": "256",
                "XENTINELOPS_SLACK_CHANNEL_ID": "",
            }
            with patch.dict("os.environ", environment), patch("xentinelops_incidents.OllamaProvider") as factory:
                provider = factory.return_value
                provider.chat.side_effect = [
                    ChatResult("1", "test-ollama", ChatUsage(12, 3), latency_ms=41.5),
                    ChatResult("1", "test-ollama", ChatUsage(0), latency_ms=23.0),
                    ProviderError("unavailable"),
                ]
                headers = {"Authorization": "Bearer test-viewer"}
                with TestClient(app) as api:
                    created = api.post("/incidents", json={"report": "orders devuelve HTTP 502"}).json()
                    incident = created["incident_id"]
                    path = f"/console/incidents/{incident}"
                    for _ in range(3):
                        response = api.post(path + "/ask", headers=headers, json={"question": "What supports HTTP 502?"})
                        self.assertEqual(response.status_code, 200, response.text)
                    usage = response.json()["model_usage"]
                    first, partial, failed = usage["calls"]
                    self.assertEqual((first["operation"], first["provider"], first["model"]),
                                     ("incident_chat", "ollama", "test-ollama"))
                    self.assertEqual((first["input_tokens"], first["output_tokens"], first["latency_ms"]), (12, 3, 41.5))
                    self.assertEqual((partial["input_tokens"], partial["output_tokens"]), (0, None))
                    self.assertEqual(failed["outcome"], "failed")
                    self.assertIsNone(failed["input_tokens"])
                    self.assertEqual(usage["incomplete_usage_call_ids"], [partial["call_id"], failed["call_id"]])
                    self.assertEqual(usage["measured_input_tokens"], 12)
                    self.assertEqual(usage["measured_output_tokens"], 3)
                    self.assertEqual(usage["measured_total_tokens"], 15)
                    self.assertEqual(usage["output_budget"]["confirmed"], 3)
                    self.assertEqual(usage["output_budget"]["reserved"], 32)
                    cost = usage["inference_cost"]
                    self.assertEqual(cost["status"], "not_applicable")
                    self.assertIsNone(cost["total_usd"])
                    self.assertTrue(all(call["reason"] == "local_inference" for call in cost["calls"]))
                with TestClient(app) as restarted:
                    self.assertEqual(restarted.get(path, headers=headers).json()["incident"]["model_usage"], usage)
                    self.assertEqual(restarted.get(f"/incidents/{incident}").json()["model_usage"], usage)
                self.assertEqual(provider.chat.call_count, 3)
