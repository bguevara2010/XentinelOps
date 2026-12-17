from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app
from xentinelops_llm import ChatResult, ChatUsage

QUESTION = {"question": "What supports HTTP 502?"}
HEADERS = {"Authorization": "Bearer budget-viewer"}


class IncidentOutputBudgetTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        auth = root / "credentials.json"
        auth.write_text(json.dumps({
            "budget-viewer": {"role": "viewer", "token_sha256": sha256(b"budget-viewer").hexdigest()},
        }))
        self.enterContext(patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(root / "incidents.sqlite3"),
            "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(auth),
            "XENTINELOPS_EVIDENCE_MODE": "simulated",
            "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
            "XENTINELOPS_CONSOLE_CHAT_PROVIDER": "ollama",
            "XENTINELOPS_INCIDENT_OUTPUT_TOKEN_BUDGET": "16",
            "XENTINELOPS_SLACK_CHANNEL_ID": "",
        }))
        self.provider = self.enterContext(patch("xentinelops_incidents.OllamaProvider")).return_value

    def incident(self, api):
        result = api.post("/incidents", json={"report": "orders devuelve HTTP 502"})
        self.assertEqual(result.status_code, 201, result.text)
        return "/console/incidents/" + result.json()["incident_id"]

    def ask(self, api, incident):
        response = api.post(incident + "/ask", json=QUESTION, headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_confirmed_charge_replaces_reservation_and_next_call_is_blocked(self):
        self.provider.chat.return_value = ChatResult("1", "test-ollama", ChatUsage(10, 3))
        with TestClient(app) as api:
            incident = self.incident(api)
            first = self.ask(api, incident)
            self.assertEqual(first["status"], "answered")
            self.assertEqual(first["model_usage"]["output_budget"], {
                "limit": 16, "confirmed": 3, "reserved": 0, "remaining": 13,
            })
            blocked = self.ask(api, incident)
            self.assertEqual(blocked["status"], "budget_exhausted")
            self.assertIn("13 available", blocked["answer"])
            self.assertEqual(len(blocked["model_usage"]["calls"]), 1)
        self.provider.chat.assert_called_once()

    def test_concurrent_requests_cannot_spend_the_same_budget(self):
        entered = Event()
        release = Event()

        def held_call(_messages):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test did not release the provider")
            return ChatResult("1", "test-ollama", ChatUsage(10, 2))

        self.provider.chat.side_effect = held_call
        with TestClient(app) as api, ThreadPoolExecutor(max_workers=1) as workers:
            incident = self.incident(api)
            first = workers.submit(self.ask, api, incident)
            try:
                self.assertTrue(entered.wait(5))
                blocked = self.ask(api, incident)
                self.assertEqual(blocked["status"], "budget_exhausted")
                self.assertEqual(blocked["model_usage"]["output_budget"], {
                    "limit": 16, "confirmed": 0, "reserved": 16, "remaining": 0,
                })
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)["model_usage"]["output_budget"]["confirmed"], 2)
        self.provider.chat.assert_called_once()

    def test_pending_reservation_survives_restart_and_blocks_next_call(self):
        with TestClient(app, raise_server_exceptions=False) as api:
            incident = self.incident(api)
            with patch("xentinelops_model_usage.ModelUsage.invoke", side_effect=RuntimeError("interrupted")):
                self.assertEqual(api.post(incident + "/ask", json=QUESTION, headers=HEADERS).status_code, 500)
        with patch.dict("os.environ", {"XENTINELOPS_INCIDENT_OUTPUT_TOKEN_BUDGET": "32"}), TestClient(app) as api:
            usage = api.get(incident, headers=HEADERS).json()["incident"]["model_usage"]
            self.assertEqual(usage["calls"][0]["outcome"], "pending")
            self.assertEqual(usage["output_budget"], {
                "limit": 16, "confirmed": 0, "reserved": 16, "remaining": 0,
            })
            self.assertEqual(self.ask(api, incident)["status"], "budget_exhausted")
        self.provider.chat.assert_not_called()
