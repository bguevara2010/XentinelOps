"""Publish one approved proposal to the fixed repository without updating a ref."""

from hashlib import sha1, sha256
from pathlib import Path
import re


import httpx
from httpx import Client

from xentinelops_github import REPOSITORY
from xentinelops_infrastructure import (
    MANIFEST, DraftPublication, Proposal, ReviewConflict, approved_content, manifest_preview,
)

API = f"https://api.github.com/repos/{REPOSITORY}"
OWNER = REPOSITORY.split("/")[0]
TITLE = "Set inventory to two replicas"


class PublicationUnavailable(RuntimeError):
    """GitHub or the dedicated publication credential is unavailable."""


def object_sha(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("Invalid GitHub object SHA")
    return value


class GitHubPublisher:
    def __init__(self, token_file: Path) -> None:
        self.token_file = token_file

    def publish(self, proposal: Proposal, *, pending_draft: bool = False) -> DraftPublication:
        if pending_draft and proposal.status == "pending" and proposal.approval is None:
            content, diff = manifest_preview(proposal.base_sha, proposal.target)
            if diff != proposal.diff or sha256(diff.encode()).hexdigest() != proposal.diff_sha256:
                raise ReviewConflict("The saved preview does not match the reconstructed change.")
        else:
            content = approved_content(proposal)
        try:
            token = self.token_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            raise PublicationUnavailable("The GitHub publication token file could not be read.") from None
        if not token or any(character.isspace() for character in token):
            raise PublicationUnavailable("The GitHub publication token file is empty or malformed.")
        try:
            with Client(
                base_url=API + "/", timeout=10, follow_redirects=False, trust_env=False,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "XentinelOps-GitOps",
                },
            ) as http:
                return DraftWriter(http).publish(proposal, content)
        except ReviewConflict:
            raise
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            detail = {
                401: "Check whether the token expired or was revoked.",
                403: "Check repository write permissions, organization approval, or GitHub rate limits.",
                404: "Check whether the token can access the configured repository.",
                422: "GitHub rejected the draft request. Check GitHub for an existing branch or pull request before retrying.",
            }.get(status, "Check GitHub availability and retry the same proposal to reconcile.")
            operation = f"{exc.request.method} {exc.request.url.path.rsplit('/repos/', 1)[-1]}"
            raise PublicationUnavailable(f"GitHub returned HTTP {status} during {operation}. {detail}") from None
        except httpx.RequestError:
            raise PublicationUnavailable(
                "Could not reach GitHub or confirm its response. Retry the same proposal to reconcile."
            ) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise PublicationUnavailable(
                "GitHub returned an unexpected response. Retry the same proposal to reconcile."
            ) from None


