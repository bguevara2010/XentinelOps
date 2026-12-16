"""Local Slack Socket Mode listener for incident reports."""

from http.client import HTTPException
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import UUID

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler


def register_command(app: App, api_url: str) -> None:
    @app.command("/xentinelops")
    def handle_xentinelops(ack, respond, command):
        ack()
        report = command.get("text", "").strip()
        if not report:
            respond(text="Usage: /xentinelops <incident report>", response_type="ephemeral")
            return

        request = Request(
            f"{api_url.rstrip('/')}/incidents",
            data=json.dumps({"report": report}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
            incident_id = UUID(result["incident_id"])
            status = result["status"]
            if not isinstance(status, str) or not status.isascii() or not status.isidentifier():
                raise ValueError("invalid incident status")
        except HTTPError as exc:
            exc.close()
            respond(text="Could not create the incident. Check the incident API.", response_type="ephemeral")
            return
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
            respond(text="Could not confirm the incident. Check the incident API.", response_type="ephemeral")
            return

        respond(text=f"Incident {incident_id} · Status {status}", response_type="ephemeral")


def main() -> None:
    required = ("SLACK_APP_TOKEN", "SLACK_BOT_TOKEN", "XENTINELOPS_API_URL")
    values = {key: os.environ.get(key, "").strip() for key in required}
    missing = [key for key in required if not values[key]]
    if missing:
        raise SystemExit(f"Missing environment variables: {', '.join(missing)}")
    api_url = values["XENTINELOPS_API_URL"]
    parsed = urlsplit(api_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.query or parsed.fragment:
        raise SystemExit("XENTINELOPS_API_URL must be an HTTP(S) API base URL.")
    app = App(
        token=values["SLACK_BOT_TOKEN"],
        process_before_response=False,
        request_verification_enabled=False,
    )
    register_command(app, api_url)
    SocketModeHandler(app, values["SLACK_APP_TOKEN"]).start()


if __name__ == "__main__":
    main()
