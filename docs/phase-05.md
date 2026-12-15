# Phase 05 local incident orchestration

The FastAPI API runs a LangGraph workflow with three nodes. Triage selects the first mention of `orders` or `inventory` in the report, or `unknown` if neither appears. Evidence collection loads a fixture and marks it with `simulated: true`. Diagnosis calls the existing `MockProvider` and records its model and deterministic `READY` reply alongside a fixture-based summary. The workflow uses local fixtures exclusively.

| Endpoint | Behavior |
| --- | --- |
| `POST /incidents` | Creates an incident and follows the triage and evidence routes. Set `pause_before_diagnosis: true` to pause before a simulated or verified diagnosis. |
| `GET /incidents/{incident_id}` | Returns the saved state and the names of any pending nodes. Unknown IDs return HTTP 404. |
| `POST /incidents/{incident_id}/resume` | Resumes a pending incident from its checkpoint. A completed incident returns its saved result. |

The incident UUID is the LangGraph `thread_id`. The API saves checkpoints synchronously in `.xentinelops/incidents.sqlite3` by default. Git ignores the directory, including SQLite sidecar files. Set `XENTINELOPS_CHECKPOINT_DB` to reuse a different database across restarts. Run this local API with one Uvicorn process and one worker. An in-process lock serializes graph invocations and checkpoint reads.

## Reproduce persistence and resumption

Run from the repository root with `curl` and `jq` available.

```bash
.venv/bin/python -m pip install -r requirements-orchestration.txt
export XENTINELOPS_CHECKPOINT_DB="$PWD/.xentinelops/incidents.sqlite3"

start_api() {
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18085 &
  api_pid=$!
  until curl -fsS http://127.0.0.1:18085/openapi.json >/dev/null 2>&1; do
    kill -0 "$api_pid" || return 1
    sleep 1
  done
}
start_api
base=http://127.0.0.1:18085

completed=$(curl -fsS "$base/incidents" -H 'Content-Type: application/json' \\
  -d '{"report":"orders devuelve HTTP 502"}')
paused=$(curl -fsS "$base/incidents" -H 'Content-Type: application/json' \\
  -d '{"report":"inventory sin réplicas","pause_before_diagnosis":true}')
completed_id=$(jq -er .incident_id <<< "$completed")
paused_id=$(jq -er .incident_id <<< "$paused")

jq -e '.status == "completed" and .diagnosis.model == "mock" and .evidence[0].simulated' <<< "$completed"
jq -e '.status == "awaiting_diagnosis" and .pending_nodes == ["diagnosis"] and .diagnosis == null' <<< "$paused"

# Stop the API process started above and reopen the same SQLite file.
kill -KILL "$api_pid"
wait "$api_pid" 2>/dev/null || true
start_api
test "$(curl -fsS "$base/incidents/$completed_id" | jq -cS .)" = "$(jq -cS . <<< "$completed")"
test "$(curl -fsS "$base/incidents/$paused_id" | jq -cS .)" = "$(jq -cS . <<< "$paused")"
curl -fsS -X POST "$base/incidents/$paused_id/resume" |
  jq -e '.status == "completed" and .pending_nodes == [] and .diagnosis.model == "mock"'
curl -fsS "$base/incidents/$paused_id" | jq .
kill "$api_pid"
wait "$api_pid" 2>/dev/null || true
```

## Observed results

On December 14, 2026 UTC, the integration test ran two separate Uvicorn processes against the same SQLite file. The first submitted both incidents and was stopped with SIGKILL after their checkpoints were written. The second process recovered both saved responses exactly.

| Check | Result |
| --- | --- |
| Completed incident after restart | HTTP 200. The report, simulated evidence, `mock` diagnosis, and `completed` state matched the response before restart. |
| Paused incident after restart | HTTP 200. The saved evidence was present, diagnosis was empty, and only the diagnosis node was pending. |
| Resume | HTTP 200. Diagnosis completed on the same incident ID. SQLite showed that the new checkpoint's direct parent was the checkpoint saved before restart. A repeated resume returned the same completed result. |

