# Orders HTTP 502 when querying inventory

## Confirm the HTTP symptom

Compare the orders response for a known healthy SKU such as `demo-001` with the affected SKU. In the controlled demo, `GET /orders/demo-500` returned HTTP 502 with `Invalid response from inventory` when inventory returned HTTP 500. Use the orders Service port-forward to check the response. In production, establish which requests are affected and whether the upstream returned an error or could not be reached. See [Phase 02 HTTP fault and alert](../phase-02.md#exercise-the-inventory-fault-and-alert).

## Check inventory Deployment availability

Run `kubectl --context kind-xentinelops -n xentinelops-demo get deployment inventory orders`. Compare desired, ready, and available replicas for inventory. In Grafana's Kubernetes Health row, verify desired and available replicas, Pod Ready status, and container restarts. Inventory at one desired and zero available means no replica is currently available. Check the readiness probe and pod events to investigate why. See [Phase 02 controlled readiness test](../phase-02.md#controlled-inventory-readiness-test).

## Correlate request logs and traces

Find the failing orders request in the JSON logs and use its trace ID in Jaeger. Compare the orders server span and its HTTPX client span. An inventory server span can show an upstream HTTP 500. A connection refusal in the client span can accompany zero ready inventory Service endpoints. Replica counts alone do not establish the cause of a specific HTTP 502. See the [Phase 02 guide](../phase-02.md).

## Confirm recovery

After restoring the inventory configuration in a controlled test, wait for its rollout and confirm that inventory returns to one desired and one available replica. Retry `demo-500` through orders and verify HTTP 200 with `available: false`. Watch the inventory HTTP 5xx counter window and confirm that `InventoryHighErrorRate` becomes inactive in Prometheus and resolves in Alertmanager. See the [Phase 06 delivery check](../phase-06.md#live-alertmanager-delivery-in-kind).