class DraftWriter:
    def __init__(self, http: httpx.Client) -> None:
        self.http = http

    def get(self, path: str, *, optional: bool = False, params: dict | None = None):
        response = self.http.get(path, params=params)
        if optional and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    def post(self, path: str, body: dict) -> dict:
        response = self.http.post(path, json=body)
        response.raise_for_status()
        return response.json()

    def ref(self, branch: str, *, optional: bool = False) -> str | None:
        ref = self.get(f"git/ref/heads/{branch}", optional=optional)
        if ref is None:
            return None
        if ref["ref"] != f"refs/heads/{branch}" or ref["object"]["type"] != "commit":
            raise ValueError("Unexpected GitHub ref")
        return object_sha(ref["object"]["sha"])

    def require_base(self, sha: str) -> None:
        if self.ref("main") != sha:
            raise ReviewConflict("GitHub main has advanced. Regenerate and approve a new proposal.")

    def tree_entries(self, sha: str) -> dict:
        tree = self.get(f"git/trees/{object_sha(sha)}")
        if tree["truncated"] is not False:
            raise ValueError("Incomplete GitHub tree")
        return {item["path"]: (item["mode"], item["type"], object_sha(item["sha"]))
                for item in tree["tree"]}

    def manifest_mode(self, tree: str) -> str:
        for part in MANIFEST.split("/")[:-1]:
            _, kind, tree = self.tree_entries(tree)[part]
            if kind != "tree":
                raise ReviewConflict("The approved manifest path is not a regular file.")
        mode, kind, _ = self.tree_entries(tree)[MANIFEST.split("/")[-1]]
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ReviewConflict("The approved manifest path is not a regular file.")
        return mode

    def verify_branch(self, head: str, base: str, base_tree: str, content: str) -> None:
        commit = self.get(f"git/commits/{head}")
        if [parent["sha"] for parent in commit["parents"]] != [base]:
            raise ReviewConflict("The publication branch has an unexpected parent.")
        head_tree = object_sha(commit["tree"]["sha"])
        parts = MANIFEST.split("/")
        for part in parts[:-1]:
            before, after = self.tree_entries(base_tree), self.tree_entries(head_tree)
            base_mode, base_type, base_tree = before.pop(part)
            head_mode, head_type, head_tree = after.pop(part)
            if before != after or base_mode != head_mode or base_type != "tree" or head_type != "tree":
                raise ReviewConflict("The publication branch modifies paths outside the approved manifest.")
        before, after = self.tree_entries(base_tree), self.tree_entries(head_tree)
        mode, kind, _ = before[parts[-1]]
        blob = content.encode("utf-8")
        expected_blob = sha1(f"blob {len(blob)}\0".encode("ascii") + blob, usedforsecurity=False).hexdigest()
        before[parts[-1]] = (mode, kind, expected_blob)
        if before != after:
            raise ReviewConflict("The publication branch does not match the approved manifest.")

    def pull_requests(self, branch: str) -> list:
        pulls = self.get("pulls", params={"head": f"{OWNER}:{branch}", "state": "all", "per_page": "100"})
        if not isinstance(pulls, list):
            raise ValueError("Unexpected pull request list")
        if len(pulls) > 1:
            raise ReviewConflict("Multiple pull requests use the publication branch.")
        return pulls

    def publish(self, proposal: Proposal, content: str) -> DraftPublication:
        base = object_sha(proposal.base_sha)
        branch = f"xentinelops/proposal-{proposal.proposal_id}"
        self.require_base(base)
        base_tree = object_sha(self.get(f"git/commits/{base}")["tree"]["sha"])
        head = self.ref(branch, optional=True)
        if head is None:
            if proposal.publication or self.pull_requests(branch):
                raise ReviewConflict("A pull request exists but its publication branch is missing.")
            mode = self.manifest_mode(base_tree)
            tree = self.post("git/trees", {"base_tree": base_tree, "tree": [
                {"path": MANIFEST, "mode": mode, "type": "blob", "content": content},
            ]})
            commit = self.post("git/commits", {
                "message": TITLE, "tree": object_sha(tree["sha"]), "parents": [base],
            })
            head = object_sha(commit["sha"])
            self.verify_branch(head, base, base_tree, content)
            self.require_base(base)
            self.post("git/refs", {"ref": f"refs/heads/{branch}", "sha": head})
        else:
            self.verify_branch(head, base, base_tree, content)

        pulls = self.pull_requests(branch)
        self.require_base(base)
        if self.ref(branch) != head:
            raise ReviewConflict("The publication branch changed during verification.")
        if pulls:
            pull = pulls[0]
        else:
            if proposal.publication:
                raise ReviewConflict("The recorded draft pull request is missing.")
            pull = self.post("pulls", {
                "title": TITLE, "head": branch, "base": "main", "draft": True,
                "body": (
                    f"XentinelOps proposal: {proposal.proposal_id}\n\n"
                    f"Review status: {proposal.status}\n\n"
                    f"Base SHA: `{base}`\n\nDiff SHA-256: `{proposal.diff_sha256}`"
                ),
            })
        number = pull["number"]
        if type(number) is not int or number <= 0:
            raise ValueError("Invalid pull request number")
        url = f"https://github.com/{REPOSITORY}/pull/{number}"
        if (pull["state"] != "open" or pull["draft"] is not True or pull["html_url"] != url
                or pull["head"]["ref"] != branch or pull["head"]["sha"] != head
                or pull["head"]["repo"]["full_name"] != REPOSITORY
                or pull["base"]["repo"]["full_name"] != REPOSITORY or pull["base"]["ref"] != "main"
                or pull["base"]["sha"] != base):
            raise ReviewConflict("The GitHub pull request does not match the approved draft.")
        return DraftPublication(number=number, url=url, branch=branch, head_sha=head)
