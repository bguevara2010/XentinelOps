"""Read-only Git previews for the narrowly scoped infrastructure request."""

from datetime import datetime, timezone
from difflib import unified_diff
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re
import sqlite3
import subprocess
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
import yaml

REPO = Path(__file__).resolve().parent
MANIFEST = "infra/demo/inventory.yaml"
REQUEST = re.compile(
    r"(?:quiero (?:dos|2) réplicas de inventory|"
    r"(?:i want )?(?:two|2) replicas (?:of|for) inventory|"
    r"scale inventory to (?:two|2) replicas|"
    r"(?:i )?(?:need|want|add) (?:to add )?(?:one|1) more (?:pod|replica) (?:to|for) inventory|"
    r"(?:agrega|agregar|necesito|quiero) (?:un|1) (?:pod|réplica) más (?:a|para|en) inventory)[.!]?",
    re.IGNORECASE,
)


class PreviewUnavailable(ValueError):
    """The committed manifest could not be safely previewed."""


class ReviewConflict(ValueError):
    """The review does not match the saved preview."""


class ReplicaTarget(BaseModel):
    kind: Literal["Deployment"] = "Deployment"
    namespace: Literal["xentinelops-demo"] = "xentinelops-demo"
    name: Literal["inventory"] = "inventory"
    replicas: Literal[2] = 2


class ChangeApproval(BaseModel):
    approved_by: str
    approved_at: datetime
    base_sha: str
    diff_sha256: str


class DraftPublication(BaseModel):
    number: int
    url: str
    branch: str
    head_sha: str


class Proposal(BaseModel):
    proposal_id: UUID
    incident_id: UUID
    requested_by: str
    target: ReplicaTarget
    path: Literal["infra/demo/inventory.yaml"] = MANIFEST
    base_sha: str
    diff: str
    diff_sha256: str
    validations: list[str]
    status: Literal["pending", "stale", "approved"] = "pending"
    approval: ChangeApproval | None = None
    publication: DraftPublication | None = None


def git_read(*args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(REPO), *args], encoding="utf-8", stderr=subprocess.DEVNULL, timeout=5,
    )


def changed_manifest(original: str, target: ReplicaTarget) -> str:
    documents = list(yaml.safe_load_all(original))
    matches = [
        (index, item) for index, item in enumerate(documents)
        if isinstance(item, dict)
        and item.get("apiVersion") == "apps/v1" and item.get("kind") == target.kind
        and item.get("metadata", {}).get("name") == target.name
        and item.get("metadata", {}).get("namespace") == target.namespace
    ]
    if len(matches) != 1:
        raise PreviewUnavailable("The base manifest must contain exactly one matching Deployment.")
    index, deployment = matches[0]
    replicas = deployment.get("spec", {}).get("replicas")
    if type(replicas) is not int or replicas != 1:
        raise PreviewUnavailable("The base Deployment must specify exactly one replica.")

    node = list(yaml.compose_all(original, Loader=yaml.SafeLoader))[index]
    for name in ("spec", "replicas"):
        if not isinstance(node, yaml.MappingNode):
            raise PreviewUnavailable("The replica field must be an explicit YAML value.")
        entries = [value for key, value in node.value if key.value == name]
        if len(entries) != 1:
            raise PreviewUnavailable("The replica field must be unambiguous in the base manifest.")
        node = entries[0]
    start, end = node.start_mark.index, node.end_mark.index
    if not isinstance(node, yaml.ScalarNode) or original[start:end] != str(replicas):
        raise PreviewUnavailable("The replica field must be a plain decimal integer.")
    candidate = original[:start] + str(target.replicas) + original[end:]
    documents[index] = {**deployment, "spec": {**deployment["spec"], "replicas": target.replicas}}
    if list(yaml.safe_load_all(candidate)) != documents:
        raise PreviewUnavailable("The preview changes fields outside spec.replicas.")
    return candidate


def main_revision() -> str:
    try:
        return git_read("rev-parse", "--verify", "refs/heads/main^{commit}").strip()
    except (subprocess.SubprocessError, OSError, UnicodeError) as exc:
        raise PreviewUnavailable("Could not resolve the local main revision.") from exc


def manifest_preview(base_sha: str, target: ReplicaTarget) -> tuple[str, str]:
    try:
        original = git_read("show", f"{base_sha}:{MANIFEST}")
        candidate = changed_manifest(original, target)
    except (subprocess.SubprocessError, OSError, yaml.YAMLError, AttributeError, UnicodeError) as exc:
        raise PreviewUnavailable("Could not validate the committed inventory manifest.") from exc
    if not original.endswith("\n"):
        raise PreviewUnavailable("The base manifest must end with a newline.")
    diff = "".join(unified_diff(
        list(StringIO(original)), list(StringIO(candidate)),
        f"a/{MANIFEST}", f"b/{MANIFEST}",
    ))
    return candidate, diff


