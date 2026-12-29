"""Query the local OPA incident policy and reject malformed decisions."""

from http.client import HTTPException
import json
import re
from urllib.request import Request, urlopen
from uuid import UUID

from xentinelops_approval_auth import Identity


class OPAUnavailable(RuntimeError):
    pass


class IncidentPolicy:
    def __init__(self, base_url: str) -> None:
        self.url = base_url.rstrip("/") + "/v1/data/xentinelops/incident/decision"

    def decide(
        self, identity: Identity, action: str, incident_id: UUID | str, *,
        proposal_requester: str | None = None, proposal_approver: str | None = None,
    ) -> tuple[bool, str]:
        request = Request(
            self.url,
            data=json.dumps({"input": {
                "identity": identity.name,
                "role": identity.role,
                "action": action,
                "incident_id": str(incident_id),
                **({"proposal_requester": proposal_requester} if proposal_requester is not None else {}),
                **({"proposal_approver": proposal_approver} if proposal_approver is not None else {}),
            }}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=2) as response:
                decision = json.load(response)["result"]
            allow, reason = decision["allow"], decision["reason"]
            if type(allow) is not bool or not re.fullmatch(r"[a-z_]{1,64}", reason):
                raise ValueError("invalid policy decision")
            return allow, reason
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
            raise OPAUnavailable("Incident authorization service unavailable") from exc