`make check` passed. The API test made no calls to kagent or AWS.

## Optional live A2A evidence

The API defaults to simulated evidence and can run without Kind. In A2A mode, triage still ends unidentified reports at `needs_context`. For an orders report mentioning HTTP 502, the evidence collector queries `inventory` in `xentinelops-demo` because it is the orders dependency being checked. The incident's affected service remains `orders`.

Start Ollama on the Kind bridge and forward the kagent controller as described in the [Phase 04 agent smoke test](phase-04.md#agent-to-mcp-smoke-test). Then start the API with A2A evidence enabled.

```bash
export XENTINELOPS_EVIDENCE_MODE=a2a
export XENTINELOPS_A2A_URL=http://127.0.0.1:18083/api/a2a/kagent/deployment-health-investigator/
export XENTINELOPS_A2A_TIMEOUT=120
.venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18085
```

The URL and 120-second socket timeout shown above are the defaults in A2A mode. In a second terminal, submit the report and retrieve the saved result.

```bash
incident=$(curl -fsS http://127.0.0.1:18085/incidents \\
  -H 'Content-Type: application/json' -d '{"report":"orders devuelve HTTP 502"}')
id=$(jq -er .incident_id <<< "$incident")
curl -fsS "http://127.0.0.1:18085/incidents/$id" | jq .
```

The collector requires an A2A `function_call` for `get_deployment_health` with the expected namespace and Deployment and a subsequent `function_response` for the same task and invocation ID. The structured response must identify the same target and contain three nonnegative integer replica counts. The API saves verified counts with both IDs, or an unverified record with a reason such as `missing_expected_tool_call`, `missing_tool_result`, `invalid_tool_result`, or `a2a_timeout`. Agent text is excluded from incident evidence and diagnosis.

After collection, `route_after_evidence` selects a terminal branch.

| Evidence | Next node | Saved outcome |
| --- | --- | --- |
| Simulated fixture | `diagnosis` | `completed` with the existing MockProvider diagnosis. |
| Verified A2A response | `diagnose_verified` | `completed` with a deterministic finding, invocation ID, and observed Deployment counts. |
| Missing or unverified evidence | `investigation_incomplete` | `investigation_incomplete` with `diagnosis: null`. The original evidence record retains any rejection reason. |

The verified diagnostic branch reports `no_available_replicas` when availability is zero, `below_desired_availability` when some replicas are available and the desired count is higher, and `desired_availability_met` otherwise. It marks the cause as `unverified` and records questions left unchecked, including why the Deployment has those counts and whether its state caused the reported symptom. The diagnosis uses structured MCP evidence exclusively.

On December 14, 2026, the live FastAPI request for `orders devuelve HTTP 502` saved verified evidence for `xentinelops-demo/inventory` with one desired, one ready, and one available replica. The values matched Kubernetes, the SQLite checkpoint, and the API response after restart. Simulated events verified that text-only replies, mismatched invocation IDs, invalid counts, and timeouts produce unverified evidence.

### Verify the post-collection routes offline

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_a2a.py -v
make check
```

The tests send simulated A2A events through FastAPI. Matching function-call and function-response IDs produce `desired_availability_met` for 1 available / 1 desired and `no_available_replicas` for 0 available / 1 desired. Text without an MCP call produces `investigation_incomplete`, keeps `missing_expected_tool_call`, and leaves the diagnosis empty. Default simulated mode still completes with `MockProvider`. The tests close and reopen the API against the same SQLite file and confirm that GET returns the original saved response for each of these cases.

## Opt-in direct MCP and summary fallback

The fallback is disabled by default. In A2A mode, set `XENTINELOPS_ENABLE_FALLBACK=true` to enable it for `a2a_connection_error` and `a2a_timeout`. Text-only responses, invalid tool results, and A2A HTTP errors still follow the normal incomplete-investigation route.

The fallback uses Streamable HTTP to initialize an MCP session and call `get_deployment_health` directly. It uses the namespace and Deployment from the failed A2A lookup. It verifies the returned identity and checks that all three replica counts are nonnegative integers. The validated observation is checkpointed before the summary node runs. Its invocation ID is a local audit identifier for the successful direct MCP call. An MCP error or invalid result leaves the incident in `investigation_incomplete` and skips inference.

The deterministic `diagnosis` holds the finding, verified counts, and the limits of the observation. The separate `fallback_summary` records the response text, provider, model, input and output token counts when reported, trigger reason, and outcome. The provider receives only the verified MCP evidence. A provider error leaves the incident's verified evidence and diagnosis available, with the summary marked `failed`.

Immediately before calling the provider, the API commits a reservation keyed by incident ID in the `incident_fallback_attempts` table in the same SQLite file. A subsequent execution that finds this reservation without a committed result records `uncertain` and skips inference. This covers a lost response or a crash before the result checkpoint. BedrockProvider also configures the SDK for one request attempt. Keep the same SQLite file when restarting the API.

| Setting | Purpose |
| --- | --- |
| `XENTINELOPS_EVIDENCE_MODE=a2a` | Uses kagent A2A for initial evidence collection. |
| `XENTINELOPS_ENABLE_FALLBACK=true` | Opts into the direct MCP and Bedrock summary path. |
| `XENTINELOPS_MCP_URL` | Streamable HTTP endpoint. Defaults to `http://127.0.0.1:18084/mcp`. |
| `XENTINELOPS_MCP_TIMEOUT` | Timeout in seconds for the entire direct MCP session and call. Defaults to 10. |
| `XENTINELOPS_BEDROCK_MODEL_ID` | Required model or inference profile ID when fallback is enabled. |
| `XENTINELOPS_BEDROCK_REGION`, `XENTINELOPS_BEDROCK_PROFILE` | Optional region and profile for the standard AWS SDK chain. |
| `XENTINELOPS_FALLBACK_MAX_OUTPUT_TOKENS` | Bedrock output limit for the single summary attempt. Defaults to 64. |

Run the fallback tests from the repository root. They replace the summary provider before the application starts, so this command uses no AWS credentials or endpoints.

```bash
.venv/bin/python -m pip install -r requirements-orchestration.txt
.venv/bin/python -m unittest discover -s tests -p test_incident_fallback.py -v
make check
```

The simulated provider tests passed for successful summary generation, MCP errors and mismatched targets, provider failure, and re-entry after a lost result. The lost-result test completed one simulated provider call, failed before writing the result checkpoint, then reopened the same SQLite file. Resume retained the verified observation and wrote `uncertain` with the provider call count still at one. An additional test used the live Kind MCP Service with a simulated A2A timeout and simulated provider. Its saved counts matched Kubernetes at 1 desired, 1 ready, and 1 available, and the response was unchanged when read through a fresh API lifespan.

### Live fallback and GET recovery

On December 15, 2026 at 21:51 UTC, incident `70daaf72-c9b4-4453-affc-af572fd27563` recorded an A2A connection error for the report `orders devuelve HTTP 502`. Direct MCP verified that `xentinelops-demo/inventory` had one desired, one ready, and one available replica. The saved diagnosis was `desired_availability_met` and the cause of the reported error remained unverified. SQLite recorded one Bedrock attempt for the incident.

Amazon Nova Micro (`amazon.nova-micro-v1:0`) reported 119 input tokens and 64 output tokens. The summary stopped mid-sentence at the configured 64-token limit and incorrectly began expanding MCP as “Master Control”. MCP stands for Model Context Protocol. The generated text was saved in `fallback_summary`, separate from the verified counts and deterministic finding.

The following GET returned HTTP 200 for the saved incident, with status `completed`, no pending nodes, the original verified counts, and the saved summary and token usage. The GET payload matched the SQLite checkpoint.

```bash
curl -fsS http://127.0.0.1:18085/incidents/70daaf72-c9b4-4453-affc-af572fd27563 | jq .
```

All 19 offline tests, `make check`, and `git diff --check` passed during the documentation review.
