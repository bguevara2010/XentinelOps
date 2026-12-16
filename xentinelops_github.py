"""Read temporal commit correlations from the XentinelOps main branch."""

from datetime import datetime, timedelta
from http.client import HTTPException
import json
import re
from typing import Literal
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from typing_extensions import TypedDict

from xentinelops_alertmanager import normalize_timestamp

REPOSITORY = "bguevara2010/XentinelOps"


class GitHubChange(TypedDict):
    sha: str
    title: str
    date: str
    url: str


class GitHubCorrelation(TypedDict):
    repository: str
    branch: Literal["main"]
    window_start: str
    window_end: str
    status: Literal["found", "no_changes", "error"]
    changes: list[GitHubChange]
    error: str | None


class GitHubHistory:
    def __init__(self, window_hours: int, timeout: float) -> None:
        self.window = timedelta(hours=window_hours)
        self.timeout = timeout

    def lookup(self, starts_at: str) -> GitHubCorrelation:
        end_seconds = datetime.fromisoformat(starts_at.split(".")[0] + "Z")
        begin_seconds = end_seconds - self.window
        begin = f"{begin_seconds.replace(tzinfo=None).isoformat()}.{starts_at.split('.')[1]}"
        result: GitHubCorrelation = {
            "repository": REPOSITORY,
            "branch": "main",
            "window_start": begin,
            "window_end": starts_at,
            "status": "no_changes",
            "changes": [],
            "error": None,
        }
        query = urlencode({
            "sha": "main",
            "since": (begin_seconds - timedelta(seconds=1)).isoformat(),
            "until": (end_seconds + timedelta(seconds=1)).isoformat(),
            "per_page": 100,
        })
        request = Request(
            f"https://api.github.com/repos/{REPOSITORY}/commits?{query}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "XentinelOps"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                commits = json.load(response)
            if not isinstance(commits, list):
                raise ValueError("expected a list of commits")
            changes: dict[str, GitHubChange] = {}
            for item in commits:
                commit = item["commit"]
                date = normalize_timestamp(commit["committer"]["date"])
                if begin <= date <= starts_at:
                    sha = item["sha"]
                    if not re.fullmatch(r"[0-9a-f]{40}", sha):
                        raise ValueError("invalid commit SHA")
                    message = commit["message"]
                    title = message.partition("\n")[0].strip()
                    changes[sha] = {
                        "sha": sha, "title": title, "date": date,
                        "url": f"https://github.com/{REPOSITORY}/commit/{sha}",
                    }
            result["changes"] = sorted(changes.values(), key=lambda change: change["date"], reverse=True)[:5]
            if result["changes"]:
                result["status"] = "found"
        except HTTPError as exc:
            exc.close()
            result.update(status="error", error=f"github_http_{exc.code}")
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
            result.update(status="error", error="github_lookup_failed")
        return result
