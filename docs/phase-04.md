# Phase 04 kagent installation

Installed `kagent-crds` and `kagent` at chart version `0.10.7` on Kubernetes `v1.35.0` using Helm `v3.20.2`. Both releases reached `deployed` at revision 1 in namespace `kagent` on the `kind-xentinelops` context. The version's Kind test configuration pins Kubernetes 1.35.0. See the [kagent 0.10.7 release](https://github.com/kagent-dev/kagent/releases/tag/v0.10.7).

## Installation

The commands below use the same versioned OCI artifacts as the local archives used for installation. The checked-in values contain no credentials. The bundled PostgreSQL chart renders its development database Secret during installation. KMCP, Substrate, built-in agents, kagent-tools, and Grafana MCP are disabled. The default ModelConfig is Ollama with `qwen2.5:1.5b` and the bridge endpoint reserved for a later connectivity test.

```bash
helm upgrade --install kagent-crds oci://ghcr.io/kagent-dev/kagent/helm/kagent-crds \\
  --version 0.10.7 --kube-context kind-xentinelops --namespace kagent \\
  --create-namespace --values infra/kagent/values-crds.yaml --wait --timeout 3m
helm upgrade --install kagent oci://ghcr.io/kagent-dev/kagent/helm/kagent \\
  --version 0.10.7 --kube-context kind-xentinelops --namespace kagent \\
  --values infra/kagent/values.yaml --wait --timeout 3m

helm list --kube-context kind-xentinelops -n kagent
kubectl --context kind-xentinelops -n kagent get pvc,deploy,pod
for name in kagent-postgresql kagent-controller kagent-ui; do
  kubectl --context kind-xentinelops -n kagent rollout status "deployment/$name" --timeout=90s
done
kubectl --context kind-xentinelops -n kagent get role,rolebinding,agent,remotemcpserver
kubectl --context kind-xentinelops -n kagent get modelconfig default-model-config
kubectl --context kind-xentinelops -n xentinelops-demo get deployments orders inventory
```

The PostgreSQL PVC was `Bound` with 500 MiB on the `standard` StorageClass. PostgreSQL, controller, and UI reached 1/1 Ready and Available. Orders and inventory each remained at 1/1. There were no Agent or RemoteMCPServer objects in `kagent`.

During startup, events reported probe failures while PostgreSQL and UI were starting and a controller `BackOff`. The previous controller log showed that its migration connection to PostgreSQL was refused while the database was starting. The controller recovered on its third restart, completed migrations at 02:00:11 UTC on December 12, 2026, and started watching `kagent`. The rollout succeeded with the reviewed values.

## Controller access

The controller Deployment runs as `system:serviceaccount:kagent:kagent-controller`. Its getter and writer Roles and RoleBindings are in `kagent`. The following commands impersonate the ServiceAccount and its standard groups.

```bash
can_i() {
  kubectl --context kind-xentinelops auth can-i "$@" \\
    --as=system:serviceaccount:kagent:kagent-controller \\
    --as-group=system:serviceaccounts \\
    --as-group=system:serviceaccounts:kagent --as-group=system:authenticated
}
can_i --list -n kagent
can_i --list -n xentinelops-demo
can_i get secrets -n kagent
can_i patch deployments.apps -n kagent
can_i update deployments.apps --subresource=scale -n kagent
for verb in get list watch; do can_i "$verb" secrets -n xentinelops-demo; done
for verb in create update patch delete; do can_i "$verb" deployments.apps -n xentinelops-demo; done
for verb in update patch; do can_i "$verb" deployments.apps --subresource=scale -n xentinelops-demo; done
```

All three targeted checks in `kagent` returned `yes`. Every targeted Secret read, Deployment write, and Deployment scale check in `xentinelops-demo` returned `no`. The rule listings showed the administrative rules only in `kagent` and standard API discovery and self-review permissions in both namespaces.

## Node utilization

Captured a point-in-time sample from the kubelet Summary API after rollout. CPU is `usageNanoCores` converted to millicores. Memory is the working set in MiB. The node has 8 allocatable CPUs and about 15.25 GiB of allocatable memory.

```bash
kubectl --context kind-xentinelops get --raw \\
  /api/v1/nodes/xentinelops-control-plane/proxy/stats/summary
```

| Scope | Sample time (UTC) | CPU (m) | Memory working set (MiB) |
| --- | --- | ---: | ---: |
| Node | 02:00:54 | 715.95 | 2,292.27 |
| PostgreSQL pod | 02:00:51 | 74.27 | 34.77 |
| Controller pod | 02:00:48 | 2.98 | 21.13 |
| UI pod | 02:00:54 | 0.29 | 70.04 |

