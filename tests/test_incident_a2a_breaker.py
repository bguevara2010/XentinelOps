from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from scripts.evaluate_incidents import CASES, simulated_case
from tests.fixtures.incident_mocks import REPORT, a2a_stream, a2a_tool_parts, inventory_health
from xentinelops_a2a import unverified_evidence
from xentinelops_a2a_breaker import A2ACircuitBreaker, CIRCUIT_OPEN
from xentinelops_incidents import app
from xentinelops_telemetry import IncidentTelemetry

HEALTHY = {
    **inventory_health(1), "verified": True, "simulated": False,
    "source": "kagent_a2a", "invocation_id": "probe",
}


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


class A2ACircuitBreakerTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.telemetry = IncidentTelemetry()
        self.connection_error = unverified_evidence("inventory", "a2a_connection_error")
        self.timeout = unverified_evidence("inventory", "a2a_timeout")

    def transition(self, original, following):
        return self.telemetry.registry.get_sample_value("xentinelops_a2a_circuit_transitions_total", {
            "from_state": original, "to_state": following,
        })

    def test_failed_probe_reopens_and_successful_probe_recovers(self):
        fetch = Mock(side_effect=[self.connection_error, self.timeout, self.timeout, HEALTHY, HEALTHY])
        breaker = A2ACircuitBreaker(fetch, 2, 10, self.telemetry, clock=self.clock)
        self.assertEqual(breaker.fetch("inventory"), self.connection_error)
        self.assertEqual(breaker.fetch("inventory"), self.timeout)
        self.clock.value = 9
        self.assertEqual(breaker.fetch("inventory")["reason"], CIRCUIT_OPEN)
        self.assertEqual(fetch.call_count, 2)
        self.clock.value = 10
        self.assertEqual(breaker.fetch("inventory"), self.timeout)
        self.clock.value = 19
        self.assertEqual(breaker.fetch("inventory")["reason"], CIRCUIT_OPEN)
        self.assertEqual(fetch.call_count, 3)
        self.clock.value = 20
        self.assertEqual(breaker.fetch("inventory"), HEALTHY)
        self.assertEqual(breaker.fetch("inventory"), HEALTHY)
        self.assertEqual(fetch.call_count, 5)
        self.assertEqual(self.transition("closed", "open"), 1)
        self.assertEqual(self.transition("open", "half_open"), 2)
        self.assertEqual(self.transition("half_open", "open"), 1)
        self.assertEqual(self.transition("half_open", "closed"), 1)
        self.assertEqual(self.telemetry.registry.get_sample_value(
            "xentinelops_a2a_circuit_skipped_total", {"state": "open"},
        ), 2)

    def test_only_one_probe_is_admitted_while_other_requests_arrive(self):
        entered, release = Event(), Event()
        fetch = Mock(return_value=self.timeout)
        breaker = A2ACircuitBreaker(fetch, 1, 10, self.telemetry, clock=self.clock)
        breaker.fetch("inventory")
        self.clock.value = 10

        def probe(_deployment):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("probe did not finish")
            return HEALTHY

        fetch.side_effect = probe
        with ThreadPoolExecutor(max_workers=3) as workers:
            first = workers.submit(breaker.fetch, "inventory")
            try:
                self.assertTrue(entered.wait(5))
                peers = [workers.submit(breaker.fetch, "inventory") for _ in range(2)]
                self.assertEqual([peer.result(timeout=3)["reason"] for peer in peers], [CIRCUIT_OPEN] * 2)
                self.assertEqual(fetch.call_count, 2)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5), HEALTHY)
        self.assertEqual(self.transition("open", "half_open"), 1)
        self.assertEqual(self.transition("half_open", "closed"), 1)
        self.assertEqual(self.telemetry.registry.get_sample_value(
            "xentinelops_a2a_circuit_skipped_total", {"state": "half_open"},
        ), 2)

    def test_unverified_probe_reopens_the_circuit(self):
        no_evidence = unverified_evidence("inventory", "missing_expected_tool_call")
        fetch = Mock(side_effect=[self.timeout, no_evidence])
        breaker = A2ACircuitBreaker(fetch, 1, 10, self.telemetry, clock=self.clock)
        breaker.fetch("inventory")
        self.clock.value = 10
        self.assertEqual(breaker.fetch("inventory"), no_evidence)
        self.assertEqual(breaker.fetch("inventory")["reason"], CIRCUIT_OPEN)
        self.assertEqual(self.transition("half_open", "open"), 1)

    def test_reachable_response_resets_consecutive_transport_failures(self):
        no_evidence = unverified_evidence("inventory", "missing_expected_tool_call")
        fetch = Mock(side_effect=[self.timeout, no_evidence, self.connection_error, HEALTHY])
        breaker = A2ACircuitBreaker(fetch, 2, 10, self.telemetry, clock=self.clock)
        self.assertEqual([breaker.fetch("inventory") for _ in range(4)],
                         [self.timeout, no_evidence, self.connection_error, HEALTHY])
        self.assertIsNone(self.transition("closed", "open"))

    def test_api_uses_mcp_only_when_fallback_is_enabled(self):
        case = next(item for item in json.loads(CASES.read_text())["cases"] if item["id"] == "fallback-after-timeout")
        for fallback_enabled in (True, False):
            with self.subTest(fallback_enabled=fallback_enabled), TemporaryDirectory() as directory, simulated_case(
                case, Path(directory), environment={
                    "XENTINELOPS_ENABLE_FALLBACK": str(fallback_enabled).lower(),
                    "XENTINELOPS_A2A_FAILURE_THRESHOLD": "1",
                    "XENTINELOPS_A2A_CIRCUIT_COOLDOWN": "10",
                },
            ) as (bedrock, _, mcp), patch("xentinelops_a2a_breaker.monotonic", self.clock), patch(
                "xentinelops_a2a.urlopen", side_effect=TimeoutError,
            ) as transport, TestClient(app) as api:
                self.clock.value = 0
                for reason in ("a2a_timeout", CIRCUIT_OPEN):
                    response = api.post("/incidents", json={"report": REPORT})
                    self.assertEqual(response.status_code, 201, response.text)
                    incident = response.json()
                    self.assertEqual(incident["evidence"][0]["reason"], reason)
                    if fallback_enabled:
                        self.assertEqual(incident["fallback_summary"]["reason"], reason)
                        self.assertEqual(incident["diagnosis"]["source"], "direct_mcp")
                        self.assertEqual(incident["model_usage"]["output_budget"]["confirmed"], 6)
                        self.assertEqual(len(incident["model_usage"]["calls"]), 1)
                        resumed = api.post(f"/incidents/{incident['incident_id']}/resume")
                        self.assertEqual(resumed.json(), incident)
                    else:
                        self.assertEqual(incident["status"], "investigation_incomplete")
                        self.assertIsNone(incident["diagnosis"])
                        self.assertNotIn("fallback_summary", incident)
                self.assertEqual(transport.call_count, 1)
                calls = 2 if fallback_enabled else 0
                self.assertEqual(mcp.await_count, calls)
                self.assertEqual(bedrock.chat.call_count, calls)

                self.clock.value = 10
                transport.side_effect = lambda request, timeout: a2a_stream(request, a2a_tool_parts(1))
                recovered = api.post("/incidents", json={"report": REPORT}).json()
                self.assertEqual(recovered["diagnosis"]["source"], "kagent_a2a")
                self.assertNotIn("fallback_summary", recovered)
                self.assertEqual(transport.call_count, 2)
                self.assertEqual(bedrock.chat.call_count, calls)
                metrics = api.get("/metrics").text
                self.assertIn('xentinelops_a2a_circuit_skipped_total{state="open"} 1.0', metrics)
                self.assertIn('xentinelops_a2a_circuit_transitions_total{from_state="half_open",to_state="closed"} 1.0', metrics)
