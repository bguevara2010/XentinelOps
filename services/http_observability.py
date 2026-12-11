import json
import os
from time import perf_counter

from fastapi import FastAPI, Response
from opentelemetry.trace import get_current_span
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from starlette.types import ASGIApp, Message, Receive, Scope, Send

EXCLUDED_PATHS = {"/healthz", "/metrics"}
HTTP_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"}
LABELS = ("method", "route", "status")


class RequestTelemetry:
    def __init__(self, app: ASGIApp, service: str, requests: Counter, duration: Histogram):
        self.app = app
        self.service = service
        self.requests = requests
        self.duration = duration

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in EXCLUDED_PATHS:
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        status = 500
        context = get_current_span().get_span_context()

        async def capture_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture_status)
        finally:
            elapsed = perf_counter() - started
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = scope["method"]
            labels = (method if method in HTTP_METHODS else "OTHER", route, str(status))
            self.requests.labels(*labels).inc()
            self.duration.labels(*labels).observe(elapsed)
            print(json.dumps({
                "service": self.service,
                "route": route,
                "status": status,
                "duration_seconds": elapsed,
                "trace_id": f"{context.trace_id:032x}" if context.is_valid else None,
            }), flush=True)


def add_http_observability(app: FastAPI, default_service: str) -> None:
    registry = CollectorRegistry()
    requests = Counter("http_requests_total", "HTTP requests", LABELS, registry=registry)
    duration = Histogram(
        "http_request_duration_seconds", "HTTP request duration in seconds", LABELS, registry=registry
    )
    app.add_middleware(
        RequestTelemetry,
        service=os.getenv("OTEL_SERVICE_NAME", default_service),
        requests=requests,
        duration=duration,
    )

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST})