def manifest_diff(base_sha: str, target: ReplicaTarget) -> str:
    return manifest_preview(base_sha, target)[1]


def approved_content(proposal: Proposal) -> str:
    approval = proposal.approval
    if proposal.status != "approved" or approval is None:
        raise ReviewConflict("Approve this proposal before publishing.")
    content, diff = manifest_preview(proposal.base_sha, proposal.target)
    if (approval.base_sha != proposal.base_sha or diff != proposal.diff
            or sha256(diff.encode("utf-8")).hexdigest() != proposal.diff_sha256
            or approval.diff_sha256 != proposal.diff_sha256):
        raise ReviewConflict("The saved approval does not match the reconstructed change.")
    return content


def build_proposal(incident_id: UUID, requester: str, target: ReplicaTarget) -> Proposal:
    base_sha = main_revision()
    diff = manifest_diff(base_sha, target)
    return Proposal(
        proposal_id=uuid4(), incident_id=incident_id, requested_by=requester, target=target,
        base_sha=base_sha, diff=diff, diff_sha256=sha256(diff.encode("utf-8")).hexdigest(),
        validations=["fixed_manifest_path", "expected_deployment", "only_spec_replicas_changed"],
    )


class Proposals:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS infrastructure_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    requested_by TEXT NOT NULL,
                    payload TEXT NOT NULL
                )
            """)

    def save(self, proposal: Proposal) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO infrastructure_proposals VALUES (?, ?, ?, ?)",
                (str(proposal.proposal_id), str(proposal.incident_id),
                 proposal.requested_by, proposal.model_dump_json()),
            )

    def get(self, incident_id: UUID, proposal_id: UUID) -> Proposal | None:
        row = self.connection.execute("""
            SELECT payload FROM infrastructure_proposals
            WHERE incident_id = ? AND proposal_id = ?
        """, (str(incident_id), str(proposal_id))).fetchone()
        return Proposal.model_validate_json(row[0]) if row else None

    def approve(
        self, incident_id: UUID, proposal_id: UUID, reviewer: str, base_sha: str, diff_sha256: str,
    ) -> Proposal:
        with self.connection:
            # Serialize the read and write across API workers sharing this database.
            self.connection.execute("BEGIN IMMEDIATE")
            proposal = self.get(incident_id, proposal_id)
            if proposal is None:
                raise ReviewConflict("Proposal not found.")
            if proposal.base_sha != base_sha or proposal.diff_sha256 != diff_sha256:
                raise ReviewConflict("The reviewed revision or diff fingerprint does not match the saved proposal.")
            if proposal.status != "pending":
                return proposal

            if main_revision() != proposal.base_sha:
                proposal.status = "stale"
            else:
                expected = manifest_diff(proposal.base_sha, proposal.target)
                if expected != proposal.diff or sha256(expected.encode("utf-8")).hexdigest() != proposal.diff_sha256:
                    raise ReviewConflict("Saved diff failed replica-only revalidation. Regenerate the proposal.")
                proposal.status = "approved"
                proposal.approval = ChangeApproval(
                    approved_by=reviewer,
                    approved_at=datetime.now(timezone.utc),
                    base_sha=proposal.base_sha,
                    diff_sha256=proposal.diff_sha256,
                )
            self.connection.execute(
                "UPDATE infrastructure_proposals SET payload = ? WHERE proposal_id = ?",
                (proposal.model_dump_json(), str(proposal.proposal_id)),
            )
            return proposal


    def record_publication(
        self, incident_id: UUID, proposal_id: UUID, publication: DraftPublication, *, pending_draft: bool = False,
    ) -> Proposal:
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            proposal = self.get(incident_id, proposal_id)
            if proposal is None or not (
                (proposal.status == "approved" and proposal.approval is not None)
                or (pending_draft and proposal.status == "pending")
            ):
                raise ReviewConflict("Proposal approval is unavailable.")
            if proposal.publication is not None:
                if proposal.publication != publication:
                    raise ReviewConflict("The recorded draft differs from the GitHub draft.")
                return proposal
            proposal.publication = publication
            self.connection.execute(
                "UPDATE infrastructure_proposals SET payload = ? WHERE proposal_id = ?",
                (proposal.model_dump_json(), str(proposal.proposal_id)),
            )
            return proposal
