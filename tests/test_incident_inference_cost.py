import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from scripts.evaluate_incidents import CASES, simulated_case
from xentinelops_incidents import app
from xentinelops_llm import ChatResult, ChatUsage

RATE = {
    "provider": "bedrock", "model": "test-model", "region": "us-east-1",
    "effective_from": "2020-01-01", "source": "https://pricing.example.test/inference",
    "input_usd_per_million": "1.2", "output_usd_per_million": "4.5",
}


class IncidentInferenceCostTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.catalog = self.root / "tariffs.json"
        self.catalog.write_text(json.dumps([RATE, {**RATE, "effective_from": "9999-01-01",
                                                   "input_usd_per_million": "10"}]))
        self.case = next(case for case in json.loads(CASES.read_text())["cases"] if case["id"] == "fallback-after-timeout")
        self.env = {"XENTINELOPS_PRICING_FILE": str(self.catalog), "XENTINELOPS_BEDROCK_REGION": "us-east-1"}

    def submit(self, api):
        response = api.post("/incidents", json={"report": "orders devuelve HTTP 502"})
        self.assertEqual(response.status_code, 201, response.text)
        incident = response.json()
        return incident["incident_id"], incident["model_usage"]["inference_cost"]

    def test_estimate_and_tariff_snapshot_survive_restart_and_get_does_not_infer(self):
        with simulated_case(self.case, self.root, environment=self.env) as (bedrock, _, _):
            with TestClient(app) as api:
                incident_id, cost = self.submit(api)
                self.assertEqual(cost["status"], "complete")
                self.assertEqual(cost["input_usd"], "0.0000144")
                self.assertEqual(cost["output_usd"], "0.000027")
                self.assertEqual(cost["total_usd"], "0.0000414")
                self.assertEqual(cost["calls"][0]["tariff"], RATE)
                self.catalog.unlink()
                with patch("xentinelops_model_usage.select_tariff", side_effect=AssertionError("unexpected lookup")):
                    self.assertEqual(api.get(f"/incidents/{incident_id}").json()["model_usage"]["inference_cost"], cost)
            self.catalog.write_text("[]")
            with TestClient(app) as restarted:
                self.assertEqual(restarted.get(f"/incidents/{incident_id}").json()["model_usage"]["inference_cost"], cost)
            bedrock.chat.assert_called_once()

    def test_missing_tokens_and_missing_region_rate_remain_incomplete(self):
        with simulated_case(self.case, self.root, environment=self.env) as (bedrock, _, _):
            bedrock.chat.return_value = ChatResult("Partial usage.", "test-model", ChatUsage(0, None))
            with TestClient(app) as api:
                _, partial = self.submit(api)
            self.assertEqual(partial["status"], "incomplete")
            self.assertEqual(partial["input_usd"], "0")
            self.assertIsNone(partial["output_usd"])
            self.assertIsNone(partial["total_usd"])
            self.assertEqual(partial["calls"][0]["reason"], "missing_tokens")
        with simulated_case(self.case, self.root, environment={**self.env, "XENTINELOPS_BEDROCK_REGION": "us-west-2"}):
            with TestClient(app) as api:
                _, missing = self.submit(api)
            self.assertEqual(missing["status"], "incomplete")
            self.assertIsNone(missing["total_usd"])
            self.assertEqual(missing["calls"][0]["region"], "us-west-2")
            self.assertEqual(missing["calls"][0]["reason"], "missing_tariff")
