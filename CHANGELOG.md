# Changelog

## Unreleased

### Phase 02

- Added the orders and inventory FastAPI demo, container images, and Kubernetes manifests for `xentinelops-demo`.
- Added OpenTelemetry tracing to Jaeger, Prometheus HTTP metrics, and JSON request logs with trace correlation.
- Added a provisioned Grafana dashboard for request rate, HTTP 5xx percentage, and p95 request latency by service.
- Added the `InventoryHighErrorRate` Prometheus rule and a local Alertmanager receiver.
- Verified and documented the reversible inventory HTTP 500, one-second delay, and scale-to-zero incidents, including alert delivery, recovery, and observed resource use.

### Phase 01

- Successfully recreated the local kind cluster with Cilium and verified CoreDNS readiness and Service DNS.
- Added smoke manifests for the namespace, LimitRange, Nginx and its Service, and BusyBox. The separate ingress policy blocked HTTP until it was removed.
- Recorded 79 passing Cilium tests and 307 actions, with 59 tests and 1 scenario skipped. Verified forwarded and dropped traffic manually through Hubble Relay. The suite disabled automated flow validation.

### Phase 00

- Added a local Python bootstrap and Make targets for setup and read-only checks.
- Documented the development tool inventory and verified Ollama inference on CPU with `qwen2.5:1.5b`.
- Recorded Docker, Compose, and Git validation results and permission blockers.
- Added project status tracking and Git ignore rules for local tools, environments, credentials, and Terraform state.
