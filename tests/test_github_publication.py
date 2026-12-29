from gitops_fixture import isolated_inventory_main
from functools import partial
from hashlib import sha1, sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from xentinelops_github_publish import API, REPOSITORY
from xentinelops_incidents import app
from xentinelops_infrastructure import git_read, MANIFEST

BASE_TREE, BEFORE_INFRA, BEFORE_DEMO = ("1" * 40, "2" * 40, "3" * 40)
AFTER_TREE, AFTER_INFRA, AFTER_DEMO, HEAD = ("4" * 40, "5" * 40, "6" * 40, "7" * 40)


def entry(path, sha, kind="tree", mode="040000"):
    return {"path": path, "sha": sha, "type": kind, "mode": mode}


class SimulatedGitHub:
    def __init__(self):
        self.base = git_read("rev-parse", "refs/heads/main").strip()
        self.main = self.base
        self.branch = None
        self.pull = None
        self.fail_after = None
        self.writes = []
        self.requests = []
        self.trees = {
            BASE_TREE: [entry("infra", BEFORE_INFRA)],
            BEFORE_INFRA: [entry("demo", BEFORE_DEMO)],
            BEFORE_DEMO: [entry("inventory.yaml", "8" * 40, "blob", "100644")],
            AFTER_TREE: [entry("infra", AFTER_INFRA)],
            AFTER_INFRA: [entry("demo", AFTER_DEMO)],
        }

    def respond(self, request):
        assert str(request.url).startswith(API + "/")
        assert request.headers["Authorization"] == "Bearer mock-github-publisher"
        path = request.url.path.removeprefix(f"/repos/{REPOSITORY}/")
        self.requests.append((request.method, path))
        if request.method == "GET":
            if path.startswith("git/ref/heads/"):
                branch = path.removeprefix("git/ref/heads/")
                sha = self.main if branch == "main" else HEAD if branch == self.branch else None
                if sha:
                    return httpx.Response(200, json={
                        "ref": f"refs/heads/{branch}", "object": {"type": "commit", "sha": sha},
                    })
                return httpx.Response(404)
            if path == f"git/commits/{self.base}":
                return httpx.Response(200, json={"tree": {"sha": BASE_TREE}})
            if path == f"git/commits/{HEAD}":
                return httpx.Response(200, json={"tree": {"sha": AFTER_TREE}, "parents": [{"sha": self.base}]})
            if path.startswith("git/trees/"):
                return httpx.Response(200, json={
                    "truncated": False, "tree": self.trees[path.split("/")[-1]],
                })
            if path == "pulls":
                if self.branch:
                    assert request.url.params["head"] == f"bguevara2010:{self.branch}"
                assert request.url.params["state"] == "all"
                return httpx.Response(200, json=[self.pull] if self.pull else [])
        else:
            self.writes.append(path)
            body = json.loads(request.content)
            if path == "git/trees":
                original = git_read("show", f"{self.base}:{MANIFEST}")
                content = original.replace("  replicas: 1\n", "  replicas: 2\n", 1)
                assert body == {"base_tree": BASE_TREE, "tree": [
                    {"path": MANIFEST, "mode": "100644", "type": "blob", "content": content},
                ]}
                blob = content.encode()
                digest = sha1(f"blob {len(blob)}\0".encode("ascii") + blob, usedforsecurity=False).hexdigest()
                self.trees[AFTER_DEMO] = [entry("inventory.yaml", digest, "blob", "100644")]
                return httpx.Response(201, json={"sha": AFTER_TREE})
            if path == "git/commits":
                assert body["parents"] == [self.base] and body["tree"] == AFTER_TREE
                return httpx.Response(201, json={"sha": HEAD})
            if path == "git/refs":
                assert self.branch is None and body["sha"] == HEAD
                self.branch = body["ref"].removeprefix("refs/heads/")
                result = {"ref": body["ref"]}
            elif path == "pulls":
                assert self.pull is None and body["draft"] is True
                assert body["head"] == self.branch and body["base"] == "main"
                self.pull = result = {
                    "draft": True, "state": "open", "number": 73,
                    "html_url": f"https://github.com/{REPOSITORY}/pull/73",
                    "head": {"ref": self.branch, "sha": HEAD, "repo": {"full_name": REPOSITORY}},
                    "base": {"ref": "main", "sha": self.base, "repo": {"full_name": REPOSITORY}},
                }
            else:
                raise AssertionError(path)
            if self.fail_after == path:
                self.fail_after = None
                raise httpx.ReadTimeout("simulated lost response", request=request)
            return httpx.Response(201, json=result)
        raise AssertionError(path)


class GitHubPublicationTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(isolated_inventory_main())
        root = Path(self.enterContext(TemporaryDirectory()))
        auth = root / "auth.json"
        auth.write_text(json.dumps({
            name: {"role": "reviewer", "token_sha256": sha256(name.encode()).hexdigest()}
            for name in ("requester", "approver")
        }))
        token = root / "publisher.token"
        token.write_text("mock-github-publisher\n")
        self.enterContext(patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(root / "incidents.sqlite3"),
            "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(auth),
            "XENTINELOPS_GITHUB_PUBLISH_TOKEN_FILE": str(token),
            "XENTINELOPS_EVIDENCE_MODE": "simulated",
            "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
            "XENTINELOPS_SLACK_CHANNEL_ID": "",
        }))
        self.github = SimulatedGitHub()
        self.enterContext(patch(
            "xentinelops_github_publish.Client",
            partial(httpx.Client, transport=httpx.MockTransport(self.github.respond)),
        ))
        self.requester = {"Authorization": "Bearer requester"}
        self.approver = {"Authorization": "Bearer approver"}

    def proposal(self, api, *, approve=True):
        incident = api.post("/incidents", json={"report": "orders devuelve HTTP 502"}).json()
        path = f"/console/incidents/{incident['incident_id']}/infrastructure-proposals"
        proposal = api.post(path, headers=self.requester, json={
            "request": "quiero dos réplicas de inventory",
        }).json()
        path += f"/{proposal['proposal_id']}"
        if approve:
            response = api.post(path + "/approve", headers=self.approver, json={
                key: proposal[key] for key in ("base_sha", "diff_sha256")
            })
            self.assertEqual(response.status_code, 200, response.text)
        return path, proposal["proposal_id"]

    def test_publish_and_recover_from_sqlite(self):
        with TestClient(app) as api:
            path, proposal_id = self.proposal(api)
            self.assertEqual(api.post(path + "/publish", headers=self.requester).status_code, 403)
            self.assertEqual(self.github.requests, [])
            response = api.post(path + "/publish", headers=self.approver)
            self.assertEqual(response.status_code, 200, response.text)
            published = response.json()
            self.assertEqual(published["publication"], {
                "number": 73, "url": f"https://github.com/{REPOSITORY}/pull/73",
                "branch": f"xentinelops/proposal-{proposal_id}", "head_sha": HEAD,
            })
        with TestClient(app) as api:
            self.assertEqual(api.get(path, headers=self.approver).json(), published)
            self.assertEqual(api.post(path + "/publish", headers=self.approver).json(), published)
        self.assertEqual(self.github.writes, ["git/trees", "git/commits", "git/refs", "pulls"])

    def test_reconcile_after_remote_write_and_lost_response(self):
        for phase in ("git/refs", "pulls"):
            with self.subTest(phase=phase):
                self.github.__init__()
                self.github.fail_after = phase
                with TestClient(app) as api:
                    path, _ = self.proposal(api)
                    self.assertEqual(api.post(path + "/publish", headers=self.approver).status_code, 502)
                    self.assertIsNone(api.get(path, headers=self.approver).json()["publication"])
                with TestClient(app) as api:
                    response = api.post(path + "/publish", headers=self.approver)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["publication"]["number"], 73)
                self.assertEqual(self.github.writes, ["git/trees", "git/commits", "git/refs", "pulls"])

    def test_stale_main_and_unapproved_proposal_do_not_write(self):
        with TestClient(app) as api:
            pending, _ = self.proposal(api, approve=False)
            self.assertEqual(api.post(pending + "/publish", headers=self.approver).status_code, 409)
            self.assertEqual(self.github.requests, [])
            path, _ = self.proposal(api)
            self.github.main = "a" * 40
            self.assertEqual(api.post(path + "/publish", headers=self.approver).status_code, 409)
            self.assertEqual(self.github.requests, [("GET", "git/ref/heads/main")])
            self.assertEqual(self.github.writes, [])

    def test_conflicting_branch_or_pr_cannot_be_reused(self):
        self.github.fail_after = "pulls"
        with TestClient(app) as api:
            path, _ = self.proposal(api)
            self.assertEqual(api.post(path + "/publish", headers=self.approver).status_code, 502)
            self.github.pull["head"]["sha"] = "a" * 40
            self.assertEqual(api.post(path + "/publish", headers=self.approver).status_code, 409)
            self.github.pull["head"]["sha"] = HEAD
            self.github.trees[AFTER_TREE].append(entry("unexpected", "b" * 40))
            self.assertEqual(api.post(path + "/publish", headers=self.approver).status_code, 409)
            self.assertIsNone(api.get(path, headers=self.approver).json()["publication"])
        self.assertEqual(self.github.writes, ["git/trees", "git/commits", "git/refs", "pulls"])
