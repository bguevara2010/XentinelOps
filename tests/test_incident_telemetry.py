import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client.parser import text_string_to_metric_families

from scripts.evaluate_incidents import CASES, simulated_case
from xentinelops_incidents import app
from xentinelops_llm import ProviderError


class IncidentTelemetryTest(unittest.TestCase):
    def test_inference_failure_and_budget_block_have_distinct_metrics_and_spans(self):
        case = next(case for case in json.loads(CASES.read_text())["cases"] if case["id"] == "fallback-after-timeout")
        exporter = InMemorySpanExporter()
        tracer_provider = TracerProvider()
        tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
        self.addCleanup(tracer_provider.shutdown)
        with TemporaryDirectory() as directory, simulated_case(
            case, Path(directory),
        ) as (bedrock, _, _), TestClient(app) as api:
            app.state.telemetry.tracer = tracer_provider.get_tracer("test")
            payload = {"report": "orders devuelve HTTP 502 private-report-text"}
            successful = api.post("/incidents", json=payload)
            self.assertEqual(successful.status_code, 201)
            bedrock.chat.side_effect = ProviderError("private-provider-error")
            self.assertEqual(api.post("/incidents", json=payload).json()["fallback_summary"]["status"], "failed")
            app.state.model_usage.output_budget = 18
            self.assertEqual(api.post("/incidents", json=payload).json()["fallback_summary"]["status"], "budget_exhausted")
            self.assertEqual(bedrock.chat.call_count, 2)

            metrics_response = api.get("/metrics")
            self.assertEqual(metrics_response.status_code, 200)
            metrics = metrics_response.text
            samples = {
                (sample.name, tuple(sorted(sample.labels.items()))): sample.value
                for family in text_string_to_metric_families(metrics) for sample in family.samples
            }
        labels = {"provider": "bedrock", "operation": "fallback_summary"}

        def sample(name, **extra):
            return samples.get((f"xentinelops_inference_{name}", tuple(sorted((labels | extra).items()))))

        self.assertEqual(sample("attempts_total"), 2)
        self.assertEqual(sample("budget_blocks_total"), 1)
        self.assertEqual(sample("results_total", result="succeeded"), 1)
        self.assertEqual(sample("results_total", result="failed"), 1)
        self.assertEqual(sample("input_tokens_total", result="succeeded"), 12)
        self.assertEqual(sample("output_tokens_total", result="succeeded"), 6)
        self.assertIsNone(sample("input_tokens_total", result="failed"))
        self.assertIsNone(sample("output_tokens_total", result="failed"))
        self.assertEqual(sample("unknown_usage_total", result="failed", direction="input"), 1)
        self.assertEqual(sample("unknown_usage_total", result="failed", direction="output"), 1)
        self.assertEqual(sample("provider_duration_seconds_count", result="succeeded"), 1)
        self.assertEqual(sample("provider_duration_seconds_count", result="failed"), 1)

        incident_id = successful.json()["incident_id"]
        spans = exporter.get_finished_spans()
        trace_id = next(span.context.trace_id for span in spans if span.attributes.get("incident.id") == incident_id)
        successful_spans = [span for span in spans if span.context.trace_id == trace_id]
        self.assertEqual({span.name for span in successful_spans}, {
            "incident.investigation", "evidence.a2a", "evidence.mcp", "model.inference",
        })
        self.assertEqual(sum(span.name == "model.inference" for span in spans), 2)
        self.assertEqual(sum(span.name == "model.budget_blocked" for span in spans), 1)
        serialized_spans = "".join(span.to_json() for span in spans)
        for secret in ("private-report-text", "private-provider-error", "Inventory has no available replicas."):
            self.assertNotIn(secret, metrics)
            self.assertNotIn(secret, serialized_spans)
        self.assertNotIn(incident_id, metrics)
