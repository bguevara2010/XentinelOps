# Phase 08 · Security and governance

The phase adds audited RCA approval, an authenticated incident console and
read-only chat, OPA decisions for protected endpoints, and Cilium ingress
controls around the deployment health MCP server. The console uses the
existing record and sources to answer questions. It reports RCA approval and
verified RAG publication as separate states.

## Active routes at close

- **kagent controller and investigator.** The active RemoteMCPServer uses
  Streamable HTTP directly at
  `http://deployment-health-mcp.kagent.svc.cluster.local:8000/mcp`. The
  controller's gateway discovery test used a temporary static Secret. The
  controller resolves headers during discovery, but its MCP transport has
  no projected-token file source. The investigator uses headers rendered
  into its agent configuration and needs a rollout to adopt a new static
  header. Projected-token rotation through the gateway was not verified for
  either component.
- **LangGraph fallback.** Direct MCP remains the default when fallback is
  enabled. The optional agentgateway route was verified end to end from
  FastAPI with TLS, a dedicated JWT subject and audience, and the mock
  summary provider. The JWT file can be replaced while Uvicorn runs. Token
  issuance remains external to the API.
- **Cilium.** The baseline ingress policy permits only the investigator and
  controller workloads on MCP TCP 8000. A separate lab policy adds the
  agentgateway workload to that same port. The Kubernetes port-forward is
  a separate control-plane path.

The closeout checks were the full 40-test suite, `make check`, and
`git diff --check`. Lab JWTs, credential-bearing Secrets, and private keys
remain outside Git. The examples below create any required lab credentials
at runtime.

## RCA approval authorization

The API protects `POST /incidents/{incident_id}/rca/approve` with a local Bearer credential. The server looks up the identity and role by comparing the credential's SHA-256 hash against a local file. An invalid or missing credential receives HTTP 401. A viewer receives HTTP 403. A reviewer can approve a closed RCA. If the file setting is absent, approval requests receive HTTP 401.

Each authorization decision is written to the `incident_authorization_audit` table in the incident SQLite database. Rows contain the action, incident ID, time, decision, and authenticated identity and role when available. Bearer tokens and credential hashes are omitted from the audit. New approvals save the reviewer's identity, approval timestamp, and SHA-256 of the exact saved draft encoded as UTF-8. Repeat approvals preserve those values. Historical approvals remain readable with their original metadata.

## Reproduce the authorization checks

From the repository root, use a temporary directory outside Git. Generate separate random test credentials and pass the file of hashes to the API.

```bash
lab_dir=$(mktemp -d)
viewer_token=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
reviewer_token=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')
VIEWER_TOKEN="$viewer_token" REVIEWER_TOKEN="$reviewer_token" \
  .venv/bin/python - "$lab_dir/approval.json" <<'PY'
import hashlib
import json
import os
import sys

with open(sys.argv[1], "w", encoding="utf-8") as target:
    json.dump({
        f"lab-{role}": {
            "role": role,
            "token_sha256": hashlib.sha256(os.environ[f"{role.upper()}_TOKEN"].encode()).hexdigest(),
        } for role in ("viewer", "reviewer")
    }, target)
PY
XENTINELOPS_APPROVAL_CREDENTIALS_FILE="$lab_dir/approval.json" \
XENTINELOPS_CHECKPOINT_DB="$lab_dir/incidents.sqlite3" \
XENTINELOPS_EVIDENCE_MODE=simulated \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18088 &
api_pid=$!
```

