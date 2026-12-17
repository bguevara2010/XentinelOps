"""Direct MCP evidence and a durable, single-attempt summary fallback."""

import asyncio
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import sqlite3
import ssl
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult
from typing_extensions import TypedDict

from xentinelops_a2a import EvidenceError, TOOL_NAME, VerifiedEvidence, validate_health
from xentinelops_llm import BedrockProvider, MockProvider, ProviderError


class FallbackSummary(TypedDict):
    reason: str
    provider: Literal["bedrock", "mock"]
    model: str
    status: Literal["pending", "mcp_failed", "failed", "uncertain", "completed"]
    input_tokens: int | None
    output_tokens: int | None
    text: str | None
    error: str | None


@dataclass(frozen=True)
class GatewayCredentials:
    tls: ssl.SSLContext
    token_file: Path

    def open_client(self) -> httpx.AsyncClient:
        token = self.token_file.read_text(encoding="ascii").strip()
        if not token or any(character.isspace() for character in token):
            raise ValueError("Invalid MCP gateway credential file")
        return httpx.AsyncClient(
            verify=self.tls,
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            trust_env=False,
            timeout=None,
        )


async def call_deployment_health(
    url: str, timeout: float, namespace: str, deployment: str,
    *, gateway: GatewayCredentials | None = None,
) -> CallToolResult:
    async with asyncio.timeout(timeout), AsyncExitStack() as stack:
        options = {}
        if gateway is not None:
            options["http_client"] = await stack.enter_async_context(gateway.open_client())
        read, write, _ = await stack.enter_async_context(streamable_http_client(url, **options))
        session = await stack.enter_async_context(ClientSession(read, write))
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
        self.gateway = None
        gateway_url = os.environ.get("XENTINELOPS_MCP_GATEWAY_URL")
        if gateway_url is not None:
            url = urlsplit(gateway_url)
            if (url.scheme != "https" or not url.hostname or url.username is not None
                    or url.query or url.fragment):
                raise ValueError("MCP gateway URL must be HTTPS without credentials, query, or fragment")
            ca = os.environ.get("XENTINELOPS_MCP_GATEWAY_CA")
            token_file = os.environ.get("XENTINELOPS_MCP_GATEWAY_TOKEN_FILE")
            if not ca or not token_file:
                raise ValueError("MCP gateway requires a CA and a local JWT file")
            self.mcp_url = gateway_url
            self.gateway = GatewayCredentials(ssl.create_default_context(cafile=ca), Path(token_file))

        provider = os.environ.get("XENTINELOPS_FALLBACK_SUMMARY_PROVIDER", "bedrock")
        if provider == "mock":
            self.provider_name: Literal["bedrock", "mock"] = "mock"
            self.model_id = "mock"
            self.provider = MockProvider()
        elif provider == "bedrock":
            self.provider_name = "bedrock"
            self.model_id = os.environ.get("XENTINELOPS_BEDROCK_MODEL_ID", "")
            self.provider = BedrockProvider(
                self.model_id,
                region=os.environ.get("XENTINELOPS_BEDROCK_REGION"),
                profile=os.environ.get("XENTINELOPS_BEDROCK_PROFILE"),
                max_output_tokens=int(os.environ.get("XENTINELOPS_FALLBACK_MAX_OUTPUT_TOKENS", "64")),
            )
        else:
            raise ValueError("Fallback summary provider must be bedrock or mock")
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
            options = {"gateway": self.gateway} if self.gateway is not None else {}
            result = asyncio.run(call_deployment_health(
                self.mcp_url, self.mcp_timeout, namespace, deployment, **options,
            ))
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
