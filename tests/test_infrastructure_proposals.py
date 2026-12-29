from gitops_fixture import isolated_inventory_main
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from xentinelops_incidents import app
from xentinelops_infrastructure import MANIFEST, PreviewUnavailable, ReplicaTarget, changed_manifest, git_read


class InfrastructureProposalTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(isolated_inventory_main())

    def test_preview_authorization_scope_and_restart(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            credentials = root / "credentials.json"
            credentials.write_text(json.dumps({
                name: {"role": role, "token_sha256": sha256(name.encode()).hexdigest()}
                for name, role in (("owner", "reviewer"), ("other", "reviewer"), ("reader", "viewer"))
            }))
            original = Path(MANIFEST).read_bytes()
            reviewer = {"Authorization": "Bearer owner"}
            with patch.dict("os.environ", {
                "XENTINELOPS_CHECKPOINT_DB": str(root / "incidents.sqlite3"),
                "XENTINELOPS_APPROVAL_CREDENTIALS_FILE": str(credentials),
                "XENTINELOPS_EVIDENCE_MODE": "simulated",
                "XENTINELOPS_ENABLE_KNOWLEDGE": "false",
                "XENTINELOPS_SLACK_CHANNEL_ID": "",
            }):
                with TestClient(app) as api:
                    incident = api.post("/incidents", json={"report": "orders devuelve HTTP 502"}).json()
                    path = f"/console/incidents/{incident['incident_id']}/infrastructure-proposals"
                    body = {"request": "quiero dos réplicas de inventory"}
                    self.assertEqual(api.post(path, json=body).status_code, 401)
                    self.assertEqual(api.post(path, headers={"Authorization": "Bearer reader"}, json=body).status_code, 403)
                    for request in ("quiero dos réplicas de orders", "scale inventory"):
                        with patch("xentinelops_incidents.build_proposal") as build:
                            rejected = api.post(path, headers=reviewer, json={"request": request})
                            self.assertEqual(rejected.status_code, 422)
                            build.assert_not_called()
                    response = api.post(path, headers=reviewer, json=body)
                    self.assertEqual(response.status_code, 201, response.text)
                    result = response.json()
                    self.assertEqual(result["requested_by"], "owner")
                    self.assertEqual(result["target"], {
                        "kind": "Deployment", "namespace": "xentinelops-demo", "name": "inventory", "replicas": 2,
                    })
                    self.assertEqual(result["base_sha"], git_read("rev-parse", "refs/heads/main").strip())
                    self.assertEqual(result["diff_sha256"], sha256(result["diff"].encode()).hexdigest())
                    self.assertEqual([line for line in result["diff"].splitlines()[2:] if line.startswith(("+", "-"))],
                                     ["-  replicas: 1", "+  replicas: 2"])
                    saved = f"{path}/{result['proposal_id']}"
                    approval = {"base_sha": result["base_sha"], "diff_sha256": result["diff_sha256"]}
                    second = {"Authorization": "Bearer other"}
                    self.assertEqual(api.get(saved, headers=second).json(), result)
                    self.assertEqual(api.post(saved + "/approve", headers=reviewer, json=approval).status_code, 403)
                    self.assertEqual(api.post(saved + "/approve", headers=second,
                                              json={**approval, "diff_sha256": "0" * 64}).status_code, 409)
                    self.assertEqual(api.post(saved + "/approve", headers=second,
                                              json={**approval, "base_sha": "0" * 40}).status_code, 409)
                    self.assertEqual(api.get(saved, headers=second).json()["status"], "pending")
                    with patch("xentinelops_infrastructure.manifest_diff", return_value="tampered"):
                        self.assertEqual(api.post(saved + "/approve", headers=second,
                                                  json=approval).status_code, 409)
                    second_preview = api.post(path, headers=reviewer, json=body).json()
                    stale = f"{path}/{second_preview['proposal_id']}"
                    with patch("xentinelops_infrastructure.main_revision", return_value="f" * 40):
                        self.assertEqual(api.post(stale + "/approve", headers=second,
                                                  json=approval).status_code, 409)
                    self.assertEqual(api.get(stale, headers=second).json()["status"], "stale")
                    approved = api.post(saved + "/approve", headers=second, json=approval)
                    self.assertEqual(approved.status_code, 200, approved.text)
                    self.assertEqual(approved.json()["approval"]["approved_by"], "other")
                with TestClient(app) as restarted:
                    self.assertEqual(restarted.get(saved, headers=reviewer).json(), approved.json())
                    self.assertEqual(restarted.post(saved + "/approve", headers=second,
                                                    json=approval).json(), approved.json())
                    self.assertIsNone(restarted.get(stale, headers=second).json()["approval"])
            self.assertEqual(Path(MANIFEST).read_bytes(), original)

    def test_manifest_validation_rejects_missing_wrong_and_duplicate_targets(self):
        original = git_read("show", f"HEAD:{MANIFEST}")
        for invalid in (
            original.replace("namespace: xentinelops-demo", "namespace: other"),
            original.replace("  replicas: 1", "  replicas: 1\n  replicas: 1"),
            original.replace("  replicas: 1", "  replicas: 2"),
            original + "\n---\n" + original,
            original.replace("spec:\n", "spec: &shared\n", 1).replace(
                "\n---\n", "\nextra: *shared\n---\n", 1,
            ),
        ):
            with self.assertRaises(PreviewUnavailable):
                changed_manifest(invalid, ReplicaTarget())
