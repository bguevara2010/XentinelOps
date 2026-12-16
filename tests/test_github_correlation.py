from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from xentinelops_incidents import app


class GitHubCorrelationTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {
            "XENTINELOPS_CHECKPOINT_DB": str(Path(directory) / "incidents.sqlite3"),
            "XENTINELOPS_EVIDENCE_MODE": "simulated",
            "XENTINELOPS_SLACK_CHANNEL_ID": "",
            "XENTINELOPS_ENABLE_GITHUB": "true",
            "XENTINELOPS_GITHUB_WINDOW_HOURS": "24",
            "XENTINELOPS_GITHUB_TIMEOUT": "2",
        }))
        self.fixture = json.loads(
            (Path(__file__).parent / "fixtures/alertmanager-inventory-firing.json").read_text()
        )
        self.http = self.enterContext(patch("xentinelops_github.urlopen"))

    def submit(self):
        with TestClient(app) as api:
            result = api.post("/webhooks/alertmanager", json=self.fixture)
            self.assertEqual(result.status_code, 200, result.text)
            path = "/incidents/" + result.json()["alerts"][0]["incident_id"]
            state = api.get(path).json()
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["diagnosis"]["model"], "mock")
        with TestClient(app) as restarted:
            self.assertEqual(restarted.post("/webhooks/alertmanager", json=self.fixture).json(), result.json())
            self.assertEqual(restarted.get(path).json(), state)
        self.http.assert_called_once()
        return state["github_correlation"]

    def test_window_and_five_most_recent(self):
        def commit(index, date):
            return {"sha": f"{index:040x}", "commit": {
                "committer": {"date": date},
                "message": f"Change {index}\n\nDetails",
            }}

        inside = [commit(n, f"2026-12-15T{n:02d}:00:00Z") for n in range(1, 8)]
        outside = [commit(20, "2026-12-14T22:10:00Z"), commit(21, "2026-12-15T22:10:01Z")]
        self.http.return_value = BytesIO(json.dumps(outside + inside).encode())
        result = self.submit()
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["window_start"], "2026-12-14T22:10:00.123456789Z")
        self.assertEqual(result["window_end"], "2026-12-15T22:10:00.123456789Z")
        self.assertEqual([change["title"] for change in result["changes"]],
                         ["Change 7", "Change 6", "Change 5", "Change 4", "Change 3"])
        first = result["changes"][0]
        self.assertEqual(first["url"], "https://github.com/bguevara2010/XentinelOps/commit/" + first["sha"])
        request, = self.http.call_args.args
        url = urlsplit(request.full_url)
        self.assertEqual(url.netloc, "api.github.com")
        self.assertEqual(url.path, "/repos/bguevara2010/XentinelOps/commits")
        self.assertEqual(parse_qs(url.query)["sha"], ["main"])
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(self.http.call_args.kwargs["timeout"], 2)

    def test_no_changes(self):
        self.http.return_value = BytesIO(b"[]")
        result = self.submit()
        self.assertEqual((result["status"], result["changes"], result["error"]), ("no_changes", [], None))

    def test_api_error(self):
        self.http.side_effect = HTTPError("https://api.github.com/", 503, "unavailable", {}, None)
        result = self.submit()
        self.assertEqual((result["status"], result["changes"], result["error"]),
                         ("error", [], "github_http_503"))
