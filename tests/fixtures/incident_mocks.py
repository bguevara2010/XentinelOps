"""Shared simulated A2A, MCP, and model responses for incident checks."""

from io import BytesIO
import json
from types import SimpleNamespace

from xentinelops_llm import ChatResult, ChatUsage

REPORT = "orders devuelve HTTP 502"
TARGET = {"namespace": "xentinelops-demo", "deployment": "inventory"}
TEXT_ONLY = [{"kind": "text", "text": "Inventory supposedly has 42 replicas."}]


def inventory_health(available):
    return {**TARGET, "desired_replicas": 1, "ready_replicas": available, "available_replicas": available}


def a2a_tool_parts(available):
    return [
        {"kind": "data", "metadata": {"adk_type": "function_call"},
         "data": {"name": "get_deployment_health", "id": "call-1", "args": TARGET.copy()}},
        {"kind": "data", "metadata": {"adk_type": "function_response"}, "data": {
            "name": "get_deployment_health", "id": "call-1",
            "response": {"output": inventory_health(available)},
        }},
    ]


def a2a_stream(request, parts):
    event = {"id": json.loads(request.data)["id"], "result": {
        "taskId": "task", "status": {"message": {"role": "agent", "parts": parts}},
    }}
    return BytesIO(f"data: {json.dumps(event)}\n\n".encode())


def mcp_result(available=0):
    return SimpleNamespace(isError=False, structuredContent=inventory_health(available))


def bedrock_result():
    return ChatResult(
        "Inventory has no available replicas.", "test-model", ChatUsage(12, 6), latency_ms=41.5,
    )
