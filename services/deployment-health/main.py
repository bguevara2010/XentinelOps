"""Read deployment replica counts through a single MCP tool."""

import json
from pathlib import Path
import ssl
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel

NAMESPACE = "xentinelops-demo"
DEPLOYMENTS = {"orders", "inventory"}
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = "https://kubernetes.default.svc"
MCP_SERVICE = "deployment-health-mcp.kagent.svc.cluster.local"

mcp = FastMCP(
    "deployment-health",
    host="0.0.0.0",
    port=8000,
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{MCP_SERVICE}:*", MCP_SERVICE, "127.0.0.1:*", "localhost:*"],
        allowed_origins=[],
    ),
)


class DeploymentHealth(BaseModel):
    namespace: str
    deployment: str
    desired_replicas: int
    ready_replicas: int
    available_replicas: int


@mcp.tool()
def get_deployment_health(namespace: str, deployment: str) -> DeploymentHealth:
    """Read the desired, ready, and available replicas of orders or inventory in xentinelops-demo."""
    if namespace != NAMESPACE or deployment not in DEPLOYMENTS:
        raise ToolError("Only orders and inventory in namespace xentinelops-demo are allowed.")

    try:
        token = (SERVICE_ACCOUNT / "token").read_text().strip()
        tls = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
        client = build_opener(ProxyHandler({}), HTTPSHandler(context=tls))
        request = Request(
            f"{API}/apis/apps/v1/namespaces/{namespace}/deployments/{deployment}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        with client.open(request, timeout=5) as response:
            data = json.load(response)
        status = data.get("status", {})
        return DeploymentHealth(
            namespace=namespace,
            deployment=deployment,
            desired_replicas=data["spec"].get("replicas", 1),
            ready_replicas=status.get("readyReplicas", 0),
            available_replicas=status.get("availableReplicas", 0),
        )
    except HTTPError as exc:
        exc.close()
        raise ToolError(f"Kubernetes Deployment lookup failed (HTTP {exc.code}).") from None
    except (OSError, URLError, KeyError, TypeError, AttributeError, ValueError):
        raise ToolError("Kubernetes Deployment lookup failed.") from None


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
