"""Direct MCP evidence and a durable, single-attempt summary fallback."""

import asyncio
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
from typing import Literal
from uuid import uuid4

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import CallToolResult
from typing_extensions import TypedDict

from xentinelops_a2a import EvidenceError, TOOL_NAME, VerifiedEvidence, validate_health
from xentinelops_llm import BedrockProvider, ProviderError


class FallbackSummary(TypedDict):
    reason: str
    provider: Literal["bedrock"]
    model: str
    status: Literal["pending", "mcp_failed", "failed", "uncertain", "completed"]
    input_tokens: int | None
    output_tokens: int | None
    text: str | None
    error: str | None


async def call_deployment_health(
    url: str, timeout: float, namespace: str, deployment: str
) -> CallToolResult:
    async with asyncio.timeout(timeout):
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool(TOOL_NAME, {
                    "namespace": namespace,
                    "deployment": deployment,
                })


class DeploymentHealthFallback:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.mcp_url = os.environ.get("XENTINELOPS_MCP_URL", "http://127.0.0.1:18084/mcp")
        self.mcp_timeout = float(os.environ.get("XENTINELOPS_MCP_TIMEOUT", "10"))
        if not math.isfinite(self.mcp_timeout) or self.mcp_timeout <= 0:
            raise ValueError("XENTINELOPS_MCP_TIMEOUT must be positive and finite")
        self.model_id = os.environ.get("XENTINELOPS_BEDROCK_MODEL_ID", "")
        self.provider = BedrockProvider(
            self.model_id,
            region=os.environ.get("XENTINELOPS_BEDROCK_REGION"),
            profile=os.environ.get("XENTINELOPS_BEDROCK_PROFILE"),
            max_output_tokens=int(os.environ.get("XENTINELOPS_FALLBACK_MAX_OUTPUT_TOKENS", "64")),
        )
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS incident_fallback_attempts (
                    incident_id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def collect(self, namespace: str, deployment: str) -> VerifiedEvidence:
        try:
            result = asyncio.run(call_deployment_health(self.mcp_url, self.mcp_timeout, namespace, deployment))
        except TimeoutError:
            raise EvidenceError("mcp_timeout") from None
        except Exception:
            raise EvidenceError("mcp_transport_error") from None
        if result.isError:
            raise EvidenceError("mcp_tool_error")
        return {
            "simulated": False,
            "verified": True,
            "source": "direct_mcp",
            "namespace": namespace,
            "deployment": deployment,
            "invocation_id": str(uuid4()),
            **validate_health(result.structuredContent, namespace, deployment, error="invalid_mcp_result"),
        }

    def summarize(
        self, incident_id: str, record: FallbackSummary, observation: VerifiedEvidence
    ) -> FallbackSummary:
        with closing(sqlite3.connect(self.db_path)) as db, db:
            inserted = db.execute(
                """
                INSERT INTO incident_fallback_attempts (incident_id, provider, model, reason)
                VALUES (?, ?, ?, ?) ON CONFLICT(incident_id) DO NOTHING
                """,
                (incident_id, record["provider"], record["model"], record["reason"]),
            ).rowcount
        # Commit precedes inference. A reservation without a graph result is never retried.
        if not inserted:
            return {**record, "status": "uncertain", "error": "attempt_already_recorded"}
        try:
            result = self.provider.chat([
                {"role": "system", "content": "Summarize the observed Deployment counts. Do not infer causes."},
                {"role": "user", "content": json.dumps(observation)},
            ])
        except ProviderError:
            return {**record, "status": "failed", "error": "summary_provider_error"}
        usage = result.usage
        has_text = bool(result.text.strip())
        return {
            **record,
            "status": "completed" if has_text else "failed",
            "error": None if has_text else "empty_summary",
            "model": result.model,
            "input_tokens": usage.prompt_tokens if usage else None,
            "output_tokens": usage.output_tokens if usage else None,
            "text": result.text if has_text else None,
        }
