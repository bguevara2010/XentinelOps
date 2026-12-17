"""Incident closure fields and a deterministic Markdown RCA draft."""

from datetime import timezone
from html import escape
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, StringConstraints
from typing_extensions import NotRequired, TypedDict

RCA_DIR = Path("docs/rca")
APPROVAL_PREFIX = "<!-- xentinelops-approved-rca: "

ClosureText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class ClosureRequest(BaseModel):
    resolved_at: AwareDatetime
    action: ClosureText
    recovery_verification: ClosureText
    laboratory: bool
    confirmed_cause: ClosureText | None = None


class IncidentClosure(TypedDict):
    resolved_at: str
    action: str
    recovery_verification: str
    laboratory: bool
    cause_status: Literal["confirmed", "unverified"]
    confirmed_cause: str | None


def closure_record(request: ClosureRequest) -> IncidentClosure:
    return {
        "resolved_at": request.resolved_at.astimezone(timezone.utc).isoformat(),
        "action": request.action,
        "recovery_verification": request.recovery_verification,
        "laboratory": request.laboratory,
        "cause_status": "confirmed" if request.confirmed_cause else "unverified",
        "confirmed_cause": request.confirmed_cause,
    }


def quote(text: str) -> str:
    return "\n".join("> " + escape(line) for line in text.splitlines())


def draft_rca(incident_id: UUID, created_at: str, incident: dict, closure: IncidentClosure) -> str:
    evidence = incident["evidence"]
    rows = []
    for item in evidence:
        if item["simulated"]:
            rows.append(f"- Simulated fixture `{item['fixture']}`. {escape(item['observation'])}")
        elif item["verified"]:
            rows.append(
                f"- Verified {escape(item['namespace'])}/{escape(item['deployment'])} via "
                f"`{item['source']}` (invocation `{item['invocation_id']}`). "
                f"{item['desired_replicas']} desired, {item['ready_replicas']} ready, "
                f"{item['available_replicas']} available."
            )
        else:
            rows.append(f"- Unverified observation from `{item['source']}`. {escape(item['reason'])}.")
    simulation = "Yes" if any(item["simulated"] for item in evidence) else "No"
    laboratory = "Yes" if closure["laboratory"] else "No"
    cause = f"Confirmed by the operator.\n\n{quote(closure['confirmed_cause'])}" if closure["confirmed_cause"] else "Unverified."
    return "\n".join([
        "# RCA draft",
        "",
        f"- Incident ID `{incident_id}`",
        f"- Opened (UTC) `{created_at}`",
        f"- Resolved (UTC) `{closure['resolved_at']}`",
        f"- Affected service `{incident['affected_service']}`",
        f"- Laboratory incident **{laboratory}**",
        f"- Contains simulated evidence **{simulation}**",
        "",
        "## Symptom",
        "",
        quote(incident["report"]),
        "",
        "## Evidence",
        "",
        *(rows or ["- No observations were recorded."]),
        "",
        "## Cause",
        "",
        cause,
        "",
        "## Action taken",
        "",
        quote(closure["action"]),
        "",
        "## Recovery verification",
        "",
        quote(closure["recovery_verification"]),
        "",
    ])


class RCAReference(TypedDict):
    incident_id: str
    incident_date: str
    resolved_at: str
    approved_at: str
    laboratory: bool
    simulated_evidence: bool
    action: str


class RCAApproval(RCAReference):
    path: str
    approved_by: NotRequired[str]
    draft_sha256: NotRequired[str]


def export_approved_rca(approval: RCAApproval, markdown: str) -> None:
    path = Path(approval["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = json.dumps(approval, ensure_ascii=True).replace("--", r"\u002d\u002d")
    rendered = f"{APPROVAL_PREFIX}{metadata} -->\n\n{markdown}"
    if path.exists() and path.read_text(encoding="utf-8") == rendered:
        return
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(rendered)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