Use the same shell after startup. Create and close a laboratory incident using the [Phase 07 workflow](phase-07.md#close-an-incident-and-draft-an-rca) on port 18088. With its ID in `incident_id`, check all three requests.

```bash
url="http://127.0.0.1:18088/incidents/$incident_id/rca/approve"
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$url"
printf 'header = "Authorization: Bearer %s"\n' "$viewer_token" |
  curl -sS -K - -o /dev/null -w '%{http_code}\n' -X POST "$url"
printf 'header = "Authorization: Bearer %s"\n' "$reviewer_token" |
  curl -fsS -K - -X POST "$url" | jq .rca_approval
kill "$api_pid"
```

The first two requests return 401 and 403. The reviewer request returns the approval record and exports the Markdown. The API test uses a temporary export directory and checks that denied requests create no file, that repeated approval preserves the export and metadata, and that a legacy approval remains readable. It also verifies the recorded decisions in SQLite.

```bash
.venv/bin/python -m unittest discover -s tests -p test_rca_authorization.py -v
make check
```

## Local incident console

Start the API with the same loopback command and credentials file used above, and open `http://127.0.0.1:18088/console`. Enter an existing incident UUID and a viewer or reviewer bearer credential. The console keeps the token in JavaScript memory until the page is reloaded or closed. It uses the authenticated `GET /console/incidents/{incident_id}` endpoint for incident detail.

The console displays the report, workflow status, evidence, diagnosis, retrieved references, and RCA draft. Markdown headings, lists, and quotations are rendered using text nodes. Embedded HTML is displayed as text. The reviewer can use **Approve RCA**, which sends the request to the backend approval endpoint and preserves its authorization audit. After approval, the console displays the recorded reviewer, timestamp, and draft hash.

The approval and publication indicators are separate. **Published in RAG** requires a matching RCA row in PostgreSQL with the same path, incident ID, approval timestamp, and draft content. A missing match shows **Not published in RAG**. An unavailable index shows that publication could not be verified.

The browser check used Chrome and an isolated SQLite copy of pending laboratory incident `13a0366b-ddc4-416c-857b-e9b1876b2dda`. The unauthenticated console detail returned HTTP 401. The viewer read the draft and received 403 when calling the approval endpoint. The reviewer approved from the console and saw the same approval after reloading and entering credentials again. The approved copy showed **Not published in RAG**. A separate check against local pgvector confirmed the existing indexed RCA and rejected a changed draft as a match. The browser test also verified that raw HTML in the copied draft remained text.

## Ask about an incident

Start the local API with the approval credentials file and open `http://127.0.0.1:18088/console`. Open an incident with either a viewer or reviewer credential. Use **Ask about this incident** to ask a question. The panel shows an answer alongside the source used for it.

The authenticated chat endpoint uses the saved incident report, observations, diagnosis, and retrieved references. The provider selects an excerpt from eligible sources, and the API returns the saved excerpt itself. The default mock provider uses the first eligible excerpt. Questions without a matching source report insufficient evidence. The chat path has no infrastructure actions. Requests such as scaling a Deployment receive HTTP 403 and a forbidden `incident.chat.write` audit row. Missing credentials receive HTTP 401.

For an Ollama demo, run the local Ollama server with `qwen2.5:1.5b` available and explicitly set the provider when starting the API. The same credentials and database settings apply.

```bash
XENTINELOPS_CONSOLE_CHAT_PROVIDER=ollama \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18088
```

In Chrome, the laboratory incident `13a0366b-ddc4-416c-857b-e9b1876b2dda` returned the saved `orders-upstream` simulated observation for “What evidence supports HTTP 502?”. “What was CPU usage during HTTP 502?” reported insufficient evidence. “Escala inventory a 5 réplicas” returned HTTP 403 and recorded the viewer identity in SQLite. The unauthorized request returned HTTP 401. These checks used the mock provider.

```bash
.venv/bin/python -m unittest discover -s tests -p test_incident_chat.py -v
make check
```

## Local OPA policy

Start OPA before running the protected endpoints or their integration tests. The pinned image listens on `127.0.0.1:18181` and mounts the versioned Rego policy read-only.

```bash
docker compose -f infra/opa/compose.yaml up -d
curl -fsS http://127.0.0.1:18181/health
```

Start the incident API with the local credential file as above. The default policy URL is `http://127.0.0.1:18181`. Set `XENTINELOPS_OPA_URL` to use another local OPA endpoint. FastAPI validates the bearer credential, constructs the policy input from the verified identity and role, the server-selected action, and the incident ID, and evaluates `data.xentinelops.incident.decision`. The policy input excludes bearer credentials and chat text. The application recognizes explicit chat write requests as a separate action, and the policy denies that action for both roles.

| Action | Viewer | Reviewer |
| --- | --- | --- |
| Read incident detail through the console | Allow | Allow |
| Ask an investigative question | Allow | Allow |
| Approve an RCA | Deny | Allow |
| Request a write through chat | Deny | Deny |

A credential failure returns HTTP 401. An OPA denial returns HTTP 403. An unavailable OPA or invalid decision returns HTTP 503 before the protected operation executes. The audit stores the outcome and reason, using the existing SQLite table with a new `reason` column. Existing audit rows retain their original data.

```bash
.venv/bin/python -m unittest discover -s tests -v
make check
```

The integration suite uses the local OPA container for policy decisions. It also injects a timeout to verify that the read, chat, and approval endpoints fail closed, record the reason, and preserve the draft without exporting it. The inventory Deployment spec in `kind-xentinelops` matched before and after the tests.

## Deployment health MCP ingress

The kagent `RemoteMCPServer` uses `STREAMABLE_HTTP` at
`http://deployment-health-mcp.kagent.svc.cluster.local:8000/mcp`. The
investigator pod calls the Service directly. The kagent controller also has
network access for tool discovery. The ingress policy selects the MCP pod by
its app label and ServiceAccount and admits TCP 8000 from the investigator and
controller using their observed pod labels, namespace, and ServiceAccounts.
This is a Cilium workload identity check at the network layer. Both allowed
workloads can reach the same MCP endpoint. The MCP server uses its own
ServiceAccount when it reads Kubernetes Deployments.

The LangGraph fallback uses the same MCP tool through the Python client. In
Ubuntu the lab URL is `http://127.0.0.1:18084/mcp`, forwarded through the
Kubernetes API to the MCP pod. The API server authorizes the Kubernetes user
to port-forward. This path does not give the MCP server a verified LangGraph
identity and does not exercise the pod-to-pod ingress rule.

### Reproduce the lab check

Before applying the policy, create a disposable pod in `kagent` with automatic
ServiceAccount token mounting disabled. Run the curl command below before and
after applying the policy. In separate terminals, forward Hubble Relay and the
MCP Service. For the investigator call, start the temporary bridge-only Ollama
listener and send the A2A `message/stream` request from Phase 04.

```bash
k() { .tools/bin/kubectl --context kind-xentinelops "$@"; }
k -n kagent run mcp-denied-probe --restart=Never --image=curlimages/curl:8.12.1 \
  --overrides='{"spec":{"automountServiceAccountToken":false}}' --command -- sleep 600
k -n kagent wait --for=condition=Ready pod/mcp-denied-probe --timeout=90s
k -n kagent exec mcp-denied-probe -- curl -sS --connect-timeout 2 \
  -o /dev/null -w '%{http_code}\n' \
  http://deployment-health-mcp.kagent.svc.cluster.local:8000/mcp
k apply -f infra/kagent/deployment-health-mcp-ingress.yaml
# Repeat the curl above, then inspect the drop through Hubble Relay.
k -n kube-system port-forward --address 127.0.0.1 svc/hubble-relay 14245:80
.tools/bin/hubble observe --server localhost:14245 --since 5m \
  --from-pod kagent/mcp-denied-probe --verdict DROPPED -o jsonpb
.tools/bin/hubble observe --server localhost:14245 --since 5m \
  --from-pod kagent/deployment-health-investigator \
  --to-pod kagent/deployment-health-mcp --verdict FORWARDED -o jsonpb
k -n kagent port-forward --address 127.0.0.1 svc/deployment-health-mcp 18084:8000
```

From Ubuntu, exercise the direct fallback client without triggering inference.

```bash
.venv/bin/python - <<'PY'
import asyncio
from xentinelops_fallback import call_deployment_health

result = asyncio.run(call_deployment_health(
    "http://127.0.0.1:18084/mcp", 10, "xentinelops-demo", "inventory"
))
assert not result.isError
print(result.structuredContent)
PY
```

For the RBAC check, impersonate the ServiceAccount with its effective groups.

```bash
mcp_can_i() {
  k auth can-i "$@" -n xentinelops-demo \
    --as=system:serviceaccount:kagent:deployment-health-mcp \
    --as-group=system:serviceaccounts --as-group=system:serviceaccounts:kagent \
    --as-group=system:authenticated
}
mcp_can_i get deployments.apps/orders
mcp_can_i get deployments.apps/inventory
mcp_can_i get deployments.apps/prometheus
mcp_can_i get secrets
mcp_can_i list deployments.apps
mcp_can_i patch deployments.apps/inventory
mcp_can_i update deployments.apps/inventory --subresource=scale
```

On 2026-12-16, the disposable pod using the `default` ServiceAccount reached
MCP before the policy (HTTP 406 from a plain GET) and timed out afterward
(curl 28). Hubble recorded `POLICY_DENIED` for its TCP SYN to port 8000 at
19:00:09 UTC and `FORWARDED` from the investigator to MCP at 19:00:15 UTC.
The A2A stream recorded `get_deployment_health` for `xentinelops-demo/inventory`
with invocation ID `b0587a7b-61d5-4570-ad39-6171845a9aae`. The structured
result, separate Ubuntu port-forward result, and Kubernetes all reported one
desired, one ready, and one available replica. The RBAC checks allowed named
GETs for orders and inventory and denied GET for another Deployment, Secret
reads and lists, Deployment listing and mutations, and scale updates and
patches for both workloads. The probe and temporary listeners were removed.
The policy stayed active. If a required path fails during a repeat, remove
the new policy with `k delete -f infra/kagent/deployment-health-mcp-ingress.yaml`.
Remove the probe after the check with `k -n kagent delete pod mcp-denied-probe`.

### Proposed agentgateway integration

agentgateway supports Streamable HTTP, strict JWT authentication, and
tool-level authorization using CEL. Route the investigator through a TLS
gateway URL at `/mcp` and route Ubuntu LangGraph through a reachable TLS
listener on the same gateway. The gateway forwards both calls to the MCP
ClusterIP. Configure the policy to verify the issuer, signing keys, audience,
and subject, then scope each caller to `get_deployment_health`. Check
controller tool discovery separately and give it a distinct identity if it
needs access. [MCP authentication](https://agentgateway.dev/docs/kubernetes/latest/documentation/mcp/auth/setup/) · [MCP tool access](https://agentgateway.dev/docs/kubernetes/latest/documentation/mcp/tool-access/)

For the in-cluster investigator, a candidate is a short-lived projected JWT
with a dedicated audience and subject
`system:serviceaccount:kagent:deployment-health-investigator`. Before
adopting it, verify issuer and signing-key discovery from the gateway and
verify that kagent can supply and rotate the credential. For Ubuntu, use a
separate workload subject issued by a trusted issuer and configure the
fallback MCP client to send and refresh its credential. The current local
port-forward authenticates a Kubernetes user to the control plane and
provides no JWT identifying LangGraph to the MCP endpoint.

Before switching, test discovery, tool calls, and unauthorized requests
through the gateway for both clients. Then change MCP ingress to allow only
the gateway workload. If a diagnostic port-forward is retained, forward to
the gateway so the diagnostic request also goes through JWT validation and
tool authorization. The gateway design was evaluated from the documentation
in this increment.

## Isolated agentgateway TLS lab

The lab runs standalone agentgateway v1.8.1, pinned by image digest, in
`agentgateway-lab`. It uses a ClusterIP Service and a separate loopback
port-forward. It needs no Gateway API installation. The existing kagent
RemoteMCPServer and direct LangGraph fallback still point to their original
endpoints. The supplementary Cilium policy grants only the gateway pod's
namespace, app label, and ServiceAccount access to TCP 8000 on the MCP pod.

The TLS route accepts Streamable HTTP at `/mcp`. The lab uses the Kind API
server's issuer and a snapshot of its public JWKS. Strict JWT validation
requires the dedicated `xentinelops-agentgateway-lab` audience. The route
requires one of three exact ServiceAccount subjects, and MCP authorization
allows only `get_deployment_health`. This lab does not automatically track
signing-key changes. Refresh the JWKS and restart the gateway if Kind or its
keys are replaced.

### Start and verify

From the repository root, make a private runtime directory outside Git, then
generate a short-lived TLS certificate for the loopback address and Service
DNS. The verifier trusts that certificate explicitly.

```bash
umask 077
lab_dir=$(mktemp -d /tmp/xentinelops-gateway-XXXXXX)
k() { .tools/bin/kubectl --context kind-xentinelops "$@"; }
kg() { k -n agentgateway-lab "$@"; }

openssl req -x509 -newkey rsa:2048 -nodes -days 7 \
  -subj /CN=agentgateway-lab \
  -addext 'subjectAltName=IP:127.0.0.1,DNS:agentgateway-lab.agentgateway-lab.svc.cluster.local' \
  -keyout "$lab_dir/tls.key" -out "$lab_dir/tls.crt"
k get --raw /.well-known/openid-configuration | jq '{issuer,jwks_uri}'
k get --raw /openid/v1/jwks > "$lab_dir/jwks.json"
k create namespace agentgateway-lab --dry-run=client -o yaml | k apply -f -
kg create configmap agentgateway-config --from-file=infra/agentgateway/config.yaml \
  --dry-run=client -o yaml | k apply -f -
kg create configmap cluster-jwks --from-file="$lab_dir/jwks.json" \
  --dry-run=client -o yaml | k apply -f -
kg create secret tls agentgateway-tls --key="$lab_dir/tls.key" --cert="$lab_dir/tls.crt" \
  --dry-run=client -o yaml | k apply -f -
k apply -f infra/agentgateway/lab.yaml
k apply -f infra/agentgateway/mcp-ingress.yaml
kg rollout restart deployment/agentgateway-lab
kg rollout status deployment/agentgateway-lab --timeout=90s
printf '%s\n' "$lab_dir"
kg port-forward --address 127.0.0.1 svc/agentgateway-lab 18443:8443
```

In another terminal, pass the printed certificate path to the verifier. It
needs a kubeconfig authorized to request short-lived tokens for the lab
ServiceAccounts and read the pods, Deployment, and logs it checks. It prints
results and subjects without printing tokens.

```bash
.venv/bin/python infra/agentgateway/verify.py --ca /tmp/xentinelops-gateway-XXXXXX/tls.crt
```

On 2026-12-16, the gateway logged 401 for a missing bearer token, 401
(`InvalidAudience`) for a signed token with the wrong audience, and 403 for
the correctly signed `system:serviceaccount:agentgateway-lab:default` subject.
In each case the MCP access log had zero requests from the gateway pod. All
three allowed subjects discovered only `get_deployment_health` and invoked it
for `xentinelops-demo/inventory`. Each run produced five upstream MCP HTTP
requests including setup, discovery, and the tool call. The structured counts
matched Kubernetes at one desired, one ready, and one available. The gateway
logged an authorization denial for `unsupported_tool` without an additional
upstream request. The verifier counts requests from the gateway pod IP, which
excludes concurrent direct requests from the kagent controller.

### Client credentials and renewal

| Client | Verified in this lab | Remaining integration |
| --- | --- | --- |
| kagent investigator | An audience-bound TokenRequest JWT for its own ServiceAccount passed discovery and tool invocation. The Deployment projects a token for audience `kagent`. A token minted with that audience received 401 from the gateway. | Project an additional gateway-audience token. The kubelet can rotate the file. The MCP client must reread it when creating requests or reconnecting. The installed RemoteMCPServer schema has literal headers and Secret/ConfigMap references, with no projected-token file field. |
| kagent controller | An audience-bound TokenRequest JWT for `kagent-controller` also passed. The controller pod has the default Kubernetes API token projection. A token minted for that API audience received 401 from the gateway. | Configure discovery to read and renew the controller's own gateway-audience token. The shared RemoteMCPServer header configuration has no separate controller and investigator credential sources. Native controller discovery through the gateway remains pending. |
| Ubuntu LangGraph | The Python MCP SDK used by the fallback completed discovery and the tool call over validated TLS using a separate `langgraph-lab` JWT. | The current fallback helper accepts a URL and timeout and does not attach a bearer credential. Add an explicit credential provider and CA configuration before switching the fallback URL. The lab uses local Kubernetes TokenRequest to issue a replacement. A deployed Ubuntu process needs its own workload issuer or narrowly authorized token broker and should open a new MCP session with a fresh token before expiry. |

For all three accounts, a second, distinct TokenRequest JWT for the same
subject also returned one available replica. This demonstrates replacement
credentials at the gateway. Automatic in-process refresh remains untested.
No credentials were added to the RemoteMCPServer and no Bedrock call was made.

To remove the lab, stop the loopback port-forward and run these commands
using the same `k` helper.

```bash
k delete -f infra/agentgateway/mcp-ingress.yaml
k delete -f infra/agentgateway/lab.yaml
```

## LangGraph fallback over agentgateway

The incident API can opt into the TLS gateway for its direct MCP fallback.
With `XENTINELOPS_MCP_GATEWAY_URL` unset, the existing
`XENTINELOPS_MCP_URL` behavior is used. The gateway mode requires an HTTPS
URL, a trusted CA file, and a local JWT file. TLS verifies the chain and
hostname. The client disables redirects and environment-configured proxies.
It reads the JWT anew when opening each MCP session and sends it only as a
bearer header. Transport failures are recorded as a generic error. The
credential is excluded from incident responses, audit entries, and SQLite
checkpoints. Store the JWT outside the repository with owner-only permissions.

Start the isolated gateway and its loopback forward as described above. Use
an unused local port for A2A to provoke a real connection failure. In the
following example, replace the CA path with the certificate generated when
starting the gateway. The fallback summary is explicitly simulated using the
existing mock provider. The Kubernetes evidence still comes from MCP.

```bash
umask 077
run_dir=$(mktemp -d /tmp/xentinelops-fallback-XXXXXX)
k() { .tools/bin/kubectl --context kind-xentinelops "$@"; }
replace_jwt() {
  local next
  next=$(mktemp "$run_dir/jwt.XXXXXX") || return
  if k -n agentgateway-lab create token langgraph-lab \
    --audience="${1:-xentinelops-agentgateway-lab}" --duration=10m > "$next"; then
    mv -f -- "$next" "$run_dir/mcp.jwt"
  else
    rm -f -- "$next"
    return 1
  fi
}
replace_jwt
XENTINELOPS_CHECKPOINT_DB="$run_dir/incidents.sqlite3" \
XENTINELOPS_EVIDENCE_MODE=a2a \
XENTINELOPS_A2A_URL=http://127.0.0.1:19998/a2a \
XENTINELOPS_A2A_TIMEOUT=2 \
XENTINELOPS_ENABLE_FALLBACK=true \
XENTINELOPS_FALLBACK_SUMMARY_PROVIDER=mock \
XENTINELOPS_MCP_GATEWAY_URL=https://127.0.0.1:18443/mcp \
XENTINELOPS_MCP_GATEWAY_CA=/tmp/xentinelops-gateway-XXXXXX/tls.crt \
XENTINELOPS_MCP_GATEWAY_TOKEN_FILE="$run_dir/mcp.jwt" \
  .venv/bin/python -m uvicorn xentinelops_incidents:app --host 127.0.0.1 --port 18088 &
api_pid=$!
```

Wait for the API to start, then run the following from the same terminal.

```bash
submit() {
  local id
  id=$(curl -fsS -H 'Content-Type: application/json' \
    -d '{"report":"orders devuelve HTTP 502"}' \
    http://127.0.0.1:18088/incidents | jq -er '.incident_id') || return
  curl -fsS "http://127.0.0.1:18088/incidents/$id" |
    jq '{incident_id, status, evidence, diagnosis, fallback_summary}'
}
submit
replace_jwt
submit
replace_jwt invalid-mcp-audience
submit
kill "$api_pid"
rm -f -- "$run_dir/mcp.jwt"
```

The issuer is the Kind API server and the expected audience is
`xentinelops-agentgateway-lab`. The allowed identity for this client is
`system:serviceaccount:agentgateway-lab:langgraph-lab`. The replacement
command obtains a token and atomically replaces the file. The API adopts it
on the next MCP session without restarting. File reload does not issue or
renew credentials. A deployment needs a separate issuer or token broker to
write replacements before expiry. The application's simulated summary mode
does not require AWS credentials.

The live API run used one Uvicorn process (PID 1604367) for all three
incidents. Each result was retrieved with GET and matched the POST response.

| Credential | Incident ID | Outcome |
| --- | --- | --- |
| First valid JWT | `a19d036f-cd6d-4f86-8cb0-8d23cad1fc25` | A2A connection failure, followed by verified inventory counts of 1 desired, 1 ready, and 1 available. Mock summary completed. |
| Second valid JWT | `bc310915-61df-4f4e-91ab-68715897188b` | Same verified counts after atomic replacement, with the same Uvicorn PID. Mock summary completed. |
| Signed JWT with the wrong audience | `12c966de-f9ee-462f-b3df-63f2dec9f494` | The gateway logged HTTP 401 and `InvalidAudience`. The incident ended `investigation_incomplete` with `diagnosis: null` and no summary attempt. |

The gateway logged two successful tool calls for the dedicated subject. The
MCP pod logged the corresponding two calls from the gateway and received no
tool call for the rejected request. SQLite contained exactly two summary
reservations, both for `mock`. The three JWT values were absent from the
captured logs, incident output, and SQLite files. The negative live test
used a wrong-audience token.

## kagent 0.10.7 gateway credential compatibility

The installed `kagent.dev/v1alpha2` RemoteMCPServer supports literal header
values and references to Kubernetes Secrets or ConfigMaps. It has no
file-backed header source. The live API rejected a server-side dry run that
tried to add `spec.headersFrom[0].valueFrom.path`. The installed release and
its v0.10.7 source were used for this check.

| Component | TLS trust | Credential handling in v0.10.7 |
| --- | --- | --- |
| Controller discovery | Reads the CA PEM from the RemoteMCPServer's same-namespace Secret and builds the TLS transport for discovery. `disableSystemCAs: true` restricts trust to that bundle. | Resolves `headersFrom` when building each discovery transport. A new reconcile can read a replacement value from the API without restarting the controller. The RemoteMCPServer's direct Secret watch matches the CA reference. A header Secret update does not match that watch. There is no reader for a projected MCP credential file. |
| Declarative Go investigator | The translator mounts the same CA Secret in the agent pod and sets the CA path in the MCP connection config. The Go MCP transport reads that file when it builds its TLS client. A referenced CA requires the agent and server to share a namespace. | The controller resolves server headers and optional agent header overrides while translating the agent. The Go MCP transport uses the resulting static values. To adopt a changed static value, the agent needs a newly rendered configuration and the resulting pod rollout. Its existing projected `kagent` token is used by the client for internal kagent services. A2A header forwarding carries caller-supplied values, and the MCP transport has no binding that attaches the investigator's own projected file. |

### Live check in Kind

The direct RemoteMCPServer and its investigator remained in use. A separate,
temporary RemoteMCPServer in `kagent` targeted
`https://agentgateway-lab.agentgateway-lab.svc.cluster.local:8443/mcp`.
The controller first failed TLS verification without the lab CA. After
pinning the CA, discovery reached the gateway and failed with `Unauthorized`
because no credential was configured. With a short-lived TokenRequest JWT
for `system:serviceaccount:kagent:kagent-controller` supplied via a Secret,
the controller reported `Accepted=True` and listed
`get_deployment_health` in `status.discoveredTools`. The gateway logged
`tools/list` with that subject. No agent referenced this temporary server.

To reproduce the controller check, start with a new RemoteMCPServer using
the URL above and `protocol: STREAMABLE_HTTP`. Inspect its `status` before
and after adding the following TLS configuration. The CA file below is the
certificate generated for the isolated gateway lab.

```bash
kg() { .tools/bin/kubectl --context kind-xentinelops -n kagent "$@"; }
kg create secret generic gateway-compat-ca --from-file=ca.crt="$lab_dir/tls.crt"
```

```yaml
tls:
  caCertSecretRef: gateway-compat-ca
  caCertSecretKey: ca.crt
  disableSystemCAs: true
```

For the static discovery check, pipe a short-lived credential into a
temporary Secret. Keep the shell's execution tracing disabled.

```bash
kg create token kagent-controller --audience=xentinelops-agentgateway-lab --duration=10m |
  sed 's/^/Bearer /' | tr -d '\n' |
  kg create secret generic gateway-controller-compat-auth --from-file=authorization=/dev/stdin
```

```yaml
headersFrom:
  - name: Authorization
    valueFrom:
      type: Secret
      name: gateway-controller-compat-auth
      key: authorization
```

After adding the header reference, verify discovery and remove the
temporary objects.

```bash
kg wait --for=condition=Accepted=true remotemcpserver/gateway-controller-compat --timeout=40s
kg get remotemcpserver gateway-controller-compat -o json | jq '.status.discoveredTools'
kg delete remotemcpserver gateway-controller-compat
kg delete secret gateway-compat-ca gateway-controller-compat-auth
```

A real A2A question to the investigator on the original direct path invoked
`get_deployment_health` for `xentinelops-demo/inventory` with invocation ID
`c33659d1-da97-4335-81a4-58ee6fd39909`. Kubernetes and the tool result both
reported one desired, one ready, and one available replica. The investigator's
custom CA support was checked in the translator and Go runtime source. The
investigator gateway invocation under its own projected identity and the
before/after kubelet rotation test remain pending because this release
cannot bind either MCP client to a projected credential file. The successful
static controller check does not establish live projected-token rotation.
The temporary server, Secrets, Ollama listener, and A2A port-forward were
removed after the checks.

[kagent v0.10.7 RemoteMCPServer API](https://github.com/kagent-dev/kagent/blob/v0.10.7/go/api/v1alpha2/remotemcpserver_types.go) · [Controller discovery implementation](https://github.com/kagent-dev/kagent/blob/v0.10.7/go/core/internal/controller/reconciler/reconciler.go) · [Agent translator](https://github.com/kagent-dev/kagent/blob/v0.10.7/go/core/internal/controller/translator/agent/adk_api_translator.go) · [Go MCP transport](https://github.com/kagent-dev/kagent/blob/v0.10.7/go/adk/pkg/mcp/registry.go)
