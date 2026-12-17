"""Run the isolated MCP/JWT matrix from Ubuntu with the lab port-forward open."""

import argparse
import asyncio
import json
import ssl
import subprocess
from datetime import datetime, timezone

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

KUBECTL = (".tools/bin/kubectl", "--context", "kind-xentinelops")
AUDIENCE = "xentinelops-agentgateway-lab"
URL = "https://127.0.0.1:18443/mcp"
TOOL = "get_deployment_health"
INPUT = {"namespace": "xentinelops-demo", "deployment": "inventory"}


def kubectl(*args: str) -> str:
    return subprocess.check_output((*KUBECTL, *args), text=True).strip()


def token(namespace: str, name: str, audience: str = AUDIENCE) -> str:
    return kubectl("-n", namespace, "create", "token", name,
                   f"--audience={audience}", "--duration=10m")


async def main(certificate: str) -> None:
    tls = ssl.create_default_context(cafile=certificate)
    gateway = json.loads(kubectl("-n", "agentgateway-lab", "get", "pods",
                                 "-l", "app=agentgateway-lab", "-o", "json"))
    gateway_ip, = [pod["status"]["podIP"] for pod in gateway["items"]
                   if not pod["metadata"].get("deletionTimestamp")]
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def backend_hits() -> int:
        access = kubectl("-n", "kagent", "logs", "deploy/deployment-health-mcp",
                         f"--since-time={started}")
        return sum(f"{gateway_ip}:" in line and " /mcp HTTP/" in line
                   for line in access.splitlines())

    denied = [
        ("no_token", None, 401),
        ("wrong_audience", token("agentgateway-lab", "langgraph-lab", "invalid-mcp-audience"), 401),
        ("unauthorized_subject", token("agentgateway-lab", "default"), 403),
    ]
    initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "xentinelops-lab", "version": "1"},
    }}
    for label, credential, expected in denied:
        headers = {"Accept": "application/json, text/event-stream"}
        if credential:
            headers["Authorization"] = f"Bearer {credential}"
        before = backend_hits()
        async with httpx.AsyncClient(verify=tls, headers=headers) as client:
            response = await client.post(URL, json=initialize)
        hits = backend_hits() - before
        print(json.dumps({"case": label, "http": response.status_code, "mcp_requests": hits}))
        assert response.status_code == expected and hits == 0, response.text

    inventory = json.loads(kubectl("-n", INPUT["namespace"], "get", "deploy",
                                    INPUT["deployment"], "-o", "json"))
    observed = {
        **INPUT, "desired_replicas": inventory["spec"]["replicas"],
        "ready_replicas": inventory["status"].get("readyReplicas", 0),
        "available_replicas": inventory["status"].get("availableReplicas", 0),
    }
    for namespace, account in [
        ("agentgateway-lab", "langgraph-lab"),
        ("kagent", "deployment-health-investigator"),
        ("kagent", "kagent-controller"),
    ]:
        before = backend_hits()
        async with httpx.AsyncClient(verify=tls, headers={
            "Authorization": f"Bearer {token(namespace, account)}",
        }) as client, streamable_http_client(URL, http_client=client, terminate_on_close=False) as streams:
            async with ClientSession(*streams[:2]) as session:
                await session.initialize()
                names = [tool.name for tool in (await session.list_tools()).tools]
                assert names == [TOOL], names
                result = await session.call_tool(TOOL, INPUT)
                assert not result.isError and result.structuredContent == observed, result
                tool_allowed_hits = backend_hits()
                response = await client.post(URL, headers={
                    "Accept": "application/json, text/event-stream",
                    "Mcp-Session-Id": streams[2](),
                }, json={"jsonrpc": "2.0", "id": 999, "method": "tools/call",
                         "params": {"name": "unsupported_tool", "arguments": INPUT}})
                assert response.status_code == 400, (response.status_code, response.text)
                assert backend_hits() == tool_allowed_hits
        hits = backend_hits() - before
        assert hits >= 2, hits
        print(json.dumps({"subject": f"system:serviceaccount:{namespace}:{account}",
                          "tools": names, "result": result.structuredContent,
                          "unsupported_tool": "denied", "mcp_requests": hits}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ca", required=True, help="The lab TLS certificate in PEM format")
    asyncio.run(main(parser.parse_args().ca))
