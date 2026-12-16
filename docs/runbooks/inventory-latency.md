# Investigate inventory latency with demo-slow

## Measure inventory latency and compare a control

Compare repeated requests for `demo-slow` with `demo-001` through the orders Service. Record HTTP status and duration for each batch. In the controlled experiment `demo-slow` continued returning HTTP 200 while its inventory latency rose by about one second. Use Prometheus to compare the inventory request duration before, during, and after the test. See [Phase 02 inventory latency](../phase-02.md#reproduce-inventory-latency).

## Locate the slow hop with Jaeger

Find the orders trace ID in its JSON request log and open the trace in Jaeger. Compare the orders server span, its HTTPX client span, and the inventory server span. A long inventory server span with a fast control request supports a delay localized to the affected inventory path. An end-to-end duration alone cannot identify the slow hop.

## Reproduce and restore the demo delay

In the local demo, confirm `INVENTORY_FAULT_ENABLED=false` and record `INVENTORY_DELAY_ENABLED` before the test. Set the delay flag to true on `deployment/inventory` in `xentinelops-demo` using context `kind-xentinelops`, wait for rollout, and repeat both SKU batches. The flag adds one second to `demo-slow` only. Restore the original value in a cleanup handler, wait for rollout, and confirm HTTP 200 and a return to baseline. The documented inventory mean for `demo-slow` was about 4 ms before and after, and about 1,005 ms during the test. See [Phase 02 reproduction and results](../phase-02.md#reproduce-inventory-latency).
