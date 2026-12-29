"""SQLite accounting for direct model calls made on behalf of an incident."""

from collections.abc import Sequence
from contextlib import closing
from decimal import Decimal
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from time import perf_counter
from typing import Literal
from uuid import uuid4

from prometheus_client.core import GaugeMetricFamily
from typing_extensions import TypedDict

from xentinelops_inference_cost import InferenceCost, Tariff, estimate, estimate_call, select_tariff
from xentinelops_llm import ChatMessage, ChatProvider, ChatResult, ChatUsage
from xentinelops_telemetry import IncidentTelemetry

Operation = Literal["fallback_summary", "incident_chat", "operations_chat"]
Provider = Literal["bedrock", "ollama", "mock"]
Outcome = Literal["pending", "succeeded", "failed"]


class BudgetExhausted(RuntimeError):
    def __init__(self, required: int, remaining: int) -> None:
        super().__init__(
            f"The model call requires {required} output tokens, but the incident has {remaining} available."
        )


class OutputBudget(TypedDict):
    limit: int
    confirmed: int
    reserved: int
    remaining: int


class ModelCall(TypedDict):
    call_id: str
    operation: Operation
    provider: Provider
    model: str
    simulated: bool
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: float | None
    outcome: Outcome
    started_at: str
    reserved_output_tokens: int


class IncidentModelUsage(TypedDict):
    calls: list[ModelCall]
    output_budget: OutputBudget
    inference_cost: InferenceCost
    measured_input_tokens: int | None
    measured_output_tokens: int | None
    measured_total_tokens: int | None
    incomplete_usage_call_ids: list[str]


