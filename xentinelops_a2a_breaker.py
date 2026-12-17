"""Process-local circuit breaker for the deployment health A2A client."""

from collections.abc import Callable
import math
from threading import Lock
from time import monotonic
from typing import Literal

from xentinelops_a2a import UnverifiedEvidence, VerifiedEvidence, unverified_evidence
from xentinelops_telemetry import IncidentTelemetry

TRANSPORT_FAILURES = frozenset({"a2a_connection_error", "a2a_timeout"})
CIRCUIT_OPEN = "a2a_circuit_open"
CircuitState = Literal["closed", "open", "half_open"]
FetchEvidence = Callable[[str], VerifiedEvidence | UnverifiedEvidence]


class A2ACircuitBreaker:
    def __init__(
        self, fetch: FetchEvidence, threshold: int, cooldown: float, telemetry: IncidentTelemetry,
        *, clock: Callable[[], float] | None = None,
    ) -> None:
        if threshold < 1 or not math.isfinite(cooldown) or cooldown <= 0:
            raise ValueError("A2A circuit breaker requires a positive failure threshold and finite positive cooldown.")
        self._fetch = fetch
        self._threshold = threshold
        self._cooldown = cooldown
        self._telemetry = telemetry
        self._clock = clock if clock is not None else monotonic
        self._lock = Lock()
        self._state: CircuitState = "closed"
        self._failures = 0
        self._open_until = 0.0
        self._generation = 0

    def _transition(self, state: CircuitState) -> None:
        self._telemetry.a2a_transitions.labels(self._state, state).inc()
        self._state = state
        self._generation += 1
        if state == "open":
            self._open_until = self._clock() + self._cooldown
        elif state == "closed":
            self._failures = 0

    def fetch(self, deployment: str) -> VerifiedEvidence | UnverifiedEvidence:
        with self._lock:
            if self._state == "open" and self._clock() >= self._open_until:
                self._transition("half_open")
            elif self._state != "closed":
                self._telemetry.a2a_skipped.labels(self._state).inc()
                return unverified_evidence(deployment, CIRCUIT_OPEN)
            generation = self._generation

        # Never hold the breaker lock across network I/O. Completions from a previous
        # generation cannot override the result of the single half-open probe.
        verified = False
        transport_failed = None
        try:
            result = self._fetch(deployment)
            transport_failed = not result["verified"] and result["reason"] in TRANSPORT_FAILURES
            verified = result["verified"]
            return result
        finally:
            with self._lock:
                if generation == self._generation:
                    if self._state == "half_open":
                        self._transition("closed" if verified else "open")
                    elif transport_failed is True:
                        self._failures += 1
                        if self._failures >= self._threshold:
                            self._transition("open")
                    elif transport_failed is False:
                        self._failures = 0
