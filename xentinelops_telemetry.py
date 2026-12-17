"""Bounded model metrics and explicit, payload-free investigation spans."""

from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import NoOpTracer, Span
from prometheus_client import CollectorRegistry, Counter, Histogram

from xentinelops_llm import ChatUsage

SERVICE = "xentinelops-incidents"
CALL_LABELS = ("operation", "provider")
RESULT_LABELS = (*CALL_LABELS, "result")


class IncidentTelemetry:
    def __init__(self) -> None:
        self.tracer = NoOpTracer()
        self.registry = CollectorRegistry()
        self.attempts = Counter(
            "xentinelops_inference_attempts", "Model provider calls attempted.",
            CALL_LABELS, registry=self.registry,
        )
        self.results = Counter(
            "xentinelops_inference_results", "Model provider calls with observed results.",
            RESULT_LABELS, registry=self.registry,
        )
        self.input_tokens = Counter(
            "xentinelops_inference_input_tokens", "Reported input tokens.",
            RESULT_LABELS, registry=self.registry,
        )
        self.output_tokens = Counter(
            "xentinelops_inference_output_tokens", "Reported output tokens.",
            RESULT_LABELS, registry=self.registry,
        )
        self.unknown_usage = Counter(
            "xentinelops_inference_unknown_usage", "Model results without a reported token count.",
            (*RESULT_LABELS, "direction"), registry=self.registry,
        )
        self.latency = Histogram(
            "xentinelops_inference_provider_duration_seconds", "Model client latency in seconds.",
            RESULT_LABELS, registry=self.registry,
        )
        self.budget_blocks = Counter(
            "xentinelops_inference_budget_blocks", "Calls blocked before invoking the model provider.",
            CALL_LABELS, registry=self.registry,
        )

        self.a2a_transitions = Counter(
            "xentinelops_a2a_circuit_transitions", "A2A circuit state transitions.",
            ("from_state", "to_state"), registry=self.registry,
        )
        self.a2a_skipped = Counter(
            "xentinelops_a2a_circuit_skipped", "A2A calls skipped by the circuit breaker.",
            ("state",), registry=self.registry,
        )

    @contextmanager
    def tracing(self, endpoint: str | None) -> Iterator[None]:
        if not endpoint:
            yield
            return
        provider = TracerProvider(resource=Resource.create({"service.name": SERVICE}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, timeout=5)))
        self.tracer = provider.get_tracer(SERVICE)
        try:
            yield
        finally:
            provider.shutdown()

    def span(self, name: str, **attributes: str):
        # Automatic exception events can carry credentials or upstream payloads.
        return self.tracer.start_as_current_span(
            name, attributes=attributes, record_exception=False, set_status_on_exception=False,
        )

    def inference_result(
        self, span: Span, operation: str, provider: str, result: str,
        latency_ms: float, usage: ChatUsage | None,
    ) -> None:
        labels = (operation, provider, result)
        span.set_attribute("result", result)
        self.results.labels(*labels).inc()
        self.latency.labels(*labels).observe(latency_ms / 1000)
        for direction, counter, count in (
            ("input", self.input_tokens, usage.prompt_tokens if usage else None),
            ("output", self.output_tokens, usage.output_tokens if usage else None),
        ):
            if count is None:
                self.unknown_usage.labels(*labels, direction).inc()
            else:
                counter.labels(*labels).inc(count)
                span.set_attribute(f"tokens.{direction}", count)

    def budget_blocked(self, operation: str, provider: str) -> None:
        self.budget_blocks.labels(operation, provider).inc()
        with self.span("model.budget_blocked", operation=operation, provider=provider, result="budget_exhausted"):
            pass
