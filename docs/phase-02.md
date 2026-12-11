# Phase 02 demo observability

The demo runs two FastAPI services in the `xentinelops-demo` namespace. Both expose `GET /healthz` for Kubernetes readiness and liveness probes.

`GET /orders/{sku}` calls `GET /inventory/{sku}` through the inventory ClusterIP Service using the base URL in `INVENTORY_URL`. The HTTP client uses a two-second timeout for each network operation. Orders returns HTTP 504 for inventory timeouts and HTTP 502 for other upstream HTTP or response validation errors.

Inventory reports `demo-001` as available and other SKUs as unavailable. Both availability results return HTTP 200 with `sku` and `available` fields.

## Runbook overview

Build and load the two application images, apply the manifests, and wait for all six Deployments using [Deploy to kind](#deploy-to-kind). Use a separate terminal for each local UI port-forward.

| UI | Port-forward with `kubectl --context kind-xentinelops -n xentinelops-demo port-forward` | Local URL |
| --- | --- | --- |
| Grafana | `service/grafana 3000:3000` | `http://127.0.0.1:3000/d/xentinelops-http/xentinelops-http-services` |
| Jaeger | `service/jaeger 16686:16686` | `http://127.0.0.1:16686` |
| Alertmanager | `service/alertmanager 9093:9093` | `http://127.0.0.1:9093` |

Run the incidents separately. Confirm each recovery before proceeding to the next.

| Incident | Reproduce through orders | Revert and verify |
| --- | --- | --- |
| [Controlled HTTP 500](#exercise-the-inventory-fault-and-alert) | Set `INVENTORY_FAULT_ENABLED=true` and send repeated requests for `demo-500`. Orders returns 502 and inventory returns 500. | Set the flag to `false` and wait for rollout, HTTP 200, and alert resolution. |
| [Controlled latency](#reproduce-inventory-latency) | Set `INVENTORY_DELAY_ENABLED=true` and compare `demo-slow` with the normal control `demo-001`. | Set the flag to `false` and wait for rollout and baseline latency. |
| [No ready inventory endpoints](#reproduce-inventory-with-no-ready-endpoints) | Record the replica count, scale inventory to zero, confirm zero ready endpoints, and request `demo-001`. | Restore the original count, wait for readiness, and confirm HTTP 200. The test installs a restoration trap. |

## Deploy to kind

Run these commands from the repository root with Docker access, `kind` and `kubectl` on your PATH, and the `xentinelops` kind cluster running.

```bash
docker build -f services/orders/Dockerfile -t xentinelops/orders:phase-02-metrics .
docker build -f services/inventory/Dockerfile -t xentinelops/inventory:phase-02-incidents .
kind load docker-image --name xentinelops xentinelops/orders:phase-02-metrics xentinelops/inventory:phase-02-incidents
kubectl --context kind-xentinelops apply -f infra/demo/namespace.yaml
kubectl --context kind-xentinelops apply -f infra/demo/jaeger.yaml
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/jaeger --timeout=120s
kubectl --context kind-xentinelops apply -f infra/demo/orders.yaml -f infra/demo/inventory.yaml
kubectl --context kind-xentinelops apply -f infra/demo/alertmanager.yaml -f infra/demo/prometheus.yaml
kubectl --context kind-xentinelops apply -f infra/demo/grafana.yaml
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/inventory --timeout=120s
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/orders --timeout=120s
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/prometheus --timeout=120s
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/alertmanager --timeout=120s
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/grafana --timeout=150s
```

## Verify the HTTP response

Use the Python runtime in the orders pod to send requests to both ClusterIP Services and compare their responses.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo exec -i deployment/orders -- python - <<'PY'
import json
from urllib.request import urlopen

for sku, available in (("demo-001", True), ("demo-002", False)):
    expected = {"sku": sku, "available": available}
    for service in ("inventory", "orders"):
        url = f"http://{service}.xentinelops-demo.svc.cluster.local:8000/{service}/{sku}"
        with urlopen(url, timeout=5) as response:
            body = json.load(response)
            assert response.status == 200 and body == expected, (url, response.status, body)
            print(f"GET /{service}/{sku} -> {response.status} {json.dumps(body)}")
PY
```

## Verify a distributed trace in Jaeger

The application containers start through `opentelemetry-instrument`. Both instrument FastAPI and exclude `/healthz` and `/metrics` from tracing. Orders also instruments HTTPX. The Deployments set `OTEL_SERVICE_NAME` to `orders` or `inventory`, use W3C Trace Context, and export traces via OTLP/HTTP to the Jaeger ClusterIP Service. Jaeger 2.23.0 runs the collector and query UI in one process. Its in-memory traces are lost when the pod restarts.

Run each port-forward in a separate terminal.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo port-forward service/jaeger 16686:16686
```

```bash
kubectl --context kind-xentinelops -n xentinelops-demo port-forward service/orders 18000:8000
```

In a third terminal, send a request with a fresh sampled W3C trace ID so you can look up that exact request.

```bash
trace_id=$(openssl rand -hex 16)
parent_span_id=$(openssl rand -hex 8)
curl --fail-with-body --silent --show-error \
  -H "traceparent: 00-${trace_id}-${parent_span_id}-01" \
  http://127.0.0.1:18000/orders/demo-001
printf '\nJaeger trace: http://127.0.0.1:16686/trace/%s\n' "$trace_id"
```

Expect HTTP 200 with `{"sku":"demo-001","available":true}`. After a few seconds for batch export, open the printed trace URL in a browser. You can also open the Jaeger UI at `http://127.0.0.1:16686`, select the `orders` service, and search for recent traces.

Expand `GET /orders/{sku}` in the timeline. Its HTTPX client span `GET` should contain the inventory server span `GET /inventory/{sku}`. All three share the same trace ID. The trace JSON is available at `http://127.0.0.1:16686/api/traces/<trace-id>`, where each `CHILD_OF` reference identifies the parent span.

## Verify metrics and correlated logs

Prometheus v3.13.4 scrapes both ClusterIP Services every five seconds. It retains samples for six hours and stores them in an `emptyDir` volume tied to the pod. Both services export `http_requests_total` and `http_request_duration_seconds` at `/metrics` with `method`, `route`, and `status` labels. The `route` label uses the route template or `unmatched`. Requests to `/healthz` and `/metrics` are excluded from the metrics and JSON request logs.

Keep the orders and Jaeger port-forwards running, then open a separate terminal for Prometheus.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo port-forward service/prometheus 9090:9090
```

Open `http://127.0.0.1:9090/targets` or query the targets API. Wait for both jobs to report `up`.

```bash
curl -fsS http://127.0.0.1:9090/api/v1/targets |
  jq -r '.data.activeTargets[] | [.labels.job, .health, .scrapeUrl] | @tsv'
```

Send one warm-up request, wait for it to be scraped, and record the two counters. After sending five more requests, allow another scrape and run the same query. Each counter should rise by five on an idle demo.

```bash
query() {
  curl -fsSG http://127.0.0.1:9090/api/v1/query --data-urlencode "query=$1" |
    jq -r '.data.result[] | [.metric.job, .metric.route, .value[1]] | @tsv'
}
counter='http_requests_total{method="GET",status="200",route=~"/(orders|inventory)/.*"}'
curl -fsS http://127.0.0.1:18000/orders/demo-001
sleep 6
query "$counter"
for request in 1 2 3 4 5; do
  curl -fsS http://127.0.0.1:18000/orders/demo-001
done
sleep 6
query "$counter"
query 'http_request_duration_seconds_count{method="GET",status="200",route=~"/(orders|inventory)/.*"}'
```

Repeat the sampled request from the Jaeger section. Use its `trace_id` in both the Jaeger trace URL and the following log lookup. Each matching JSON line includes the service, route template, status, duration in seconds, and trace ID.

```bash
for service in orders inventory; do
  kubectl --context kind-xentinelops -n xentinelops-demo logs "deployment/$service" |
    grep -F "$trace_id"
done
```

Read container memory working-set bytes from the kubelet Summary API. This command assumes the single-node kind cluster from Phase 01.

```bash
node=$(kubectl --context kind-xentinelops get nodes -o jsonpath='{.items[0].metadata.name}')
kubectl --context kind-xentinelops get --raw "/api/v1/nodes/$node/proxy/stats/summary" |
  jq -r '.pods[] | select(.podRef.namespace == "xentinelops-demo") | .containers[] |
    [.name, .memory.workingSetBytes, (.memory.workingSetBytes / 1048576)] | @tsv'
```

### Observed results

On December 11, 2026 UTC, Prometheus reported both scrape targets as `UP`. After one warm-up request, five requests to orders returned HTTP 200. The batch included both `demo-001` and `demo-002`, and the returned availability was `true` and `false` respectively.

| Scrape job | Route | Counter before | Counter after | Histogram count after |
| --- | --- | ---: | ---: | ---: |
| `orders` | `/orders/{sku}` | 1 | 6 | 6 |
| `inventory` | `/inventory/{sku}` | 1 | 6 | 6 |

The probe and scrape endpoints generated no request counter or histogram series and no JSON request logs. Jaeger returned the orders server span, HTTPX client span, and inventory server span in trace `b4674875ecbce8cd072e1fb73aa3315c`. Both `kubectl logs` results contained that exact ID.

```json
{"service":"orders","route":"/orders/{sku}","status":200,"duration_seconds":0.21592461899854243,"trace_id":"b4674875ecbce8cd072e1fb73aa3315c"}
{"service":"inventory","route":"/inventory/{sku}","status":200,"duration_seconds":0.0044930400035809726,"trace_id":"b4674875ecbce8cd072e1fb73aa3315c"}
```

The kubelet reported these container memory working sets between 01:24:04 and 01:24:12 UTC. This is a point-in-time sample after the request batch.

| Container | Working set (bytes) | Working set (MiB) |
| --- | ---: | ---: |
| orders | 60,256,256 | 57.46 |
| inventory | 49,762,304 | 47.46 |
| Prometheus | 39,776,256 | 37.93 |
| Jaeger | 23,244,800 | 22.17 |

## Exercise the inventory fault and alert

The inventory Deployment defaults `INVENTORY_FAULT_ENABLED` to `false`. Setting it to `true` makes only `demo-500` return HTTP 500 from inventory. Orders translates that upstream response into HTTP 502 using its existing error handling. With the fault disabled, `demo-500` returns HTTP 200 with `available: false`.

Prometheus evaluates `InventoryHighErrorRate` every five seconds. It requires an inventory HTTP 5xx ratio greater than 30% and at least 10 estimated requests over the preceding minute, both sustained for 20 seconds. Both estimates use `increase` over the scraped inventory HTTP counters. Alertmanager v0.32.0 uses the `local` receiver with no external integration.

```bash
demo() {
  kubectl --context kind-xentinelops -n xentinelops-demo "$@"
}
demo exec deployment/prometheus -- promtool check rules /etc/prometheus/inventory-rules.yml
demo exec deployment/prometheus -- promtool check config /etc/prometheus/prometheus.yml
```

Keep the Prometheus, orders, and Jaeger port-forwards from the earlier sections running. In another terminal, open the Alertmanager port-forward and visit `http://127.0.0.1:9093`.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo port-forward service/alertmanager 9093:9093
```

Send healthy traffic with the default setting. Then enable the fault and wait for inventory to roll out. All test requests go through orders.

```bash
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18000/orders/demo-001
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18000/orders/demo-500
demo set env deployment/inventory INVENTORY_FAULT_ENABLED=true
demo rollout status deployment/inventory --timeout=150s
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18000/orders/demo-001
trace_id=$(openssl rand -hex 16)
parent_span_id=$(openssl rand -hex 8)
curl -sS -w '\nHTTP %{http_code}\n' -H "traceparent: 00-${trace_id}-${parent_span_id}-01" \
  http://127.0.0.1:18000/orders/demo-500
```

Generate sustained failing traffic in a separate terminal. Stop the loop with Ctrl-C once the two alert APIs show `firing` and `active` respectively.

```bash
while true; do
  curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18000/orders/demo-500
  sleep 1
done
```

```bash
prometheus_alert() {
  curl -fsS http://127.0.0.1:9090/api/v1/rules |
    jq -r '.data.groups[].rules[] | select(.name == "InventoryHighErrorRate") | .state'
}
alertmanager_alert() {
  curl -fsSG http://127.0.0.1:9093/api/v2/alerts \
    --data-urlencode 'filter=alertname=InventoryHighErrorRate' |
    jq '.[] | {alert: .labels.alertname, state: .status.state, receivers}'
}
prometheus_alert
alertmanager_alert
demo logs deployment/orders | grep -F "$trace_id"
demo logs deployment/inventory | grep -F "$trace_id"
printf 'Jaeger trace: http://127.0.0.1:16686/trace/%s\n' "$trace_id"
```

Collect the logs before replacing the inventory pod. In Jaeger, the orders server span should show HTTP 502, and both the orders HTTPX span and inventory server span should show HTTP 500.

Disable the fault and verify that the same test SKU returns HTTP 200. If the first request after rollout still returns HTTP 502, retry until the Service serves HTTP 200. Poll the checks until the rolling 5xx increase is zero, Prometheus reports `inactive`, and Alertmanager returns no matching alert.

```bash
demo set env deployment/inventory INVENTORY_FAULT_ENABLED=false
demo rollout status deployment/inventory --timeout=150s
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:18000/orders/demo-500
curl -fsSG http://127.0.0.1:9090/api/v1/query \
  --data-urlencode 'query=sum(increase(http_requests_total{job="inventory",status=~"5.."}[1m])) or vector(0)' |
  jq -r '.data.result[0].value[1]'
prometheus_alert
alertmanager_alert
```

### Observed alert lifecycle

On December 11, 2026 UTC, `promtool check config` passed and `promtool check rules` reported one valid rule. With the fault disabled, orders returned HTTP 200 for both `demo-001` and `demo-500`. With the fault enabled, `demo-001` still returned HTTP 200 and `demo-500` returned HTTP 502 with `{"detail":"Invalid response from inventory"}`.

Prometheus reported `pending` at 01:30:28 UTC and `firing` at 01:30:47 UTC after 32 failed requests. At firing, the estimated inventory 5xx ratio was 96.25% and its one-minute 5xx increase was 28.18. The Alertmanager API simultaneously reported the alert as `active` for receiver `local`.

The sampled failed request had trace ID `7ee8730d014cfcdd4cf2b7f6ecb1dac0`. Both JSON request logs contained that ID. The Jaeger trace had the same ID and the following span chain.

| Service | Span | HTTP status | Span ID | Parent span ID |
| --- | --- | ---: | --- | --- |
| orders | `GET /orders/{sku}` | 502 | `9820a04a470740e6` | `64332e2f8bb01e42` |
| orders | HTTPX `GET` | 500 | `41e3fa1a03dd2fb6` | `9820a04a470740e6` |
| inventory | `GET /inventory/{sku}` | 500 | `c5a82f0660f587e0` | `41e3fa1a03dd2fb6` |

Failure traffic stopped and the fault was disabled at 01:30:48 UTC. The first request immediately after the recovery rollout still returned HTTP 502. At 01:32:14 UTC, the retry returned HTTP 200 with `available: false` for `demo-500`, and `demo-001` returned HTTP 200 with `available: true`. The one-minute inventory 5xx increase was zero, the Prometheus rule was `inactive`, and the filtered Alertmanager API returned `[]`. All five Deployments were ready and the inventory Deployment had `INVENTORY_FAULT_ENABLED=false`.

## Reproduce inventory latency

`INVENTORY_DELAY_ENABLED=true` adds a one-second delay to `demo-slow` in inventory. The default is `false`. Keep `INVENTORY_FAULT_ENABLED=false` throughout both incident tests. Use the orders, Prometheus, and Jaeger port-forwards from the earlier sections, and the `demo` kubectl function.

```bash
demo set env deployment/inventory INVENTORY_FAULT_ENABLED=false INVENTORY_DELAY_ENABLED=false
demo rollout status deployment/inventory --timeout=150s

latency_snapshot() {
  curl -fsSG http://127.0.0.1:9090/api/v1/query \
    --data-urlencode 'query={__name__=~"http_request_duration_seconds_(sum|count)",job=~"inventory|orders",method="GET",status="200",route=~"/(inventory|orders)/.*"}' |
    jq -r '.data.result[] | [.metric.job, .metric.__name__, .value[1]] | @tsv'
}
incident_request() {
  trace_id=$(openssl rand -hex 16)
  parent_span_id=$(openssl rand -hex 8)
  curl -sS -w '\nHTTP %{http_code} in %{time_total}s\n' \
    -H "traceparent: 00-${trace_id}-${parent_span_id}-01" "http://127.0.0.1:18000/orders/$1"
  printf 'Jaeger trace: http://127.0.0.1:16686/trace/%s\n' "$trace_id"
}
latency_batch() {
  latency_snapshot
  incident_request "$1"
  for request in 2 3; do
    curl -fsS -w '\nHTTP %{http_code} in %{time_total}s\n' "http://127.0.0.1:18000/orders/$1"
  done
  sleep 6
  latency_snapshot
}
measure_latency() {
  curl -fsS --retry 5 --retry-delay 1 http://127.0.0.1:18000/orders/demo-slow
  sleep 6
  latency_batch demo-slow
  latency_batch demo-001
}

measure_latency
(
  trap 'demo set env deployment/inventory INVENTORY_DELAY_ENABLED=false && demo rollout status deployment/inventory --timeout=150s' EXIT
  trap 'exit 130' INT
  demo set env deployment/inventory INVENTORY_DELAY_ENABLED=true
  demo rollout status deployment/inventory --timeout=150s
  measure_latency
)
measure_latency
```

For each batch, subtract the before values from the after values and divide the duration sum delta by the count delta for each job. The count delta should be three. Run the SKU batches sequentially with no other application traffic because the histogram uses route templates. Take fresh snapshots after each rollout because the inventory counters reset when its pod restarts. Open the sampled trace and inspect the duration of the inventory server span `GET /inventory/{sku}`.

### Observed latency and recovery

On December 11, 2026 UTC, all three requests in each batch returned HTTP 200. Prometheus means are from the histogram deltas. Jaeger durations are from one sampled inventory server span per batch.

| Phase | SKU | Prometheus orders mean | Prometheus inventory mean | Jaeger inventory span | Trace ID |
| --- | --- | ---: | ---: | ---: | --- |
| Before | `demo-slow` | 377.090 ms | 3.875 ms | 3.931 ms | `ec10ed6ccfcfd27b91c70b680de4fbba` |
| Before | `demo-001` | 225.134 ms | 4.000 ms | 4.128 ms | `6b4a516ad75a75e284c285cdec332b0e` |
| During | `demo-slow` | 1,175.276 ms | 1,004.503 ms | 1,004.108 ms | `a7e2b02836a7d3e3b2e3073fb9ae01d5` |
| During | `demo-001` | 200.114 ms | 3.700 ms | 3.471 ms | `c7e7115fe64160fa10d12a8c79817186` |
| After | `demo-slow` | 216.802 ms | 4.105 ms | 4.439 ms | `a1a9fcc6c0ec9d2400a67d57fd0f37cc` |
| After | `demo-001` | 253.607 ms | 4.945 ms | 4.444 ms | `089b9730c6ae2e97b78aa2ed71103712` |

By 01:38:32 UTC, the recovered Deployment had both fault switches set to `false`. The `demo-slow` response remained HTTP 200 with `available: false`, and its inventory latency returned to about 4 ms.

## Reproduce inventory with no ready endpoints

Run this test after the latency test has recovered and both faults are off. The subshell records the original replica count and restores it on exit, including a failed request or assertion. The EndpointSlice check treats an unset readiness condition as ready.

```bash
ready_inventory_endpoints() {
  demo get endpointslices -l kubernetes.io/service-name=inventory -o json |
    jq '[.items[].endpoints[] | select(.conditions.ready != false) | .addresses[]]'
}
(
  set -euo pipefail
  replicas=$(demo get deployment/inventory -o jsonpath='{.spec.replicas}')
  test "$replicas" -gt 0
  printf 'Original replicas: %s\n' "$replicas"
  trap 'demo scale deployment/inventory --replicas="$replicas" && demo rollout status deployment/inventory --timeout=150s' EXIT
  trap 'exit 130' INT
  demo scale deployment/inventory --replicas=0
  for attempt in $(seq 1 60); do
    endpoints=$(ready_inventory_endpoints)
    if [ "$endpoints" = '[]' ]; then break; fi
    sleep 1
  done
  test "$endpoints" = '[]'
  printf 'Ready inventory endpoints: %s\n' "$endpoints"
  incident_request demo-001
  demo logs deployment/orders | grep -F "$trace_id"
)
ready_inventory_endpoints
curl -fsS --retry 5 --retry-delay 1 -w '\nHTTP %{http_code}\n' http://127.0.0.1:18000/orders/demo-001
```

In the printed Jaeger trace, check the orders server status and its HTTPX client span. The client span records a transport error when the connection fails before inventory sends an HTTP response.

### Observed scale-down and recovery

The original replica count was one. The ready endpoint was `10.244.0.94`. After scaling to zero, the EndpointSlice query returned `[]` at 01:38:33 UTC on December 11, 2026. A subsequent request for `demo-001` through orders returned HTTP 502 with `{"detail":"Invalid response from inventory"}` in 164.553 ms.

The orders JSON log recorded HTTP 502, 151.147 ms, and trace ID `b967f1e0e4791a83854cba0d8f26e197`. Jaeger showed the orders server span `3f33f4c7c81a55fa` with HTTP 502. Its HTTPX child span `f10f3a484a5040f7` lasted 14.481 ms and recorded `httpx.ConnectError: [Errno 111] Connection refused`. Inventory sent no HTTP response and the trace had no inventory server span.

At 01:39:17 UTC, the restored Deployment reported one ready replica and a ready Service endpoint at `10.244.0.139`. Orders returned HTTP 200 with `{"sku":"demo-001","available":true}` in 171.086 ms. The recovery request used trace ID `a62aeec27618805e472a39adcb23c6a7`. Both inventory fault switches remained `false`.

## View HTTP metrics in Grafana

Grafana 13.4.0 uses the provisioned Prometheus datasource and loads **XentinelOps HTTP Services** at startup. The demo grants anonymous Viewer access through its ClusterIP Service. Use the loopback port-forward to view the dashboard locally.

```bash
kubectl --context kind-xentinelops apply -f infra/demo/grafana.yaml
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/grafana --timeout=150s
kubectl --context kind-xentinelops -n xentinelops-demo port-forward service/grafana 3000:3000
```

Open `http://127.0.0.1:3000/d/xentinelops-http/xentinelops-http-services`. The dashboard displays the last 15 minutes and refreshes every 10 seconds. Each panel uses a one-minute rate window over the five-second scrape interval. The Prometheus `job` label identifies each service.

### Panel queries

HTTP requests per second

```promql
sum by (job) (rate(http_requests_total{job=~"orders|inventory"}[1m]))
```

HTTP 5xx percentage

```promql
100 * (sum by (job) (rate(http_requests_total{job=~"orders|inventory",status=~"5.."}[1m])) or on (job) (0 * sum by (job) (rate(http_requests_total{job=~"orders|inventory"}[1m])))) / on (job) (sum by (job) (rate(http_requests_total{job=~"orders|inventory"}[1m])) > 0)
```

HTTP request duration p95

```promql
1000 * histogram_quantile(0.95, sum by (job, le) (rate(http_request_duration_seconds_bucket{job=~"orders|inventory"}[1m])))
```

The 5xx panel shows 0% when the service processes requests and none return 5xx. It leaves a gap when there are no requests in the window. The p95 panel aggregates the classic histogram buckets by `job` and `le`, then converts the estimated quantile from seconds to milliseconds.

### Verify provisioning and read resource usage

Run these commands in another terminal while the Grafana port-forward is active. The dashboard API should report `provisioned: true`. The datasource query sends the actual panel definitions through Grafana and counts finite samples per returned series.

```bash
grafana=http://127.0.0.1:3000
curl -fsS "$grafana/api/health"
curl -fsS "$grafana/api/datasources/uid/xentinelops-prometheus" | jq '{uid, type, url}'
curl -fsS "$grafana/api/dashboards/uid/xentinelops-http" | jq '.meta | {provisioned, url}'
curl -fsS "$grafana/api/dashboards/uid/xentinelops-http" |
  jq -c --arg end "$(date +%s%3N)" '
    {from: (($end | tonumber) - 900000 | tostring), to: $end,
     queries: [.dashboard.panels[] | .id as $id | .targets[] |
       . + {refId: ($id | tostring), intervalMs: 5000, maxDataPoints: 300}]}' |
  curl -fsS -H 'Content-Type: application/json' --data-binary @- "$grafana/api/ds/query" |
  jq -r '.results | to_entries[] | .key as $panel | .value.frames[] |
    [$panel, .schema.fields[1].labels.job, ([.data.values[1][] | numbers] | length)] | @tsv'
```

```bash
node=$(kubectl --context kind-xentinelops get nodes -o jsonpath='{.items[0].metadata.name}')
kubectl --context kind-xentinelops get --raw "/api/v1/nodes/$node/proxy/stats/summary" |
  jq '.pods[] | select(.podRef.namespace == "xentinelops-demo") | .containers[] |
    select(.name == "grafana") |
    {memoryMiB: (.memory.workingSetBytes / 1048576), cpuMillicores: (.cpu.usageNanoCores / 1000000)}'
```

### Observed dashboard and service health

On December 11, 2026 UTC, Grafana reported version 13.4.0, database status `ok`, and `provisioned: true` for dashboard UID `xentinelops-http`. The Prometheus datasource UID was `xentinelops-prometheus`. The panel queries reused retained samples from the previous incidents. No fault was re-enabled for dashboard verification.

| Panel | Orders finite points | Inventory finite points | Orders observed peak | Inventory observed peak |
| --- | ---: | ---: | ---: | ---: |
| HTTP requests per second | 181 | 181 | 0.597 req/s | 0.563 req/s |
| HTTP 5xx percentage | 91 | 67 | 100% | 100% |
| HTTP request duration p95 | 91 | 67 | 2,406.25 ms | 2,425 ms |

Inventory p95 ranged from 4.75 ms to 2,425 ms, with its peak at 01:37:35 UTC during the retained latency incident. The p95 is interpolated within the histogram bucket, which accounts for the difference from the roughly one-second inventory span observed in Jaeger.

With `INVENTORY_DELAY_ENABLED=false` and `INVENTORY_FAULT_ENABLED=false`, direct requests to each service returned HTTP 200 for `demo-001`, `demo-slow`, and `demo-500`. Availability was `true` for `demo-001` and `false` for the two test SKUs.

At 01:44:23 UTC, the kubelet reported a Grafana container memory working set of 245,960,704 bytes (234.57 MiB) and CPU usage of 474.68 millicores. This was a point-in-time sample taken during the API verification. Grafana requests 50m CPU and 128 MiB memory and limits usage to 500m CPU and 512 MiB memory.

## Closeout verification

With the orders port-forward running, check the live inventory flags and send one request for each SKU through orders.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo get deployment inventory -o json |
  jq '{desired: .spec.replicas, ready: .status.readyReplicas,
    faultFlags: [.spec.template.spec.containers[].env[] |
      select(.name == "INVENTORY_FAULT_ENABLED" or .name == "INVENTORY_DELAY_ENABLED")]}'
for sku in demo-001 demo-002 demo-500 demo-slow; do
  curl -fsS -w '\nHTTP %{http_code}\n' "http://127.0.0.1:18000/orders/$sku"
done
make check
git diff --check
```

All six Deployments were ready. Inventory had one desired and ready replica, with both fault flags set to `false`. All four orders requests returned HTTP 200. Availability was true for `demo-001` and false for the other SKUs. The final Prometheus check reported `InventoryHighErrorRate` as `inactive`, and the filtered Alertmanager API returned `[]`.

The kubelet Summary API reported the following container memory working sets and CPU usage from 01:50:57 to 01:51:13 UTC on December 11, 2026. These are closeout samples, separate from the earlier samples taken during the metrics and dashboard checks.

| Container | Memory working set (MiB) | CPU (millicores) |
| --- | ---: | ---: |
| Alertmanager | 10.29 | 0.39 |
| Grafana | 243.82 | 22.54 |
| Inventory | 47.36 | 5.59 |
| Jaeger | 24.74 | 2.09 |
| Orders | 85.46 | 85.74 |
| Prometheus | 36.93 | 4.99 |

## Kubernetes health dashboard

Prometheus `prom/prometheus:v3.13.4` and Grafana `grafana/grafana:13.4.0` use versioned container tags in the demo manifests. Prometheus reads its scrape configuration from a ConfigMap, and Grafana provisions the **XentinelOps HTTP Services** dashboard from its ConfigMap. The Kubernetes Health row follows the three HTTP panels.

kube-state-metrics `v2.19.0` uses the Kubernetes 1.35 client. Its service account can list and watch Deployments and Pods in `xentinelops-demo`. The exporter collects four metric families and serves them through a ClusterIP Service on port 8080. Prometheus scrapes `/metrics` every five seconds.

```bash
kubectl --context kind-xentinelops apply -f infra/demo/kube-state-metrics.yaml
kubectl --context kind-xentinelops -n xentinelops-demo rollout status deployment/kube-state-metrics
kubectl --context kind-xentinelops apply -f infra/demo/prometheus.yaml -f infra/demo/grafana.yaml
```

For an existing Prometheus instance, wait for the projected ConfigMap to include the new job. Validate and reload the configuration in place to retain the data on the pod's `emptyDir`.

```bash
kubectl --context kind-xentinelops -n xentinelops-demo exec deployment/prometheus -- \
  grep -F 'job_name: kube-state-metrics' /etc/prometheus/prometheus.yml
kubectl --context kind-xentinelops -n xentinelops-demo exec deployment/prometheus -- \
  promtool check config /etc/prometheus/prometheus.yml
kubectl --context kind-xentinelops -n xentinelops-demo exec deployment/prometheus -- kill -HUP 1
```

Grafana picks up the dashboard after the ConfigMap projection refreshes and the file provisioner polls it. The dashboard uses the following instant PromQL queries in panel order. Deployment names are matched exactly. Pod queries match the names generated for the orders and inventory ReplicaSets. Pod Ready maps the value for `condition="true"` to Ready (1) or Not Ready (0). The restart counter applies to each container in its current pod.

```promql
kube_deployment_spec_replicas{job="kube-state-metrics",namespace="xentinelops-demo",deployment=~"orders|inventory"}
kube_deployment_status_replicas_available{job="kube-state-metrics",namespace="xentinelops-demo",deployment=~"orders|inventory"}
kube_pod_status_ready{job="kube-state-metrics",namespace="xentinelops-demo",pod=~"(orders|inventory)-[a-z0-9]+-[a-z0-9]+",condition="true"}
kube_pod_container_status_restarts_total{job="kube-state-metrics",namespace="xentinelops-demo",pod=~"(orders|inventory)-[a-z0-9]+-[a-z0-9]+"}
```

On December 11, 2026, the Prometheus targets API reported the exporter as `up` with an empty scrape error. All four queries returned two series through Prometheus and the Grafana datasource. The dashboard showed one available and one desired replica for each Deployment, both pods Ready, and zero restarts for both containers. RBAC checks confirmed that the service account could read the required resources in the demo namespace and could neither list pods in `default`, list Secrets in the demo namespace, nor update Deployments.

### Controlled inventory readiness test

On December 11, 2026, the test sent requests to `GET /orders/demo-001` through a loopback port-forward, with a one-second pause between requests and a unique sampled W3C trace ID per request. The desired replica count stayed at one. The temporary patch changed the inventory readiness path from `/healthz` to `/inventory-readiness-test-404`. It also set `maxSurge: 0` and `maxUnavailable: 1` so the old Ready pod could be removed before its replacement became Ready. The startup and liveness probes kept their original paths.

The test saved the live Deployment and prepared a JSON patch to restore the entire original readiness probe and rollout strategy before sending the fault patch. It applied the restoration in a cleanup handler, waited for the rollout, and compared the full restored Deployment spec with the saved spec. They matched exactly.

The following commands show the mutation and cleanup. Run the traffic loop in a separate terminal with `kubectl --context kind-xentinelops -n xentinelops-demo port-forward svc/orders 18182:8000` active.

```bash
while true; do
  trace_id=$(openssl rand -hex 16)
  printf '%s trace_id=%s\n' "$(date -u +%FT%TZ)" "$trace_id"
  curl -sS --max-time 5 -w '\nHTTP %{http_code}\n' \\
    -H "traceparent: 00-${trace_id}-$(openssl rand -hex 8)-01" \\
    http://127.0.0.1:18182/orders/demo-001
  sleep 1
done
```

Run the readiness change in a Bash subshell with `jq` available. Check the dashboard while the change is active.

```bash
(
  set -e
  demo() { kubectl --context kind-xentinelops -n xentinelops-demo "$@"; }
  trial=$(mktemp -d)
  demo get deployment inventory -o json > "$trial/original.json"
  jq -e '.spec.replicas == 1 and .status.availableReplicas == 1 and
    .spec.template.spec.containers[0].name == "inventory" and
    .spec.template.spec.containers[0].readinessProbe.httpGet.path == "/healthz"' \\
    "$trial/original.json"
  jq '[
    {op:"replace", path:"/spec/strategy", value:.spec.strategy},
    {op:"replace", path:"/spec/template/spec/containers/0/readinessProbe",
     value:.spec.template.spec.containers[0].readinessProbe}
  ]' "$trial/original.json" > "$trial/restore.json"
  restore() {
    demo patch deployment inventory --type=json --patch-file "$trial/restore.json" &&
      demo rollout status deployment/inventory --timeout=120s
  }
  trap restore EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  demo patch deployment inventory --type=json -p '[
    {"op":"test","path":"/spec/replicas","value":1},
    {"op":"replace","path":"/spec/strategy","value":{"type":"RollingUpdate","rollingUpdate":{"maxSurge":0,"maxUnavailable":1}}},
    {"op":"replace","path":"/spec/template/spec/containers/0/readinessProbe/httpGet/path","value":"/inventory-readiness-test-404"}
  ]'
  sleep 30
)
```

| Time (UTC) | Observation |
| --- | --- |
| 21:41:14 | Prometheus and the Grafana datasource reported inventory at 1 available / 1 desired. |
| 21:41:16–21:41:43 | Six checks through both APIs, roughly five seconds apart, reported inventory at 0 available / 1 desired. Orders stayed at 1/1. |
| 21:41:18 | Orders returned HTTP 502 with `Invalid response from inventory` for `demo-001`. |
| 21:41:43 | Applied the saved restoration patch. The original strategy was RollingUpdate with `maxSurge: 25%` and `maxUnavailable: 25%`. |
| 21:42:27 | The inventory rollout completed and both APIs reported 1/1. |
| 21:42:28 | Orders returned HTTP 200 with `{"sku":"demo-001","available":true}`. |

Across the run, the traffic loop recorded 56 HTTP 502 responses and six HTTP 200 responses. A five-second range query through the Grafana datasource returned the full inventory sequence, including 14 consecutive zero samples. Orders remained at one available replica across the same window. To inspect the transition after recovery, run the available-replicas query above in Grafana Explore over 21:41:10–21:42:35 UTC on December 11, 2026. The dashboard's instant stat panels show the latest state.

Jaeger returned trace `b594a7099ef2c8ba20a99c70e047250c` for the sampled HTTP 502. The orders server span recorded status 502 and its HTTP client span was marked as an error. With the Jaeger UI port-forward running, open `/trace/b594a7099ef2c8ba20a99c70e047250c` on the local Jaeger endpoint.
