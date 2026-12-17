"""Stream the kagent A2A endpoint and retain only correlated MCP evidence."""

from http.client import HTTPException
import json
from typing import Iterable, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from typing_extensions import NotRequired, TypedDict

TOOL_NAME = "get_deployment_health"
NAMESPACE = "xentinelops-demo"
DEFAULT_AGENT_URL = "http://127.0.0.1:18083/api/a2a/kagent/deployment-health-investigator/"
COUNT_FIELDS = ("desired_replicas", "ready_replicas", "available_replicas")


class ReplicaCounts(TypedDict):
    desired_replicas: int
    ready_replicas: int
    available_replicas: int


class VerifiedEvidence(ReplicaCounts):
    simulated: Literal[False]
    verified: Literal[True]
    source: Literal["kagent_a2a", "direct_mcp"]
    namespace: str
    deployment: str
    task_id: NotRequired[str]
    invocation_id: str


class UnverifiedEvidence(TypedDict):
    simulated: Literal[False]
    verified: Literal[False]
    source: Literal["kagent_a2a"]
    namespace: str
    deployment: str
    reason: str


class EvidenceError(ValueError):
    pass


def validate_health(
    output: object, namespace: str, deployment: str, *, error: str = "invalid_tool_result"
) -> ReplicaCounts:
    if not isinstance(output, dict) or output.get("namespace") != namespace or output.get("deployment") != deployment:
        raise EvidenceError(error)
    counts = [output.get(field) for field in COUNT_FIELDS]
    if any(type(value) is not int or value < 0 for value in counts):
        raise EvidenceError(error)
    return {"desired_replicas": counts[0], "ready_replicas": counts[1], "available_replicas": counts[2]}


def sse_events(lines: Iterable[bytes]) -> Iterable[dict]:
    data: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            event = json.loads("\n".join(data))
            if not isinstance(event, dict):
                raise EvidenceError("invalid_a2a_event")
            yield event
            data.clear()


def verify_tool_events(
    events: Iterable[dict], request_id: str, deployment: str
) -> VerifiedEvidence:
    target = {"namespace": NAMESPACE, "deployment": deployment}
    calls: set[tuple[str, str]] = set()
    matched: VerifiedEvidence | None = None
    for event in events:
        if event.get("id") != request_id:
            continue
        if "error" in event:
            raise EvidenceError("a2a_protocol_error")
        result = event.get("result", {})
        task_id = result.get("taskId")
        if not isinstance(task_id, str) or not task_id:
            continue
        message = result.get("status", {}).get("message", {})
        if message.get("role") != "agent":
            continue
        for part in message.get("parts", []):
            if part.get("kind") != "data":
                continue
            data = part.get("data", {})
            invocation_id = data.get("id")
            if data.get("name") != TOOL_NAME or not isinstance(invocation_id, str) or not invocation_id:
                continue
            key = (task_id, invocation_id)
            event_type = part.get("metadata", {}).get("adk_type")
            if event_type == "function_call" and data.get("args") == target:
                calls.add(key)
            if event_type != "function_response" or key not in calls:
                continue
            output = data.get("response", {}).get("output")
            matched = {
                "simulated": False,
                "verified": True,
                "source": "kagent_a2a",
                "namespace": NAMESPACE,
                "deployment": deployment,
                "task_id": task_id,
                "invocation_id": invocation_id,
                **validate_health(output, NAMESPACE, deployment),
            }
    if matched is None:
        raise EvidenceError("missing_tool_result" if calls else "missing_expected_tool_call")
    return matched


class DeploymentHealthClient:
    def __init__(self, url: str, timeout: float) -> None:
        self.url = url
        self.timeout = timeout

    def fetch(self, deployment: str) -> VerifiedEvidence | UnverifiedEvidence:
        request_id = str(uuid4())
        question = f"¿Cuántas réplicas deseadas, listas y disponibles tiene {deployment} en {NAMESPACE}?"
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "message/stream",
            "params": {"message": {
                "kind": "message",
                "messageId": str(uuid4()),
                "role": "user",
                "parts": [{"kind": "text", "text": question}],
            }},
        }
        request = Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return verify_tool_events(sse_events(response), request_id, deployment)
        except HTTPError as exc:
            exc.close()
            reason = f"a2a_http_{exc.code}"
        except TimeoutError:
            reason = "a2a_timeout"
        except URLError as exc:
            reason = "a2a_timeout" if isinstance(exc.reason, TimeoutError) else "a2a_connection_error"
        except ConnectionError:
            reason = "a2a_connection_error"
        except EvidenceError as exc:
            reason = str(exc)
        except (HTTPException, OSError, ValueError, TypeError, AttributeError):
            reason = "invalid_a2a_stream"
        return unverified_evidence(deployment, reason)


def unverified_evidence(deployment: str, reason: str) -> UnverifiedEvidence:
    return {
        "simulated": False,
        "verified": False,
        "source": "kagent_a2a",
        "namespace": NAMESPACE,
        "deployment": deployment,
        "reason": reason,
    }