Samples are from December 12, 2026 UTC. The node figure includes all workloads. The Ollama listener and agent tooling were outside this installation check.

## Ollama bridge and tool-call smoke test

On December 12, 2026 UTC, `docker network inspect kind` reported IPv4 gateway `172.18.0.1` for subnet `172.18.0.0/16`. The host had the same address on `br-c30699e11e8a`. Port 11434 was free. Ollama listened only on `172.18.0.1:11434`, using the existing models in `.tools/ollama-models`. The firewall was unchanged.

```bash
docker network inspect kind --format '{{json .IPAM.Config}}'
ip -4 -o addr show
ss -ltnp '( sport = :11434 )'
OLLAMA_HOST=172.18.0.1:11434 OLLAMA_MODELS="$PWD/.tools/ollama-models" \\
  .tools/ollama/bin/ollama serve
```

With the listener running, the probe used a temporary pod in `kagent`. The recorded pod had `automountServiceAccountToken: false` and an empty volume list. All HTTP requests originated from that pod.

```bash
pod=ollama-probe
kubectl --context kind-xentinelops -n kagent run "$pod" --restart=Never \\
  --image=curlimages/curl:8.12.1 \\
  --overrides='{"spec":{"automountServiceAccountToken":false}}' --command -- sleep 600
kubectl --context kind-xentinelops -n kagent wait --for=condition=Ready "pod/$pod" --timeout=90s
kubectl --context kind-xentinelops -n kagent exec "$pod" -- \\
  curl --fail-with-body --connect-timeout 5 --max-time 90 http://172.18.0.1:11434/api/tags
```

The tags request returned HTTP 200 and listed `qwen2.5:1.5b`. The first `POST /api/chat` set `stream: false`, advertised the function `get_deployment_health` with required string arguments `namespace` and `deployment`, and asked the model to investigate `inventory` in `xentinelops-demo`. The request completed at 02:08:01 UTC with HTTP 200 and one structured tool call.

```json
{"name":"get_deployment_health","arguments":{"deployment":"inventory","namespace":"xentinelops-demo"}}
```

The second non-streaming POST continued the conversation with the returned assistant message and a `tool` message named `get_deployment_health`. Its simulated payload contained `desired_replicas: 1` and `available_replicas: 0`. Both POSTs were sent using the following command with their respective JSON payloads.

```bash
kubectl --context kind-xentinelops -n kagent exec -i "$pod" -- \\
  curl --fail-with-body --connect-timeout 5 --max-time 90 \\
  --header 'Content-Type: application/json' --data-binary @- \\
  http://172.18.0.1:11434/api/chat < request.json
```

The second request completed at 02:08:13 UTC with HTTP 200. The final response identified the Deployment and namespace, reported “Desired replicas: 1” and “Available replicas: 0”, and concluded the Deployment was unhealthy. These counts came from the synthetic fixture. This validates the model's direct Ollama tool-call and result handling. The kagent runtime and MCP execution remain to be tested.

The probe deleted its pod and stopped the temporary Ollama process. Final checks confirmed the pod was absent and port 11434 had no listener.

## Read-only Deployment health MCP server

The server uses MCP Python SDK `1.26.0` and stateless Streamable HTTP on `/mcp`. Its ClusterIP Service is available at `http://deployment-health-mcp.kagent.svc.cluster.local:8000/mcp`. It exposes one tool, `get_deployment_health(namespace, deployment)`. The handler validates both arguments before contacting Kubernetes and accepts only `orders` and `inventory` in `xentinelops-demo`. The structured response contains the namespace, Deployment name, and desired, ready, and available replica counts. Missing ready or available counts are reported as zero.

Build the image from the service directory and load it into Kind.

```bash
docker build -t xentinelops/deployment-health-mcp:phase-04 services/deployment-health
kind load docker-image --name xentinelops xentinelops/deployment-health-mcp:phase-04
kubectl --context kind-xentinelops apply -f infra/kagent/deployment-health-mcp.yaml
kubectl --context kind-xentinelops -n kagent rollout status deployment/deployment-health-mcp
```

The server uses `system:serviceaccount:kagent:deployment-health-mcp`. A Role and RoleBinding in `xentinelops-demo` grant only `get` on `apps/deployments`, with `resourceNames: [orders, inventory]`. This identity is separate from the kagent controller.

```bash
can_i() {
  kubectl --context kind-xentinelops auth can-i "$@" -n xentinelops-demo \\
    --as=system:serviceaccount:kagent:deployment-health-mcp \\
    --as-group=system:serviceaccounts \\
    --as-group=system:serviceaccounts:kagent --as-group=system:authenticated
}
can_i get deployments.apps/orders
can_i get deployments.apps/inventory
can_i get deployments.apps/prometheus
can_i get secrets
can_i list deployments.apps
can_i patch deployments.apps/inventory
can_i update deployments.apps/inventory --subresource=scale
```