class ModelUsage:
    def __init__(
        self, db_path: Path, output_budget: int, telemetry: IncidentTelemetry, tariffs: list[Tariff],
    ) -> None:
        if not 0 <= output_budget <= 2**63 - 1:
            raise ValueError("The incident output token budget must be a non-negative SQLite integer.")
        self.db_path = db_path
        self.output_budget = output_budget
        self.telemetry = telemetry
        self.tariffs = tariffs
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS incident_model_calls (
                    call_id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    input_tokens INTEGER,
                    output_tokens INTEGER,
                    latency_ms REAL,
                    outcome TEXT NOT NULL DEFAULT 'pending',
                    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS incident_model_calls_by_incident
                ON incident_model_calls (incident_id)
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS incident_output_budgets (
                    incident_id TEXT PRIMARY KEY,
                    token_limit INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS incident_output_reservations (
                    call_id TEXT PRIMARY KEY REFERENCES incident_model_calls(call_id),
                    max_output_tokens INTEGER NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS incident_model_tariffs (
                    call_id TEXT PRIMARY KEY REFERENCES incident_model_calls(call_id),
                    region TEXT,
                    tariff_json TEXT
                )
            """)

    def budget_limit(self, db: sqlite3.Connection, incident_id: str) -> int:
        row = db.execute(
            "SELECT token_limit FROM incident_output_budgets WHERE incident_id = ?", (incident_id,),
        ).fetchone()
        return row[0] if row else self.output_budget

    def reserve(
        self, db: sqlite3.Connection, incident_id: str, operation: Operation, provider: Provider,
        model: str, max_output_tokens: int, *, region: str | None = None,
    ) -> str:
        # The caller holds a SQLite write transaction across the balance check and both inserts.
        if provider != "mock":
            limit = self.budget_limit(db, incident_id)
            spent, held = db.execute("""
                SELECT COALESCE(SUM(call.output_tokens), 0),
                    COALESCE(SUM(CASE WHEN call.output_tokens IS NULL THEN reservation.max_output_tokens END), 0)
                FROM incident_model_calls AS call
                LEFT JOIN incident_output_reservations AS reservation USING (call_id)
                WHERE call.incident_id = ? AND call.provider != 'mock'
            """, (incident_id,)).fetchone()
            remaining = max(0, limit - spent - held)
            if max_output_tokens > remaining:
                self.telemetry.budget_blocked(operation, provider)
                raise BudgetExhausted(max_output_tokens, remaining)
            db.execute("""
                INSERT INTO incident_output_budgets (incident_id, token_limit) VALUES (?, ?)
                ON CONFLICT (incident_id) DO NOTHING
            """, (incident_id, limit))
        call_id = str(uuid4())
        db.execute("""
            INSERT INTO incident_model_calls (call_id, incident_id, operation, provider, model)
            VALUES (?, ?, ?, ?, ?)
        """, (call_id, incident_id, operation, provider, model))
        if provider != "mock":
            db.execute("INSERT INTO incident_output_reservations VALUES (?, ?)", (call_id, max_output_tokens))
        if provider == "bedrock":
            rate = select_tariff(self.tariffs, provider, model, region, datetime.now(timezone.utc).date())
            db.execute("INSERT INTO incident_model_tariffs VALUES (?, ?, ?)", (
                call_id, region, rate.model_dump_json() if rate else None,
            ))
        return call_id

    def chat(
        self, incident_id: str, provider: Provider, model: str, max_output_tokens: int,
        client: ChatProvider, messages: Sequence[ChatMessage], *,
        operation: Operation = "incident_chat", region: str | None = None,
    ) -> ChatResult:
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            call_id = self.reserve(db, incident_id, operation, provider, model, max_output_tokens, region=region)
        return self.invoke(call_id, client, messages, operation=operation, provider=provider)

    def invoke(
        self, call_id: str, client: ChatProvider, messages: Sequence[ChatMessage],
        *, operation: Operation, provider: Provider,
    ) -> ChatResult:
        with self.telemetry.span("model.inference", operation=operation, provider=provider) as span:
            self.telemetry.attempts.labels(operation, provider).inc()
            started = perf_counter()
            try:
                result = client.chat(messages)
            except Exception:
                elapsed_ms = (perf_counter() - started) * 1000
                self.telemetry.inference_result(span, operation, provider, "failed", elapsed_ms, None)
                self.finish(call_id, "failed", elapsed_ms)
                raise
            elapsed_ms = (perf_counter() - started) * 1000
            latency_ms = result.latency_ms if result.latency_ms > 0 else elapsed_ms
            outcome = "succeeded" if result.text.strip() else "failed"
            self.telemetry.inference_result(span, operation, provider, outcome, latency_ms, result.usage)
            self.finish(call_id, outcome, latency_ms, result.usage, result.model)
            return result

    def finish(
        self, call_id: str, outcome: Outcome, latency_ms: float,
        usage: ChatUsage | None = None, model: str | None = None,
    ) -> None:
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("""
                UPDATE incident_model_calls SET outcome = ?, latency_ms = ?,
                    input_tokens = ?, output_tokens = ?, model = COALESCE(?, model)
                WHERE call_id = ?
            """, (outcome, latency_ms, usage.prompt_tokens if usage else None,
                  usage.output_tokens if usage else None, model, call_id))

    def totals(self) -> dict:
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("""
                SELECT provider, COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0),
                    COUNT(*) FILTER (WHERE input_tokens IS NULL OR output_tokens IS NULL)
                FROM incident_model_calls WHERE provider != 'mock' GROUP BY provider ORDER BY provider
            """).fetchall()
        return {
            "input": sum(row[1] for row in rows), "output": sum(row[2] for row in rows),
            "unknown_calls": sum(row[3] for row in rows),
            "providers": {row[0]: row[1] + row[2] for row in rows},
        }

    def collect(self):
        """Expose cumulative estimated spend for the configured incident database."""
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("""
                SELECT call_id, provider, model, region, tariff_json, input_tokens, output_tokens
                FROM incident_model_calls
                LEFT JOIN incident_model_tariffs USING (call_id)
                WHERE provider = 'bedrock'
            """)
            totals = {"input": Decimal(0), "output": Decimal(0)}
            incomplete = 0
            for row in rows:
                cost = estimate_call(*row)
                if cost["status"] != "complete":
                    incomplete += 1
                for direction in totals:
                    amount = cost[f"{direction}_usd"]
                    if amount is not None:
                        totals[direction] += Decimal(amount)

        spend = GaugeMetricFamily(
            "xentinelops_estimated_inference_spend_usd",
            "Cumulative measured Bedrock inference cost estimate in the active SQLite database.",
            labels=["direction"],
        )
        for direction, amount in totals.items():
            spend.add_metric([direction], float(amount))
        yield spend
        yield GaugeMetricFamily(
            "xentinelops_inference_spend_incomplete_calls",
            "Recorded Bedrock calls without a complete cost estimate.",
            value=incomplete,
        )

    def for_incident(self, incident_id: str) -> IncidentModelUsage:
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db, db:
            db.execute("BEGIN")
            limit = self.budget_limit(db, incident_id)
            db.row_factory = sqlite3.Row
            rows = db.execute("""
                SELECT call_id, operation, provider, model, provider = 'mock' AS simulated,
                    input_tokens, output_tokens, latency_ms, outcome, started_at,
                    CASE WHEN output_tokens IS NULL THEN COALESCE(max_output_tokens, 0)
                         ELSE 0 END AS reserved_output_tokens, region, tariff_json
                FROM incident_model_calls AS call
                LEFT JOIN incident_output_reservations USING (call_id)
                LEFT JOIN incident_model_tariffs USING (call_id)
                WHERE incident_id = ? ORDER BY call.rowid
            """, (incident_id,)).fetchall()
        costs = [
            estimate_call(row["call_id"], row["provider"], row["model"], row["region"], row["tariff_json"],
                          row["input_tokens"], row["output_tokens"])
            for row in rows
        ]
        calls: list[ModelCall] = []
        for row in rows:
            call = dict(row)
            del call["region"], call["tariff_json"]
            call["simulated"] = bool(call["simulated"])
            calls.append(call)
        inputs = [call["input_tokens"] for call in calls if not call["simulated"] and call["input_tokens"] is not None]
        outputs = [call["output_tokens"] for call in calls if not call["simulated"] and call["output_tokens"] is not None]
        reserved = sum(call["reserved_output_tokens"] for call in calls)
        confirmed = sum(outputs)
        return {
            "calls": calls,
            "inference_cost": estimate(costs),
            "output_budget": {
                "limit": limit, "confirmed": confirmed, "reserved": reserved,
                "remaining": max(0, limit - confirmed - reserved),
            },
            "measured_input_tokens": sum(inputs) if inputs else None,
            "measured_output_tokens": sum(outputs) if outputs else None,
            "measured_total_tokens": sum(inputs + outputs) if inputs or outputs else None,
            "incomplete_usage_call_ids": [call["call_id"] for call in calls
                                          if call["input_tokens"] is None or call["output_tokens"] is None],
        }
