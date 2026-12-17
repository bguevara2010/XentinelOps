"""Local, checkpointed incident orchestration with simulated or verified A2A evidence."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
import math
import os
from pathlib import Path
import re
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, StringConstraints
from typing_extensions import NotRequired, TypedDict

from xentinelops_a2a import (
    DEFAULT_AGENT_URL,
    DeploymentHealthClient,
    EvidenceError,
    UnverifiedEvidence,
    VerifiedEvidence,
)
from xentinelops_a2a_breaker import A2ACircuitBreaker, CIRCUIT_OPEN, TRANSPORT_FAILURES
from xentinelops_approval_auth import ApprovalAuthorization, Identity
from xentinelops_alertmanager import AlertOccurrences, AlertResult, WebhookPayload, WebhookResult
from xentinelops_fallback import DeploymentHealthFallback, FallbackSummary
from xentinelops_github import GitHubCorrelation, GitHubHistory
from xentinelops_github_publish import GitHubPublisher, PublicationUnavailable
from xentinelops_inference_cost import DEFAULT_PRICES, load_tariffs
from xentinelops_incident_chat import WRITE_REQUEST, answer_question
from xentinelops_infrastructure import (
    REQUEST, PreviewUnavailable, Proposal, Proposals, ReplicaTarget, ReviewConflict, build_proposal,
)
from xentinelops_llm import DEFAULT_MODEL, DEFAULT_URL, MockProvider, OllamaProvider
from xentinelops_model_usage import IncidentModelUsage, ModelUsage
from xentinelops_opa import IncidentPolicy, OPAUnavailable
from xentinelops_rca import (
    RCA_DIR, ClosureRequest, IncidentClosure, RCAApproval, RCAReference,
    closure_record, draft_rca, export_approved_rca,
)

from xentinelops_telemetry import IncidentTelemetry

Service = Literal["orders", "inventory", "unknown"]
ExecutionStatus = Literal[
    "submitted",
    "triaged",
    "awaiting_diagnosis",
    "evidence_collected",
    "completed",
    "investigation_incomplete",
    "needs_context",
]

class SimulatedEvidence(TypedDict):
    simulated: Literal[True]
    fixture: str
    observation: str


Evidence = SimulatedEvidence | VerifiedEvidence | UnverifiedEvidence


class SimulatedDiagnosis(TypedDict):
    summary: str
    model: str
    provider_reply: str


class VerifiedDiagnosis(TypedDict):
    source: Literal["kagent_a2a", "direct_mcp"]
    invocation_id: str
    finding: Literal["no_available_replicas", "below_desired_availability", "desired_availability_met"]
    observed: VerifiedEvidence
    cause_status: Literal["unverified"]
    unchecked: list[str]


Diagnosis = SimulatedDiagnosis | VerifiedDiagnosis


class KnowledgeChunk(TypedDict):
    text: str
    title: str
    path: str
    section: str
    score: float
    source_type: NotRequired[Literal["runbook", "rca"]]
    rca: NotRequired[RCAReference]


class KnowledgeContext(TypedDict):
    status: Literal["disabled", "found", "no_results", "failed"]
    fragments: list[KnowledgeChunk]


class IncidentState(TypedDict):
    report: str
    affected_service: Service
    evidence: list[Evidence]
    diagnosis: Diagnosis | None
    fallback_summary: NotRequired[FallbackSummary]
    knowledge_context: NotRequired[KnowledgeContext]
    closure: NotRequired[IncidentClosure]
    rca_markdown: NotRequired[str]
    rca_approval: NotRequired[RCAApproval]
    github_correlation: NotRequired[GitHubCorrelation]
    status: ExecutionStatus


class IncidentResponse(IncidentState):
    incident_id: str
    pending_nodes: list[str]
    model_usage: IncidentModelUsage


class IncidentRequest(BaseModel):
    report: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    pause_before_diagnosis: bool = False


def triage(state: IncidentState) -> dict:
    match = re.search(r"\b(orders|inventory)\b", state["report"], re.IGNORECASE)
    return {"affected_service": match.group().lower() if match else "unknown", "status": "triaged"}



def route_after_triage(
    state: IncidentState,
) -> Literal["collect_evidence", "needs_context"]:
    if state["affected_service"] == "unknown":
        return "needs_context"

    return "collect_evidence"


def mark_needs_context(state: IncidentState) -> dict:
    return {"status": "needs_context"}

def retrieve_knowledge(state: IncidentState, *, enabled: bool) -> dict:
    context: KnowledgeContext = {"status": "disabled", "fragments": []}
    if enabled:
        from xentinelops_rag import KnowledgeLookupError, lookup

        query = f"{state['report']}\nAffected service: {state['affected_service']}"
        try:
            matches = lookup(query)
        except KnowledgeLookupError:
            context["status"] = "failed"
        else:
            context["status"] = "found" if matches else "no_results"
            context["fragments"] = [
                {"text": match["content"], "title": match["title"], "path": match["path"],
                 "section": match["section"], "score": match["cosine_similarity"],
                 "source_type": match["source_type"],
                 **({"rca": match["rca"]} if match["source_type"] == "rca" else {})}
                for match in matches[:3]
            ]
    return {"knowledge_context": context}


def collect_evidence(
    state: IncidentState, *, a2a_client: A2ACircuitBreaker | None = None
) -> dict:
    service = state["affected_service"]
    if a2a_client is not None:
        deployment = "inventory" if service == "orders" and re.search(r"\b502\b", state["report"]) else service
        with app.state.telemetry.span("evidence.a2a") as span:
            evidence = a2a_client.fetch(deployment)
            span.set_attribute("result", "verified" if evidence["verified"] else "unverified")
            if not evidence["verified"]:
                span.set_attribute("reason", evidence["reason"])
        return {"evidence": [evidence], "status": "evidence_collected"}
    fixtures = {
        "orders": ("orders-upstream", "An example orders request returned HTTP 502 while querying inventory."),
        "inventory": ("inventory-replicas", "Example inventory replica counts are 1 desired and 0 available."),
        "unknown": ("unknown-service", "No deployment fixture matches the reported service."),
    }
    fixture, observation = fixtures[service]
    return {
        "evidence": [{"simulated": True, "fixture": fixture, "observation": observation}],
        "status": "awaiting_diagnosis",
    }


def route_after_evidence(
    state: IncidentState, *, fallback_enabled: bool = False,
) -> Literal["diagnosis", "diagnose_verified", "collect_fallback", "investigation_incomplete"]:
    evidence = state["evidence"]
    if evidence and all(item["simulated"] for item in evidence):
        return "diagnosis"
    if any(not item["simulated"] and item["verified"] for item in evidence):
        return "diagnose_verified"
    if fallback_enabled and fallback_trigger(state) is not None:
        return "collect_fallback"
    return "investigation_incomplete"


def fallback_trigger(state: IncidentState) -> UnverifiedEvidence | None:
    return next((
        item for item in state["evidence"]
        if not item["simulated"] and not item["verified"]
        and (item["reason"] in TRANSPORT_FAILURES or item["reason"] == CIRCUIT_OPEN)
    ), None)


def collect_fallback(state: IncidentState, *, fallback: DeploymentHealthFallback | None) -> dict:
    trigger = fallback_trigger(state)
    if fallback is None or trigger is None:
        return mark_investigation_incomplete(state)
    record: FallbackSummary = {
        "reason": trigger["reason"],
        "provider": fallback.provider_name,
        "model": fallback.model_id,
        "status": "pending",
        "input_tokens": None,
        "output_tokens": None,
        "text": None,
        "error": None,
    }
    try:
        observation = fallback.collect(trigger["namespace"], trigger["deployment"])
    except EvidenceError as exc:
        return {"fallback_summary": {**record, "status": "mcp_failed", "error": str(exc)}}
    return {"evidence": [*state["evidence"], observation], "fallback_summary": record}


def finish_fallback(
    state: IncidentState, config: RunnableConfig, *, fallback: DeploymentHealthFallback | None
) -> dict:
    record = state.get("fallback_summary")
    if record is None or record["status"] != "pending":
        return mark_investigation_incomplete(state)
    observation = next((
        item for item in state["evidence"]
        if not item["simulated"] and item["verified"] and item["source"] == "direct_mcp"
    ), None)
    if observation is None:
        return mark_investigation_incomplete(state)
    result = diagnose_verified(state)
    if (fallback is None or fallback.model_id != record["model"]
            or fallback.provider_name != record["provider"]):
        result["fallback_summary"] = {**record, "status": "failed", "error": "fallback_configuration_changed"}
        return result
    result["fallback_summary"] = fallback.summarize(config["configurable"]["thread_id"], record, observation)
    return result


def diagnose_verified(state: IncidentState) -> dict:
    evidence = next(
        item for item in state["evidence"] if not item["simulated"] and item["verified"]
    )
    available = evidence["available_replicas"]
    if available == 0:
        finding = "no_available_replicas"
    elif available < evidence["desired_replicas"]:
        finding = "below_desired_availability"
    else:
        finding = "desired_availability_met"
    diagnosis: VerifiedDiagnosis = {
        "source": evidence["source"],
        "invocation_id": evidence["invocation_id"],
        "finding": finding,
        "observed": evidence,
        "cause_status": "unverified",
        "unchecked": [
            "Why the Deployment has the observed replica counts.",
            "Whether the Deployment state caused the reported symptom.",
        ],
    }
    return {"diagnosis": diagnosis, "status": "completed"}


def mark_investigation_incomplete(state: IncidentState) -> dict:
    return {"diagnosis": None, "status": "investigation_incomplete"}


def diagnose(state: IncidentState) -> dict:
    evidence = state["evidence"]
    if not evidence or not all(item["simulated"] for item in evidence):
        return {}
    observation = evidence[0]["observation"]
    result = MockProvider().chat([
        {"role": "system", "content": "Evaluate the report using only the simulated evidence."},
        {"role": "user", "content": f"Report: {state['report']}\nSimulated evidence: {observation}"},
    ])
    return {
        "diagnosis": {
            "summary": f"Simulated diagnosis. {observation} This fixture does not establish a live incident cause.",
            "model": result.model,
            "provider_reply": result.text,
        },
        "status": "completed",
    }


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    db_path = Path(os.environ.get("XENTINELOPS_CHECKPOINT_DB", ".xentinelops/incidents.sqlite3"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    mode = os.environ.get("XENTINELOPS_EVIDENCE_MODE", "simulated")
    if mode not in ("simulated", "a2a"):
        raise ValueError("XENTINELOPS_EVIDENCE_MODE must be simulated or a2a")
    app.state.telemetry = IncidentTelemetry()
    a2a_client = None
    if mode == "a2a":
        timeout = float(os.environ.get("XENTINELOPS_A2A_TIMEOUT", "120"))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("XENTINELOPS_A2A_TIMEOUT must be positive and finite")
        client = DeploymentHealthClient(os.environ.get("XENTINELOPS_A2A_URL", DEFAULT_AGENT_URL), timeout)
        a2a_client = A2ACircuitBreaker(
            client.fetch,
            int(os.environ.get("XENTINELOPS_A2A_FAILURE_THRESHOLD", "3")),
            float(os.environ.get("XENTINELOPS_A2A_CIRCUIT_COOLDOWN", "30")),
            app.state.telemetry,
        )
    fallback_flag = os.environ.get("XENTINELOPS_ENABLE_FALLBACK", "false")
    if fallback_flag not in ("true", "false"):
        raise ValueError("XENTINELOPS_ENABLE_FALLBACK must be true or false")
    app.state.model_usage = ModelUsage(
        db_path, int(os.environ.get("XENTINELOPS_INCIDENT_OUTPUT_TOKEN_BUDGET", "256")), app.state.telemetry,
        load_tariffs(Path(os.environ.get("XENTINELOPS_PRICING_FILE", DEFAULT_PRICES))),
    )
    app.state.telemetry.registry.register(app.state.model_usage)
    fallback = (
        DeploymentHealthFallback(db_path, app.state.model_usage)
        if mode == "a2a" and fallback_flag == "true" else None
    )
    workflow = StateGraph(IncidentState)
    workflow.add_node("triage", triage)
    workflow.add_node("retrieve_knowledge", partial(
        retrieve_knowledge, enabled=os.environ.get("XENTINELOPS_ENABLE_KNOWLEDGE") == "true"
    ))
    workflow.add_node("collect_evidence", partial(collect_evidence, a2a_client=a2a_client))
    workflow.add_node("diagnosis", diagnose)
    workflow.add_node("diagnose_verified", diagnose_verified)
    workflow.add_node("investigation_incomplete", mark_investigation_incomplete)
    workflow.add_node("needs_context", mark_needs_context)
    workflow.add_node("collect_fallback", partial(collect_fallback, fallback=fallback))
    workflow.add_node("finish_fallback", partial(finish_fallback, fallback=fallback))
    workflow.add_edge(START, "triage")
    workflow.add_conditional_edges(
        "triage",
        route_after_triage,
        {"collect_evidence": "retrieve_knowledge", "needs_context": "needs_context"},
    )
    workflow.add_edge("retrieve_knowledge", "collect_evidence")
    workflow.add_conditional_edges(
        "collect_evidence",
        partial(route_after_evidence, fallback_enabled=fallback is not None),
        {
            "diagnosis": "diagnosis",
            "diagnose_verified": "diagnose_verified",
            "collect_fallback": "collect_fallback",
            "investigation_incomplete": "investigation_incomplete",
        },
    )
    workflow.add_edge("collect_fallback", "finish_fallback")
    workflow.add_edge("finish_fallback", END)
    workflow.add_edge("diagnose_verified", END)
    workflow.add_edge("investigation_incomplete", END)
    workflow.add_edge("diagnosis", END)
    workflow.add_edge("needs_context", END)
    with SqliteSaver.from_conn_string(str(db_path)) as checkpointer:
        app.state.infrastructure_proposals = Proposals(checkpointer.conn)
        app.state.alert_occurrences = AlertOccurrences(checkpointer.conn)
        app.state.approval_authorization = ApprovalAuthorization(checkpointer.conn)
        app.state.incident_policy = IncidentPolicy(
            os.environ.get("XENTINELOPS_OPA_URL", "http://127.0.0.1:18181")
        )
        chat_mode = os.environ.get("XENTINELOPS_CONSOLE_CHAT_PROVIDER", "mock")
        app.state.console_chat_provider_name = chat_mode
        app.state.console_chat_max_output_tokens = 16 if chat_mode == "ollama" else 0
        if chat_mode == "mock":
            app.state.console_chat_model = "mock"
            app.state.console_chat_provider = MockProvider()
        elif chat_mode == "ollama":
            app.state.console_chat_model = os.environ.get("XENTINELOPS_CONSOLE_CHAT_MODEL", DEFAULT_MODEL)
            app.state.console_chat_provider = OllamaProvider(
                base_url=os.environ.get("XENTINELOPS_OLLAMA_URL", DEFAULT_URL),
                model=app.state.console_chat_model,
                max_output_tokens=app.state.console_chat_max_output_tokens,
            )
        else:
            raise ValueError("XENTINELOPS_CONSOLE_CHAT_PROVIDER must be mock or ollama")
        app.state.github_history = None
        if os.environ.get("XENTINELOPS_ENABLE_GITHUB") == "true":
            hours = int(os.environ.get("XENTINELOPS_GITHUB_WINDOW_HOURS", "24"))
            timeout = float(os.environ.get("XENTINELOPS_GITHUB_TIMEOUT", "5"))
            if hours <= 0 or not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("GitHub window and timeout must be positive")
            app.state.github_history = GitHubHistory(hours, timeout)
        app.state.slack_notifications = None
        channel_id = os.environ.get("XENTINELOPS_SLACK_CHANNEL_ID", "").strip()
        if channel_id:
            token = os.environ.get("SLACK_BOT_TOKEN", "").strip()
            if not token:
                raise ValueError("SLACK_BOT_TOKEN is required when XENTINELOPS_SLACK_CHANNEL_ID is set")
            from xentinelops_slack_notifications import SlackNotifications

            app.state.slack_notifications = SlackNotifications(checkpointer.conn, channel_id, token)
        app.state.graph = workflow.compile(checkpointer=checkpointer)
        app.state.execution_lock = Lock()
        with app.state.telemetry.tracing(os.environ.get("XENTINELOPS_OTLP_TRACES_ENDPOINT")):
            yield


app = FastAPI(title="XentinelOps Incident Orchestration", lifespan=lifespan)


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(app.state.telemetry.registry), headers={"Content-Type": CONTENT_TYPE_LATEST})


def thread_config(incident_id: UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(incident_id)}}


def incident_response(incident_id: UUID) -> IncidentResponse:
    snapshot = app.state.graph.get_state(thread_config(incident_id))
    if not snapshot.values:
        raise HTTPException(status_code=404, detail="Incident not found")
    return {
        **snapshot.values,
        "incident_id": str(incident_id),
        "pending_nodes": list(snapshot.next),
        "model_usage": app.state.model_usage.for_incident(str(incident_id)),
    }


def start_incident(
    incident_id: UUID, report: str, *, pause_before_diagnosis: bool = False
) -> IncidentResponse:
    state: IncidentState = {
        "report": report,
        "affected_service": "unknown",
        "evidence": [],
        "diagnosis": None,
        "status": "submitted",
    }
    with app.state.telemetry.span("incident.investigation", **{"incident.id": str(incident_id)}) as span:
        app.state.graph.invoke(
            state,
            thread_config(incident_id),
            interrupt_before=(
                ["diagnosis", "diagnose_verified", "finish_fallback"] if pause_before_diagnosis else None
            ),
            durability="sync",
        )
        result = incident_response(incident_id)
        span.set_attribute("result", result["status"])
        return result


@app.post("/incidents", status_code=201)
def create_incident(body: IncidentRequest) -> IncidentResponse:
    with app.state.execution_lock:
        return start_incident(uuid4(), body.report, pause_before_diagnosis=body.pause_before_diagnosis)


@app.post("/webhooks/alertmanager")
def ingest_alertmanager(payload: WebhookPayload) -> WebhookResult:
    results = []
    with app.state.execution_lock:
        for alert in payload.alerts:
            incident_id = None
            if alert.status == "firing":
                incident_id, report = app.state.alert_occurrences.reserve(alert)
                config = thread_config(incident_id)
                snapshot = app.state.graph.get_state(config)
                if snapshot.next:
                    resume_investigation(incident_id)
                elif not snapshot.values:
                    start_incident(incident_id, report)
                if app.state.github_history is not None and "github_correlation" not in snapshot.values:
                    correlation = app.state.github_history.lookup(alert.startsAt)
                    app.state.graph.update_state(config, {"github_correlation": correlation})
                if app.state.slack_notifications is not None:
                    app.state.slack_notifications.notify(alert, incident_response(incident_id))
            results.append(AlertResult(
                fingerprint=alert.fingerprint,
                startsAt=alert.startsAt,
                status=alert.status,
                incident_id=incident_id,
            ))
    return WebhookResult(alerts=results)


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: UUID) -> IncidentResponse:
    with app.state.execution_lock:
        return incident_response(incident_id)


def resume_investigation(incident_id: UUID) -> IncidentResponse:
    with app.state.telemetry.span("incident.resume", **{"incident.id": str(incident_id)}) as span:
        app.state.graph.invoke(None, thread_config(incident_id), durability="sync")
        result = incident_response(incident_id)
        span.set_attribute("result", result["status"])
        return result


@app.post("/incidents/{incident_id}/resume")
def resume_incident(incident_id: UUID) -> IncidentResponse:
    with app.state.execution_lock:
        incident = incident_response(incident_id)
        if incident["pending_nodes"]:
            return resume_investigation(incident_id)
        return incident


@app.post("/incidents/{incident_id}/close")
def close_incident(incident_id: UUID, body: ClosureRequest) -> IncidentResponse:
    closure = closure_record(body)
    with app.state.execution_lock:
        incident = incident_response(incident_id)
        if "closure" in incident:
            if incident["closure"] != closure:
                raise HTTPException(status_code=409, detail="Incident is already closed with different details")
            return incident
        if incident["pending_nodes"]:
            raise HTTPException(status_code=409, detail="Finish the pending investigation before closing")
        config = thread_config(incident_id)
        created_at = incident_opened_at(config)
        markdown = draft_rca(incident_id, created_at, incident, closure)
        app.state.graph.update_state(config, {"closure": closure, "rca_markdown": markdown})
        return incident_response(incident_id)


def incident_opened_at(config: RunnableConfig) -> str:
    return min(
        snapshot.created_at for snapshot in app.state.graph.get_state_history(config)
        if snapshot.created_at is not None
    )


def authorize_incident(
    incident_id: UUID, authorization: str | None, action: str, *,
    proposal_requester: str | None = None, proposal_approver: str | None = None,
) -> Identity:
    audit = app.state.approval_authorization
    identity = audit.authenticate(authorization)
    if identity is None:
        audit.record(incident_id, "unauthenticated", None, action=action, reason="invalid_credential")
        raise HTTPException(
            status_code=401, detail="Valid bearer credentials required",
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        )
    try:
        context = {
            key: value for key, value in {
                "proposal_requester": proposal_requester, "proposal_approver": proposal_approver,
            }.items() if value is not None
        }
        allowed, reason = app.state.incident_policy.decide(identity, action, incident_id, **context)
    except OPAUnavailable as exc:
        audit.record(incident_id, "policy_unavailable", identity, action=action, reason="opa_unavailable")
        raise HTTPException(status_code=503, detail="Incident authorization service unavailable") from exc
    audit.record(incident_id, "allowed" if allowed else "forbidden", identity, action=action, reason=reason)
    if not allowed:
        detail = {
            "chat_is_read_only": "Incident chat is read-only.",
            "independent_reviewer_required": "A reviewer other than the requester must approve this change.",
        }.get(reason, "Action is not permitted.")
        raise HTTPException(status_code=403, detail=detail)
    return identity


@app.post("/incidents/{incident_id}/rca/approve")
def approve_rca(
    incident_id: UUID, authorization: Annotated[str | None, Header()] = None
) -> IncidentResponse:
    with app.state.execution_lock:
        identity = authorize_incident(incident_id, authorization, "rca.approve")
        incident = incident_response(incident_id)
        if "closure" not in incident or "rca_markdown" not in incident:
            raise HTTPException(status_code=409, detail="Close the incident before approving its RCA")
        draft_sha256 = sha256(incident["rca_markdown"].encode("utf-8")).hexdigest()
        approval = incident.get("rca_approval")
        if approval is not None and approval.get("draft_sha256", draft_sha256) != draft_sha256:
            raise HTTPException(status_code=409, detail="Saved draft differs from the approved draft")
        if approval is None:
            config = thread_config(incident_id)
            closure = incident["closure"]
            approval = {
                "incident_id": str(incident_id),
                "incident_date": incident_opened_at(config),
                "resolved_at": closure["resolved_at"],
                "approved_at": datetime.now(timezone.utc).isoformat(),
                "approved_by": identity.name,
                "draft_sha256": draft_sha256,
                "laboratory": closure["laboratory"],
                "simulated_evidence": any(item["simulated"] for item in incident["evidence"]),
                "action": closure["action"],
                "path": (RCA_DIR / f"{incident_id}.md").as_posix(),
            }
            app.state.graph.update_state(config, {"rca_approval": approval})
        try:
            export_approved_rca(approval, incident["rca_markdown"])
        except OSError as exc:
            raise HTTPException(status_code=503, detail="RCA approved. Retry export when storage is available.") from exc
        return incident_response(incident_id)


CONSOLE_DIR = Path(__file__).resolve().parent / "ui"


@app.get("/console", include_in_schema=False)
def incident_console() -> FileResponse:
    return FileResponse(CONSOLE_DIR / "incident-console.html", headers={
        "Content-Security-Policy": (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/console/logo.png", include_in_schema=False)
def incident_console_logo() -> FileResponse:
    return FileResponse(CONSOLE_DIR / "xentinelops-logo.png", media_type="image/png")


@app.get("/console/incident.js", include_in_schema=False)
def incident_console_script() -> FileResponse:
    return FileResponse(CONSOLE_DIR / "incident-console.js", media_type="text/javascript")


@app.get("/console/incidents/{incident_id}")
def console_incident(
    incident_id: UUID, response: Response, authorization: Annotated[str | None, Header()] = None
) -> dict:
    with app.state.execution_lock:
        identity = authorize_incident(incident_id, authorization, "incident.read")
        incident = incident_response(incident_id)
    publication = "not_published"
    if "rca_approval" in incident:
        try:
            from xentinelops_rag import publication_status

            publication = publication_status(incident["rca_approval"], incident["rca_markdown"])
        except ImportError:
            publication = "unavailable"
    response.headers["Cache-Control"] = "no-store"
    return {"role": identity.role, "identity": identity.name, "incident": incident, "publication": publication}


class IncidentQuestion(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


@app.post("/console/incidents/{incident_id}/ask")
def ask_incident(
    incident_id: UUID, body: IncidentQuestion, response: Response,
    authorization: Annotated[str | None, Header()] = None,
) -> dict:
    with app.state.execution_lock:
        action = "incident.chat.write" if WRITE_REQUEST.search(body.question) else "incident.ask"
        authorize_incident(incident_id, authorization, action)
        incident = incident_response(incident_id)
    response.headers["Cache-Control"] = "no-store"
    chat = partial(
        app.state.model_usage.chat, str(incident_id), app.state.console_chat_provider_name,
        app.state.console_chat_model, app.state.console_chat_max_output_tokens, app.state.console_chat_provider,
    )
    with app.state.telemetry.span("incident.chat", **{"incident.id": str(incident_id)}) as span:
        answer = answer_question(body.question, incident, chat)
        span.set_attribute("result", answer["status"])
    return {**answer, "model_usage": app.state.model_usage.for_incident(str(incident_id))}


class InfrastructureRequest(BaseModel):
    request: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


@app.post("/console/incidents/{incident_id}/infrastructure-proposals", status_code=201)
def propose_infrastructure_change(
    incident_id: UUID, body: InfrastructureRequest, response: Response,
    authorization: Annotated[str | None, Header()] = None,
) -> Proposal:
    with app.state.execution_lock:
        identity = authorize_incident(incident_id, authorization, "infra.propose")
        incident_response(incident_id)
        if not REQUEST.fullmatch(body.request):
            raise HTTPException(
                status_code=422,
                detail="Request is ambiguous or outside the allowed scope: two replicas of inventory only.",
            )
        try:
            proposal = build_proposal(incident_id, identity.name, ReplicaTarget())
        except PreviewUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        app.state.infrastructure_proposals.save(proposal)
    response.headers["Cache-Control"] = "no-store"
    return proposal


@app.get("/console/incidents/{incident_id}/infrastructure-proposals/{proposal_id}")
def read_infrastructure_proposal(
    incident_id: UUID, proposal_id: UUID, response: Response,
    authorization: Annotated[str | None, Header()] = None,
) -> Proposal:
    with app.state.execution_lock:
        authorize_incident(incident_id, authorization, "infra.proposal.read")
        proposal = app.state.infrastructure_proposals.get(incident_id, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Proposal not found.")
    response.headers["Cache-Control"] = "no-store"
    return proposal


class InfrastructureReview(BaseModel):
    base_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
    diff_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


@app.post("/console/incidents/{incident_id}/infrastructure-proposals/{proposal_id}/approve")
def approve_infrastructure_change(
    incident_id: UUID, proposal_id: UUID, body: InfrastructureReview, response: Response,
    authorization: Annotated[str | None, Header()] = None,
) -> Proposal:
    with app.state.execution_lock:
        store = app.state.infrastructure_proposals
        proposal = store.get(incident_id, proposal_id)
        if proposal is None:
            authorize_incident(incident_id, authorization, "infra.proposal.read")
            raise HTTPException(status_code=404, detail="Proposal not found.")
        identity = authorize_incident(
            incident_id, authorization, "infra.approve", proposal_requester=proposal.requested_by,
        )
        try:
            reviewed = store.approve(incident_id, proposal_id, identity.name, body.base_sha, body.diff_sha256)
        except (PreviewUnavailable, ReviewConflict) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    if reviewed.status == "stale":
        raise HTTPException(status_code=409, detail="Main has advanced. Regenerate this proposal before approval.")
    response.headers["Cache-Control"] = "no-store"
    return reviewed



@app.post("/console/incidents/{incident_id}/infrastructure-proposals/{proposal_id}/publish")
def publish_infrastructure_change(
    incident_id: UUID, proposal_id: UUID, response: Response,
    authorization: Annotated[str | None, Header()] = None,
) -> Proposal:
    with app.state.execution_lock:
        store = app.state.infrastructure_proposals
        proposal = store.get(incident_id, proposal_id)
        if proposal is None or proposal.approval is None or proposal.status != "approved":
            authorize_incident(incident_id, authorization, "infra.proposal.read")
            if proposal is None:
                raise HTTPException(status_code=404, detail="Proposal not found.")
            raise HTTPException(status_code=409, detail="Approve this proposal before publishing.")
        authorize_incident(
            incident_id, authorization, "infra.publish", proposal_approver=proposal.approval.approved_by,
        )
    credential_file = os.environ.get("XENTINELOPS_GITHUB_PUBLISH_TOKEN_FILE")
    if not credential_file:
        raise HTTPException(status_code=503, detail="The GitHub publication credential is not configured.")
    try:
        publication = GitHubPublisher(Path(credential_file)).publish(proposal)
        with app.state.execution_lock:
            published = store.record_publication(incident_id, proposal_id, publication)
    except (PreviewUnavailable, ReviewConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PublicationUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    return published