The first two checks returned `yes`. The remaining checks returned `no`. Additional checks confirmed that the identity could neither list or watch Secrets nor create, update, patch, delete, or scale Deployments.

To reproduce the MCP check, run the port-forward in a separate terminal and run the client from the repository root.

```bash
kubectl --context kind-xentinelops -n kagent port-forward \\
  --address 127.0.0.1 service/deployment-health-mcp 18084:8000
```

```bash
.venv/bin/python -m pip install -r services/deployment-health/requirements.txt
.venv/bin/python - <<'PY'
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main():
    async with streamablehttp_client("http://127.0.0.1:18084/mcp") as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert [tool.name for tool in tools.tools] == ["get_deployment_health"]
            result = await session.call_tool("get_deployment_health", {
                "namespace": "xentinelops-demo", "deployment": "inventory",
            })
            assert not result.isError
            print(result.structuredContent)
            denied = await session.call_tool("get_deployment_health", {
                "namespace": "default", "deployment": "inventory",
            })
            assert denied.isError
            print(denied.content[0].text)

asyncio.run(main())
PY
```

The server was 1/1 Ready in `kind-xentinelops`. The MCP client negotiated protocol `2025-11-25` and discovered exactly one tool. Calls for both Deployments returned one desired, one ready, and one available replica, matching the Kubernetes API. Calls for `default/inventory` and `xentinelops-demo/prometheus` returned MCP tool errors. An in-cluster client also discovered the tool at the ClusterIP Service DNS name. The server was not registered with kagent during this check.

## Agent-to-MCP smoke test

The manifest `infra/kagent/deployment-health-agent.yaml` registers the ClusterIP endpoint as a same-namespace `RemoteMCPServer` using `kagent.dev/v1alpha2` and `STREAMABLE_HTTP`. The single declarative Go-runtime agent uses `default-model-config` and imports only `get_deployment_health`. Tool sharing is disabled. The MCP server's ServiceAccount and RBAC are unchanged.

Start Ollama on the verified bridge address in a separate terminal, then confirm the model configuration and apply the manifest.

```bash
OLLAMA_HOST=172.18.0.1:11434 OLLAMA_MODELS="$PWD/.tools/ollama-models" \\
  .tools/ollama/bin/ollama serve
```

```bash
kubectl --context kind-xentinelops -n kagent get modelconfig default-model-config -o json | jq .spec
kubectl --context kind-xentinelops apply -f infra/kagent/deployment-health-agent.yaml
kubectl --context kind-xentinelops -n kagent get agent,remotemcpserver
kubectl --context kind-xentinelops -n kagent rollout status deployment/deployment-health-investigator
kubectl --context kind-xentinelops -n kagent port-forward \\
  --address 127.0.0.1 service/kagent-controller 18083:8083
```

Send the question from another terminal using the kagent 0.10.7 A2A 0.3 endpoint. The A2A event stream captures the function call and result even though model streaming is disabled on the Agent.

```bash
jq -n --arg message_id "$(cat /proc/sys/kernel/random/uuid)" \\
  --arg question '¿Cuántas réplicas deseadas, listas y disponibles tiene inventory en xentinelops-demo?' \\
  '{jsonrpc:"2.0",id:"inventory-health",method:"message/stream",params:{message:{kind:"message",messageId:$message_id,role:"user",parts:[{kind:"text",text:$question}]}}}' |
  curl --fail-with-body --no-buffer --max-time 180 -sS \\
    -H 'Content-Type: application/json' --data-binary @- \\
    http://127.0.0.1:18083/api/a2a/kagent/deployment-health-investigator/ |
  tee inventory-health.sse
sed -n 's/^data: //p' inventory-health.sse | jq -c '
  .result | (.status.message.parts[]? | select(.metadata.adk_type != null) | .data),
  (.artifact.parts[]? | .text)'
kubectl --context kind-xentinelops -n xentinelops-demo get deployment inventory
```

On December 12, 2026 UTC, the remote server reported `Accepted=True` and discovered `get_deployment_health`. The Agent reached `Accepted=True` and `Ready=True`. The initial prompt produced a clarification instead of a tool call. After adding a concrete namespace and Deployment extraction example to the system instructions, the same question produced the following observed call and result in A2A task `01a26812-b427-7dfa-9cbf-7b94a57c977f`.

```json
{"name":"get_deployment_health","args":{"deployment":"inventory","namespace":"xentinelops-demo"}}
{"namespace":"xentinelops-demo","deployment":"inventory","desired_replicas":1,"ready_replicas":1,"available_replicas":1}
```

