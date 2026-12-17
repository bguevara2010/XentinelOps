"""Evaluate the incident API against versioned local fixtures."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.fixtures.incident_mocks import REPORT, TEXT_ONLY, a2a_stream, a2a_tool_parts, bedrock_result, mcp_result
from xentinelops_incidents import app
from xentinelops_llm import MockProvider, ProviderError

CASES = Path(__file__).resolve().parents[1] / "tests/fixtures/incident-evaluation-v1.json"


@contextmanager
def simulated_case(case: dict, directory: Path, *, environment: dict | None = None):
    """Configure the dependencies shared by API and browser verification."""
    fixture = case["fixture"]
    parts = {
        "healthy": a2a_tool_parts(1),
        "unavailable": a2a_tool_parts(0),
        "text_only": TEXT_ONLY,
    }
    fallback = fixture in {"fallback", "mcp_timeout", "summary_error"}
    if fixture not in {*parts, "simulated"} and not fallback:
        raise ValueError(f"Unknown evaluation fixture: {fixture}")

    def a2a_response(request, timeout):
        if fallback:
            raise TimeoutError
        if fixture == "simulated":
            raise AssertionError("Simulated evidence unexpectedly called A2A")
        return a2a_stream(request, parts[fixture])

    with patch.dict("os.environ", {
        "XENTINELOPS_CHECKPOINT_DB": str(directory / "incidents.sqlite3"),
        "XENTINELOPS_EVIDENCE_MODE": "simulated" if fixture == "simulated" else "a2a",
        "XENTINELOPS_ENABLE_FALLBACK": "true" if fallback else "false",
        "XENTINELOPS_BEDROCK_MODEL_ID": "test-model",
        "XENTINELOPS_FALLBACK_MAX_OUTPUT_TOKENS": "19",
        "XENTINELOPS_INCIDENT_OUTPUT_TOKEN_BUDGET": str(case["output_token_budget"]),
        **(environment or {}),
    }, clear=True), patch("xentinelops_a2a.urlopen", side_effect=a2a_response), patch(
        "xentinelops_fallback.call_deployment_health", return_value=mcp_result(),
        side_effect=TimeoutError if fixture == "mcp_timeout" else None,
    ) as mcp, patch("xentinelops_fallback.BedrockProvider") as bedrock_factory, patch.object(
        MockProvider, "chat", autospec=True, side_effect=MockProvider.chat,
    ) as mock:
        bedrock = bedrock_factory.return_value
        bedrock.chat.return_value = bedrock_result()
        if fixture == "summary_error":
            bedrock.chat.side_effect = ProviderError("simulated provider failure")
        yield bedrock, mock, mcp


def evaluate(case: dict) -> dict:
    with TemporaryDirectory(prefix="xentinelops-evaluation-") as directory, simulated_case(
        case, Path(directory),
    ) as (bedrock, mock, mcp), TestClient(app) as api:
        started = perf_counter()
        response = api.post("/incidents", json={"report": REPORT})
        api_latency_ms = round((perf_counter() - started) * 1000, 2)
        if response.status_code != 201:
            return {
                "id": case["id"], "passed": False,
                "differences": {"http_status": {"expected": 201, "observed": response.status_code}},
            }
        incident = response.json()
        saved = api.get(f"/incidents/{incident['incident_id']}")
        diagnosis = incident["diagnosis"] or {}
        summary = incident.get("fallback_summary", {})
        usage = incident["model_usage"]
        observed = {
            "status": incident["status"],
            "finding": diagnosis.get("finding"),
            "diagnosis_source": diagnosis.get("source"),
            "diagnosis_model": diagnosis.get("model"),
            "evidence": [
                {
                    "source": item.get("source", item.get("fixture")),
                    "verified": item.get("verified", False),
                    "simulated": item["simulated"],
                    "reason": item.get("reason"),
                    "available_replicas": item.get("available_replicas"),
                }
                for item in incident["evidence"]
            ],
            "fallback_status": summary.get("status"),
            "fallback_error": summary.get("error"),
            "fallback_usage": {key: summary.get(key) for key in ("input_tokens", "output_tokens")} if summary else None,
            "get_matches_post": saved.status_code == 200 and saved.json() == incident,
            "diagnosis_matches_verified_evidence": (
                diagnosis.get("observed") in [item for item in incident["evidence"] if item.get("verified")]
                if diagnosis.get("source") else None
            ),
            "measured_total_tokens": usage["measured_total_tokens"],
            "calls_usage": [
                {key: call[key] for key in ("outcome", "input_tokens", "output_tokens", "reserved_output_tokens")}
                for call in usage["calls"]
            ],
            "provider_calls": {"bedrock": bedrock.chat.call_count, "mock": mock.call_count},
            "mcp_calls": mcp.await_count,
        }
        expected = case["expected"]
        differences = {
            key: {"expected": expected.get(key), "observed": observed.get(key)}
            for key in sorted(expected.keys() | observed.keys())
            if key not in expected or key not in observed or expected[key] != observed[key]
        }
        return {
            "id": case["id"], "passed": not differences, "observed": observed,
            "differences": differences,
            "measurements": {
                "simulated_dependencies": True, "api_latency_ms": api_latency_ms,
                "provider_calls": [
                    {key: call[key] for key in ("provider", "model", "input_tokens", "output_tokens", "latency_ms")}
                    for call in usage["calls"]
                ],
            },
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=CASES, help="Versioned case JSON to evaluate")
    args = parser.parse_args()
    try:
        dataset = json.loads(args.cases.read_text())
        if dataset["version"] != 1 or not dataset["cases"]:
            raise ValueError("Expected a non-empty version 1 case set")
        results = []
        for case in dataset["cases"]:
            try:
                results.append(evaluate(case))
            except Exception as exc:
                results.append({"id": case["id"], "passed": False, "error": str(exc)})
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    failures = sum(not result["passed"] for result in results)
    print(json.dumps({"version": dataset["version"], "passed": len(results) - failures,
                      "failed": failures, "cases": results}, indent=2))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
