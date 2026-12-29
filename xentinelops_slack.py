"""Local Slack Socket Mode listener for incident reports."""

from http.client import HTTPException
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import NAMESPACE_URL, UUID, uuid5

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler


def deployment_summary(result: dict) -> str | None:
    diagnosis = result.get("diagnosis") or {}
    observation = diagnosis.get("observed") or {}
    if observation.get("verified") is not True:
        return None
    desired = observation["desired_replicas"]
    ready = observation["ready_replicas"]
    available = observation["available_replicas"]
    conclusion = (
        "No replicas were available at the time of the check." if available == 0 else
        "Availability was below the desired replica count." if available < desired else
        "The deployment had the desired number of available replicas."
    )
    message = (
        f"*Finding:* {conclusion}\n"
        f"`{observation['namespace']}/{observation['deployment']}`: "
        f"{desired} desired, {ready} ready, {available} available.\n"
        f"Source: {observation['source']}. This check did not verify the cause of the reported symptom."
    )
    return message


def register_command(app: App, api_url: str) -> None:
    @app.command("/xentinelops")
    def handle_xentinelops(ack, respond, command):
        ack()
        report = command.get("text", "").strip()
        if not report:
            respond(text="Usage: /xentinelops <incident report>", response_type="ephemeral")
            return

        action, _, arguments = report.partition(" ")
        path = "/incidents"
        payload = {"report": report}
        trigger_id = command.get("trigger_id")
        submitted_id = uuid5(NAMESPACE_URL, f"xentinelops:slack:{trigger_id}") if trigger_id else None
        if submitted_id:
            payload["incident_id"] = str(submitted_id)
        if action.lower() in {"context", "status", "guidance"}:
            raw_id, _, context = arguments.strip().partition(" ")
            try:
                target = UUID(raw_id)
            except ValueError:
                respond(text=f"Usage: /xentinelops {action.lower()} <incident ID>"
                             + (" <service and time window>" if action.lower() == "context" else ""),
                        response_type="ephemeral")
                return
            path += f"/{target}"
            payload = None
            if action.lower() == "guidance":
                path += "/guidance"
                payload = {}
            if action.lower() == "context":
                if not context.strip():
                    respond(text=f"Usage: /xentinelops context {target} <service and time window>", response_type="ephemeral")
                    return
                path += "/context"
                payload = {"context": context.strip()}
        progress = {
            "context": "Context received. I’m continuing the investigation…",
            "guidance": "I’m preparing investigation suggestions…",
            "status": "I’m checking the incident status…",
        }.get(action.lower(), "Report received. I’m starting the investigation…")
        respond(text=progress, response_type="ephemeral")

        request = Request(
            f"{api_url.rstrip('/')}{path}",
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST" if payload is not None else "GET",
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
            if action.lower() == "context" and exc.code == 409:
                respond(text=f"This incident no longer needs context. Use `/xentinelops status {target}`.",
                        response_type="ephemeral")
            else:
                respond(text="Could not create the incident. Check the incident API.", response_type="ephemeral")
            return
        except TimeoutError:
            if action.lower() in {"context", "status", "guidance"} or submitted_id:
                pending_id = target if action.lower() in {"context", "status", "guidance"} else submitted_id
                respond(text=(
                    f"The API has not confirmed the result for incident `{pending_id}`. "
                    f"Check `/xentinelops status {pending_id}` shortly before creating another incident."
                ), response_type="ephemeral")
                return
            respond(text="Could not confirm the incident. Check the incident API.", response_type="ephemeral")
            return
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
            respond(text="Could not confirm the incident. Check the incident API.", response_type="ephemeral")
            return

        message = f"Incident {incident_id} · Status {status}"
        if result.get("guidance"):
            guidance = result["guidance"]
            message += f"\nInvestigation suggestions: {guidance['answer']}"
            if guidance.get("source"):
                message += f"\nSource: {guidance['source']}"
        elif status == "needs_context":
            prompt = result.get("context_prompt") or "Which service should I investigate: orders or inventory?"
            missing_window = "time window" in prompt or "ventana" in prompt
            if prompt.startswith("¿"):
                prompt = ("What time window should I investigate?" if missing_window
                          else "Which service should I investigate: orders or inventory?")
            example = "last 30 minutes" if missing_window else "orders"
            message += f"\n{prompt}\nReply with `/xentinelops context {incident_id} {example}`."
        elif result.get("traffic_review"):
            review = result["traffic_review"]
            message += f"\n{review['summary']}"
            if review["status"] == "unavailable":
                message += (
                    f"\nAfter checking Prometheus, retry this incident with "
                    f"`/xentinelops context {incident_id} {review['service']} last {review['window_minutes']} minutes`."
                    f"\nFor investigation suggestions, use `/xentinelops guidance {incident_id}`."
                )
        elif status == "completed":
            summary = deployment_summary(result)
            if summary:
                message += f"\n{summary}"
        elif status == "investigation_incomplete":
            message += "\nThe incident was recorded, but the evidence is insufficient to confirm a cause."
            evidence = result.get("evidence") or []
            if any(row.get("reason") == "a2a_timeout" for row in evidence):
                message += " The Kubernetes agent timed out."
            fallback = result.get("fallback_summary") or {}
            if fallback.get("error") == "mcp_timeout":
                message += " The direct MCP query also timed out."
            if fallback.get("text"):
                message += f"\n{fallback['text']}"
            else:
                message += " Check the service metrics and traces in Grafana and Jaeger."
                message += f" For investigation suggestions, use `/xentinelops guidance {incident_id}`."
        ticket_status = "closed" if result.get("closure") else "open"
        ticket_url = f"{api_url.rstrip('/')}/console?incident={incident_id}"
        message += (
            f"\n\n*Follow-up ticket:* `{incident_id}` is {ticket_status} in XentinelOps. "
            f"<{ticket_url}|View ticket in the console>."
        )
        respond(text=message, response_type="ephemeral")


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