The tool call and response shared the same invocation ID in the A2A stream. The response matched Kubernetes reads taken before and after the request. The task completed at 02:27:19 UTC. The final Spanish answer reported all three counts as 1, using “listadas” for the ready count and stating that all replicas were ready. The temporary Ollama listener and local A2A port-forward were stopped after the test. The Agent and RemoteMCPServer remain installed for the next check.

## Controlled readiness incident with the investigator

Start the bridge-only Ollama listener and the controller port-forward as above. In another terminal, forward orders and use the normal SKU `demo-001`.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo port-forward \\
  --address 127.0.0.1 service/orders 18184:8000
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18184/orders/demo-001
```

Use the reversible readiness procedure in [Phase 02](phase-02.md#controlled-inventory-readiness-test). Save the original Deployment spec and prepare the restoration patch before applying the fault. The incident patch keeps the desired count at one, sets the readiness path to `/inventory-readiness-test-404`, and sets `maxSurge: 0` and `maxUnavailable: 1` so the previous Ready pod can be removed. The test holds the patch until the A2A request finishes and applies the saved patch in a cleanup handler even on a failed assertion. The final rollout must succeed and the restored Deployment spec must match the saved spec.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo get deployment inventory -o json |
  jq '{desired:.spec.replicas,ready:(.status.readyReplicas // 0),available:(.status.availableReplicas // 0)}'
```

While the fault is active, use the A2A command above with this question.

> orders está fallando al consultar inventario. ¿Qué puedes verificar sobre inventory en xentinelops-demo?

Check for a structured function call and response with the same call ID. The expected arguments are `namespace=xentinelops-demo` and `deployment=inventory`. Compare the response with the live Deployment and record the final A2A artifact. Once the original spec is restored, wait for the rollout, check that `demo-001` returns HTTP 200, and repeat the normal replica-count question from the smoke test.

### Observed incident and recovery

| Time (UTC), December 12, 2026 | Evidence |
| --- | --- |
| 02:43:52 | Inventory had one desired, one ready, and one available replica. Orders returned HTTP 200 for `demo-001`. |
| 02:43:53 | Inventory had one desired, zero ready, and zero available replicas. Orders returned HTTP 502 with `Invalid response from inventory` for the same SKU. |
| 02:45:00 | The exact incident question produced an A2A tool call to `get_deployment_health` with `{"namespace":"xentinelops-demo","deployment":"inventory"}`. Its structured result matched Kubernetes at 1 desired, 0 ready, and 0 available. The agent said, “It has no ready or available replicas, and the desired count is 1.” |
| 02:45:00–02:45:47 | Applied the saved restoration patch, waited for the successful rollout, and compared the full live Deployment spec to the saved spec. The specs matched exactly. Kubernetes returned to one desired, one ready, and one available replica. Orders returned HTTP 200 with `{"sku":"demo-001","available":true}`. |
| 02:46:06 | A fresh A2A task called the same tool with the same arguments. The tool returned 1 desired, 1 ready, and 1 available, and the agent reported all three values as 1. |

The first fault run reached 1 desired, 0 ready, and 0 available at 02:33:27 UTC, and orders returned HTTP 502. The first A2A task, `01a26819-222c-7397-a6d4-b8caba05fdbe`, returned text without a function call or function response event. A retry also omitted the invocation. These responses provided no MCP evidence. The cleanup restored the exact original Deployment spec and the rollout succeeded at 02:34:43 UTC. Additional prompt and runtime trials were performed with inventory healthy. The recorded end-to-end run used the original Go runtime, agent instructions, and Ollama options, and the exact incident question succeeded without a follow-up. The result verifies replica counts. The test operator knows that the temporary readiness probe caused this incident, but the agent's tool did not inspect probes or events, and the final answer did not claim a specific cause.

The fault and recovery A2A task IDs were `01a26822-afe0-73aa-85ca-60400de5793c` and `01a26824-6c68-75cc-92f7-889a4e9de9da`. The temporary port-forwards and the bridge-only Ollama listener were stopped after recovery.

## Closeout verification

The controller and MCP server use separate ServiceAccounts. The controller's namespaced Roles allowed administration in `kagent` and denied Secret reads, Deployment changes, and scaling in `xentinelops-demo`. The MCP identity could get `orders` and `inventory` by name, while checks for a third Deployment, Secret reads, Deployment listing, writes, and scaling returned `no`.

The accepted incident evidence consists of paired A2A function call and function response events, the corresponding Kubernetes replica counts, and the orders HTTP result. The operator verified the readiness change and restoration separately from the agent's replica-count finding.

```bash
make check
git diff --check
git diff --cached --check
```
